"""Unit tests for the document pipeline primitives.

These are the parts that decide whether the workflow is trustworthy: what a
filename may become on disk, what the bytes really are, what the classifier is
allowed to be confident about, and whether a recognised amount survives being
turned into a number.
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from decimal import Decimal

import pytest

from mailflow.modules.customers.models import Customer, CustomerStatus
from mailflow.modules.documents import archiving, classification, invoice_fields, matching
from mailflow.modules.documents.extraction import extract
from mailflow.modules.documents.filetypes import detect, is_supported, sniff_kind
from mailflow.modules.documents.models import (
    ClassificationMethod,
    DocumentType,
    ExtractionStatus,
)
from mailflow.modules.documents.storage import (
    LocalObjectStore,
    StorageError,
    build_key,
    normalise_segment,
)
from mailflow.modules.documents.xml_invoice import XmlInvoiceError
from mailflow.modules.documents.xml_invoice import parse as parse_xml
from mailflow.modules.projects.models import Project, ProjectStatus
from tests.document_fixtures import (
    CII_INVOICE_XML,
    TEST_IBAN,
    TEST_VAT_AT,
    UBL_CREDIT_NOTE_XML,
    UNKNOWN_XML,
    XXE_XML,
    build_pdf,
    corrupt_pdf,
    encrypted_pdf,
    inconsistent_pdf,
    invoice_pdf,
    letter_pdf,
    quote_pdf,
    reminder_pdf,
    scanned_pdf,
)

TENANT = uuid.uuid4()


# --------------------------------------------------------------------------- #
# Path safety
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "raw",
    [
        "../../etc/passwd",
        "..\\..\\windows\\system32\\config",
        "/absolute/path",
        "C:\\Users\\Public\\evil",
        "\\\\server\\share\\file",
        "....//....//escape",
    ],
)
def test_path_traversal_never_survives_normalisation(raw: str) -> None:
    segment = normalise_segment(raw)
    assert "/" not in segment
    assert "\\" not in segment
    assert segment not in {"", ".", ".."}


@pytest.mark.parametrize("raw", ["", "   ", "...", "..", "/", "\\"])
def test_empty_and_degenerate_names_get_a_fallback(raw: str) -> None:
    assert normalise_segment(raw, fallback="ohne-kunde") == "ohne-kunde"


@pytest.mark.parametrize("reserved", ["CON", "con.txt", "PRN", "aux", "COM1", "lpt9.pdf"])
def test_windows_device_names_are_defused(reserved: str) -> None:
    assert normalise_segment(reserved).startswith("_")


def test_umlauts_are_transliterated_not_dropped() -> None:
    # A customer called "Grün & Söhne" must stay recognisable in the archive.
    assert normalise_segment("Grün & Söhne GmbH") == "Gruen-Soehne-GmbH"
    assert normalise_segment("Straße 1") == "Strasse-1"


def test_bidi_override_cannot_disguise_a_segment() -> None:
    assert "\u202e" not in normalise_segment("rechnung\u202egpj.exe")


def test_build_key_joins_normalised_segments() -> None:
    key = build_key("alpha", "Grün GmbH", "P-001", "2026", filename="Rechnung.pdf")
    assert key == "alpha/Gruen-GmbH/P-001/2026/Rechnung.pdf"


def test_overlong_key_is_refused_rather_than_truncated() -> None:
    with pytest.raises(StorageError) as error:
        build_key(*["x" * 79] * 20, filename="a.pdf")
    assert error.value.code == "key_too_long"


def test_store_refuses_a_key_that_escapes_the_root(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = LocalObjectStore(tmp_path / "archive")
    for key in ("../outside.pdf", "/etc/passwd", "a\\b.pdf"):
        with pytest.raises(StorageError):
            store.put(key, b"x")


def test_store_never_overwrites_silently(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = LocalObjectStore(tmp_path / "archive")
    store.put("t/k/f.pdf", b"first")
    with pytest.raises(StorageError) as error:
        store.put("t/k/f.pdf", b"second")
    assert error.value.code == "key_exists"
    assert store.read("t/k/f.pdf") == b"first"


def test_collision_produces_a_new_deterministic_key(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = LocalObjectStore(tmp_path / "archive")
    first = store.put_without_collision("t/k/rechnung.pdf", b"a")
    second = store.put_without_collision("t/k/rechnung.pdf", b"b")
    third = store.put_without_collision("t/k/rechnung.pdf", b"c")
    assert first.key == "t/k/rechnung.pdf"
    assert second.key == "t/k/rechnung-2.pdf"
    assert third.key == "t/k/rechnung-3.pdf"
    # The first file is untouched - that is the property that matters.
    assert store.read("t/k/rechnung.pdf") == b"a"


def test_identical_content_is_adopted_rather_than_duplicated(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The crash-recovery property, at the level that owns it.

    A release that wrote its file and then failed before committing leaves an
    object nothing points at. Storing the same bytes again is that same object,
    not a collision: the second call must return the first key and must not
    create a second file.
    """
    store = LocalObjectStore(tmp_path / "archive")
    first = store.put_without_collision("t/k/rechnung.pdf", b"same-bytes")
    second = store.put_without_collision("t/k/rechnung.pdf", b"same-bytes")

    assert first.key == second.key == "t/k/rechnung.pdf"
    assert second.sha256 == first.sha256
    files = sorted(p for p in (tmp_path / "archive").rglob("*") if p.is_file())
    assert len(files) == 1, files


def test_adoption_only_ever_matches_on_the_bytes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A different document at the same name is never adopted or overwritten.

    Two documents whose destinations derive the same filename are a genuine
    collision and still get their own key. What must never happen is the third
    possibility: treating somebody else's file as this document's archive copy.
    """
    store = LocalObjectStore(tmp_path / "archive")
    store.put_without_collision("t/k/rechnung.pdf", b"document-one")
    other = store.put_without_collision("t/k/rechnung.pdf", b"document-two")

    assert other.key == "t/k/rechnung-2.pdf"
    # The first document is byte for byte where it was.
    assert store.read("t/k/rechnung.pdf") == b"document-one"
    assert store.read("t/k/rechnung-2.pdf") == b"document-two"

    # And recovering *that* document adopts its own copy, not the neighbour's.
    again = store.put_without_collision("t/k/rechnung.pdf", b"document-two")
    assert again.key == "t/k/rechnung-2.pdf"
    files = sorted(p for p in (tmp_path / "archive").rglob("*") if p.is_file())
    assert len(files) == 2, files


def test_content_hash_reports_absence_and_identity(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import hashlib

    store = LocalObjectStore(tmp_path / "archive")
    assert store.content_hash("t/k/missing.pdf") is None
    store.put("t/k/f.pdf", b"payload")
    assert store.content_hash("t/k/f.pdf") == hashlib.sha256(b"payload").hexdigest()


def test_content_hash_refuses_a_key_that_leaves_the_archive(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """An escaping key stays loud - it is not reported as "nothing there"."""
    store = LocalObjectStore(tmp_path / "archive")
    for key in ("../outside.pdf", "/etc/passwd", "a\\b.pdf"):
        with pytest.raises(StorageError):
            store.content_hash(key)


def test_stored_object_reports_the_digest_of_what_was_written(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import hashlib

    store = LocalObjectStore(tmp_path / "archive")
    stored = store.put("t/k/f.bin", b"payload")
    assert stored.sha256 == hashlib.sha256(b"payload").hexdigest()
    assert stored.size == 7


# --------------------------------------------------------------------------- #
# File type detection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"%PDF-1.7\n...", "pdf"),
        (b"\x89PNG\r\n\x1a\n\x00", "png"),
        (b"\xff\xd8\xff\xe0stuff", "jpeg"),
        (b"<?xml version='1.0'?><a/>", "xml"),
        (b"PK\x03\x04\x14\x00", "zip"),
        (b"plain readable text", "text"),
        (b"\x00\x01\x02\x03\xfe\xff", "unknown"),
    ],
)
def test_signature_detection(payload: bytes, expected: str) -> None:
    assert sniff_kind(payload) == expected


def test_a_pdf_extension_over_other_bytes_is_reported_as_a_mismatch() -> None:
    result = detect(
        b"\x89PNG\r\n\x1a\n\x00", declared_content_type="application/pdf", extension=".pdf"
    )
    assert result.kind == "png"
    assert result.mismatch is True
    assert result.mismatch_reason == "extension_mismatch"
    # The bytes win: the archive must not inherit the sender's claim.
    assert result.content_type == "image/png"


def test_a_lying_content_type_is_reported() -> None:
    result = detect(b"%PDF-1.4\n", declared_content_type="image/png", extension=".pdf")
    assert result.kind == "pdf"
    assert result.mismatch is True
    assert result.mismatch_reason == "content_type_mismatch"


def test_xml_naming_variants_are_not_a_mismatch() -> None:
    result = detect(b"<?xml version='1.0'?><a/>", declared_content_type="text/xml",
                    extension=".xml")
    assert result.mismatch is False


def test_unrecognised_bytes_do_not_invent_a_type() -> None:
    result = detect(b"\x00\x01\x02\xff", declared_content_type="application/pdf",
                    extension=".pdf")
    assert result.content_type is None
    assert result.mismatch is False


def test_office_and_zip_are_not_supported_in_this_phase() -> None:
    assert is_supported("zip") is False
    assert is_supported("office") is False
    assert is_supported("pdf") is True


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #
def test_pdf_with_a_text_layer_is_read_deterministically() -> None:
    result = extract(invoice_pdf(), kind="pdf", limit=100_000)
    assert result.status is ExtractionStatus.succeeded
    assert result.method == "pdf_text"
    assert "RE-2026-0042" in result.text


def test_a_scan_reports_ocr_unavailable_rather_than_guessing() -> None:
    result = extract(scanned_pdf(), kind="pdf", limit=100_000)
    assert result.status is ExtractionStatus.ocr_unavailable
    assert result.needs_ocr is True
    assert "manuell" in (result.error_message or "")


def test_images_report_ocr_unavailable() -> None:
    result = extract(b"\x89PNG\r\n\x1a\n", kind="png", limit=1000)
    assert result.status is ExtractionStatus.ocr_unavailable
    assert result.needs_ocr is True


def test_password_protected_pdf_is_refused_not_circumvented() -> None:
    result = extract(encrypted_pdf(), kind="pdf", limit=100_000)
    assert result.status is ExtractionStatus.unsupported
    assert result.error_code == "pdf_encrypted"


def test_a_corrupt_pdf_fails_without_raising() -> None:
    result = extract(corrupt_pdf(), kind="pdf", limit=100_000)
    assert result.status in {ExtractionStatus.failed, ExtractionStatus.ocr_unavailable}
    assert result.error_code is not None


def test_an_empty_file_is_reported_as_empty() -> None:
    result = extract(b"", kind="text", limit=1000)
    assert result.error_code == "empty_file"


def test_extracted_text_carries_no_byte_the_database_refuses() -> None:
    """Real PDFs emit NUL from some font encodings.

    PostgreSQL rejects ``\\x00`` in a ``text`` column, so an ordinary invoice
    would take the whole analysis down. Found by the Phase 3 live canary on a
    genuine invoice PDF, which is why it is pinned here.
    """
    pdf = build_pdf(["Invoice number AB7XK2Q9"])
    # Inject the byte the way a real font encoding does: into the content stream.
    damaged = pdf.replace(b"AB7XK2Q9", b"AB7XK2Q9\x00-0001")
    result = extract(damaged, kind="pdf", limit=100_000)
    assert "\x00" not in result.text

    from mailflow.modules.documents.extraction import sanitise_text

    # A space, not deletion: merging the tokens would invent "ab", a string that
    # is nowhere in the document.
    assert sanitise_text("a\x00b") == "a b"
    assert sanitise_text("a\x07b\x1bc") == "a b c"
    # Layout characters are content, not noise.
    assert sanitise_text("Zeile 1\nZeile 2\tSpalte\r\n") == "Zeile 1\nZeile 2\tSpalte\r\n"


def test_a_control_character_does_not_fuse_two_tokens_into_a_number() -> None:
    """Regression from the Phase 3 live canary on a real invoice.

    The number stood in the text layer as ``AB7XK2Q9\\x000001``. Deleting the
    byte produced ``AB7XK2Q90001`` - a plausible-looking invoice number that
    appears nowhere in the document.
    """
    recognised = invoice_fields.recognise("Invoice number AB7XK2Q9\x000001")
    assert recognised.value("invoice_number") == "AB7XK2Q9"


@pytest.mark.parametrize(
    "phrase",
    [
        "VAT - Austria 20% on 90.00",
        "VAT Germany 19% included",
        "VAT number: NOTAVATID",
    ],
)
def test_prose_is_not_mistaken_for_a_vat_id(phrase: str) -> None:
    """Also from the canary: "VAT - Austria 20%" was read as "AUSTRIA20".

    A recognised-but-wrong identifier is worse than none - it looks like a fact,
    and the customer matcher weighs a VAT id higher than anything else.
    """
    recognised = invoice_fields.recognise(phrase)
    assert recognised.value("issuer_vat_id") is None


@pytest.mark.parametrize(
    "candidate",
    ["AUSTRIA20", "GERMANY19", "XX12345678", "ZZ99999999"],
)
def test_an_unknown_country_prefix_is_refused(candidate: str) -> None:
    assert invoice_fields.vat_id_is_plausible(candidate) is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Total €108.00", Decimal("108.00")),
        ("Gesamtbetrag EUR 1.200,00", Decimal("1200.00")),
        ("Total $99.50", Decimal("99.50")),
        # A euro sign the PDF font could not be mapped becomes U+FFFD; the
        # amount must still be found.
        ("Total �108.00", Decimal("108.00")),
    ],
)
def test_a_currency_symbol_before_the_amount_does_not_hide_it(
    text: str, expected: Decimal
) -> None:
    recognised = invoice_fields.recognise(text)
    assert recognised.decimal("gross_amount") == expected


@pytest.mark.parametrize(
    "line",
    [
        "Total excluding tax 90.00",
        "Summe ohne Umsatzsteuer 90,00",
        "Betrag exkl. MwSt. 90,00",
        "Net of tax 90.00",
    ],
)
def test_a_net_line_is_not_read_as_a_tax_amount(line: str) -> None:
    """Also from the canary: "Total excluding tax €90.00" became tax = 90.00.

    That contradicted the gross total and, but for the validation check, would
    have reached the reviewer as a recognised value.
    """
    recognised = invoice_fields.recognise(line)
    assert recognised.decimal("tax_amount") is None


def test_a_tax_label_still_matches_when_it_really_is_one() -> None:
    recognised = invoice_fields.recognise(
        "Nettobetrag: 90,00\nUmsatzsteuer 20%: 18,00\nGesamtbetrag: 108,00"
    )
    assert recognised.decimal("net_amount") == Decimal("90.00")
    assert recognised.decimal("tax_amount") == Decimal("18.00")
    assert recognised.decimal("gross_amount") == Decimal("108.00")
    assert invoice_fields.validate(recognised, document_type="invoice") == [
        issue
        for issue in invoice_fields.validate(recognised, document_type="invoice")
        if issue["code"] != "amount_mismatch"
    ]


@pytest.mark.parametrize("word", ["Austria", "private", "adjustment", "August"])
def test_a_tax_label_is_not_matched_inside_a_longer_word(word: str) -> None:
    recognised = invoice_fields.recognise(f"{word} 20 on 90.00")
    assert recognised.decimal("tax_amount") is None


def test_extraction_never_raises_on_arbitrary_bytes() -> None:
    for payload in (b"", b"\x00" * 100, b"%PDF-", b"<", bytes(range(256))):
        for kind in ("pdf", "xml", "text", "png", "unknown"):
            assert extract(payload, kind=kind, limit=1000) is not None


# --------------------------------------------------------------------------- #
# Structured invoices
# --------------------------------------------------------------------------- #
def test_cii_invoice_is_parsed_field_by_field() -> None:
    invoice = parse_xml(CII_INVOICE_XML)
    assert invoice.syntax == "cii"
    assert invoice.document_type == "invoice"
    assert invoice.invoice_number == "RE-2026-0815"
    assert invoice.invoice_date == date(2026, 3, 14)
    assert invoice.service_date == date(2026, 2, 28)
    assert invoice.due_date == date(2026, 3, 28)
    assert invoice.currency == "EUR"
    assert invoice.net_amount == Decimal("1000.00")
    assert invoice.tax_amount == Decimal("200.00")
    assert invoice.gross_amount == Decimal("1200.00")
    assert invoice.iban == TEST_IBAN
    assert invoice.order_number == "BST-9911"
    assert invoice.project_reference == "P-001"
    assert invoice.recipient_vat_id == TEST_VAT_AT


def test_ubl_credit_note_stays_a_credit_note() -> None:
    invoice = parse_xml(UBL_CREDIT_NOTE_XML)
    assert invoice.syntax == "ubl"
    # The distinction that keeps money flowing in the right direction.
    assert invoice.document_type == "credit_note"
    assert invoice.invoice_number == "GS-2026-0001"
    assert invoice.gross_amount == Decimal("120.00")


def test_entity_expansion_is_refused_before_parsing() -> None:
    with pytest.raises(XmlInvoiceError) as error:
        parse_xml(XXE_XML)
    assert error.value.code == "xml_doctype_rejected"


def test_unknown_xml_is_not_treated_as_an_invoice() -> None:
    with pytest.raises(XmlInvoiceError) as error:
        parse_xml(UNKNOWN_XML)
    assert error.value.code == "xml_not_an_invoice"


def test_an_oversized_xml_is_refused() -> None:
    with pytest.raises(XmlInvoiceError) as error:
        parse_xml(b"<a>" + b"x" * (13 * 1024 * 1024) + b"</a>")
    assert error.value.code == "xml_too_large"


# --------------------------------------------------------------------------- #
# Normalisation and validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("14.03.2026", date(2026, 3, 14)),
        ("2026-03-14", date(2026, 3, 14)),
        ("14/03/2026", date(2026, 3, 14)),
        ("14. März 2026", date(2026, 3, 14)),
        ("1. Jan 2026", date(2026, 1, 1)),
        ("31.02.2026", None),
        ("nicht ein datum", None),
        ("", None),
    ],
)
def test_date_normalisation(raw: str, expected: date | None) -> None:
    assert invoice_fields.normalise_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.234,56", Decimal("1234.56")),
        ("1,234.56", Decimal("1234.56")),
        ("1 234,56 EUR", Decimal("1234.56")),
        ("€ 1.200,00", Decimal("1200.00")),
        ("-45,00", Decimal("-45.00")),
        ("999", Decimal("999")),
        ("keine zahl", None),
        ("", None),
    ],
)
def test_amount_normalisation_is_exact(raw: str, expected: Decimal | None) -> None:
    result = invoice_fields.normalise_amount(raw)
    assert result == expected
    if result is not None:
        # The whole point of Decimal: no binary float ever appears.
        assert isinstance(result, Decimal)


def test_money_arithmetic_stays_exact() -> None:
    net = invoice_fields.normalise_amount("0,10")
    tax = invoice_fields.normalise_amount("0,20")
    assert net is not None and tax is not None
    assert net + tax == Decimal("0.30")


@pytest.mark.parametrize(
    ("candidate", "valid"),
    [
        (TEST_IBAN, True),
        ("DE02 1203 0000 0000 2020 51", True),
        ("DE02120300000000202052", False),  # checksum broken
        ("XX02120300000000202051", False),
        ("DE0212", False),
        ("not an iban", False),
    ],
)
def test_iban_checksum(candidate: str, valid: bool) -> None:
    assert invoice_fields.iban_is_valid(candidate) is valid


@pytest.mark.parametrize(
    ("candidate", "plausible"),
    [
        (TEST_VAT_AT, True),
        ("DE123456789", True),
        ("ATU1234567", False),    # one digit short
        ("DE12345678", False),    # one digit short
        ("XY1234567890", False),  # XY is not a VAT country
        ("NO123456789MVA", True),  # known country, no exact pattern on file
        ("DE", False),
    ],
)
def test_vat_id_plausibility(candidate: str, plausible: bool) -> None:
    assert invoice_fields.vat_id_is_plausible(candidate) is plausible


def test_net_plus_tax_must_equal_gross() -> None:
    recognised = invoice_fields.recognise(
        "Rechnungsnummer: R-1\nNettobetrag: 1.000,00\nUmsatzsteuer: 200,00\n"
        "Gesamtbetrag: 1.500,00"
    )
    issues = invoice_fields.validate(recognised, document_type="invoice")
    assert any(issue["code"] == "amount_mismatch" for issue in issues)


def test_a_validation_code_never_reaches_a_person_as_a_code() -> None:
    """The gate says what was found, not which identifier we filed it under.

    `amount_mismatch` used to be joined into the gate's sentence verbatim and
    shown to reviewers, who have no way to know what it means.
    """
    described = invoice_fields.describe_validation_issues(["amount_mismatch"])
    assert described == "Die erkannten Rechnungsbeträge stimmen rechnerisch nicht überein."
    assert "amount_mismatch" not in described
    assert "_" not in described


def test_every_validation_code_the_module_mints_has_a_sentence() -> None:
    """A code added to `validate` without a label would leak as an unnamed
    finding; this pins the two together."""
    minted = {
        "amount_mismatch", "negative_amount", "invalid_iban", "invalid_vat_id",
        "due_before_invoice", "missing_invoice_number", "invalid_currency",
    }
    assert minted <= set(invoice_fields.VALIDATION_ISSUE_LABELS)
    for label in invoice_fields.VALIDATION_ISSUE_LABELS.values():
        assert label.endswith(".") and label[0].isupper()


def test_several_codes_become_several_sentences_without_duplicates() -> None:
    described = invoice_fields.describe_validation_issues(
        ["amount_mismatch", "invalid_iban", "invalid_iban"]
    )
    assert "Rechnungsbeträge" in described
    assert described.count("IBAN") == 1


def test_an_unknown_code_is_counted_rather_than_printed() -> None:
    """A future code must be able to appear without leaking into the interface."""
    described = invoice_fields.describe_validation_issues(
        ["amount_mismatch", "something_new_we_added_later"]
    )
    assert "something_new_we_added_later" not in described
    assert "Ein weiterer Prüfhinweis liegt vor." in described

    many = invoice_fields.describe_validation_issues(["code_a", "code_b"])
    assert "code_a" not in many and "code_b" not in many
    assert many == "2 weitere Prüfhinweise liegen vor."


def test_no_validation_issues_still_reads_as_a_sentence() -> None:
    described = invoice_fields.describe_validation_issues([])
    assert described == "Es liegen offene Validierungshinweise vor."
    assert not described.endswith(": ")


def test_the_amount_gate_detail_carries_no_invoice_value() -> None:
    """A gate detail is stored on the decision and handed to the browser, so it
    must name the kind of contradiction and never the amounts behind it."""
    described = invoice_fields.describe_validation_issues(["amount_mismatch"])
    assert not re.search(r"\d", described)


def test_rounding_slack_does_not_produce_a_false_alarm() -> None:
    recognised = invoice_fields.recognise(
        "Rechnungsnummer: R-1\nNettobetrag: 1.000,00\nUmsatzsteuer: 200,00\n"
        "Gesamtbetrag: 1.200,01"
    )
    issues = invoice_fields.validate(recognised, document_type="invoice")
    assert not any(issue["code"] == "amount_mismatch" for issue in issues)


def test_a_negative_total_is_only_acceptable_for_a_credit_note() -> None:
    recognised = invoice_fields.recognise("Rechnungsnummer: R-1\nGesamtbetrag: -120,00")
    as_invoice = invoice_fields.validate(recognised, document_type="invoice")
    as_credit = invoice_fields.validate(recognised, document_type="credit_note")
    assert any(issue["code"] == "negative_amount" for issue in as_invoice)
    assert not any(issue["code"] == "negative_amount" for issue in as_credit)


def test_a_missing_invoice_number_is_reported() -> None:
    recognised = invoice_fields.recognise("Rechnung\nGesamtbetrag: 100,00")
    issues = invoice_fields.validate(recognised, document_type="invoice")
    assert any(issue["code"] == "missing_invoice_number" for issue in issues)


def test_a_due_date_before_the_invoice_date_is_reported() -> None:
    recognised = invoice_fields.recognise(
        "Rechnungsnummer: R-1\nRechnungsdatum: 14.03.2026\nFällig am: 01.03.2026"
    )
    issues = invoice_fields.validate(recognised, document_type="invoice")
    assert any(issue["code"] == "due_before_invoice" for issue in issues)


def test_recognition_keeps_raw_and_normalised_apart() -> None:
    recognised = invoice_fields.recognise("Gesamtbetrag: 1.234,56 EUR")
    candidate = recognised.fields["gross_amount"]
    assert candidate.raw_value.strip().startswith("1.234,56")
    assert candidate.normalized_value == "1234.56"
    assert candidate.evidence  # a reviewer can find it in the document


def test_a_field_that_is_absent_stays_none() -> None:
    recognised = invoice_fields.recognise("Ein Brief ohne jede Rechnungsangabe.")
    assert recognised.value("invoice_number") is None
    assert recognised.value("gross_amount") is None
    assert "invoice_number" not in recognised.fields


def test_a_filename_hint_never_outranks_the_document() -> None:
    recognised = invoice_fields.recognise(
        "Rechnungsnummer: RE-999", filename="Rechnung-111.pdf"
    )
    assert recognised.value("invoice_number") == "RE-999"


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #
def _classify_pdf(payload: bytes, **kwargs: object) -> classification.Classification:
    result = extract(payload, kind="pdf", limit=100_000)
    recognised = invoice_fields.recognise(result.text)
    return classification.classify_text(
        result.text,
        has_recognised_amount=recognised.value("gross_amount") is not None,
        has_recognised_number=recognised.value("invoice_number") is not None,
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_full_invoice_reaches_the_confident_band() -> None:
    verdict = _classify_pdf(invoice_pdf())
    assert verdict.document_type is DocumentType.invoice
    assert verdict.confidence >= classification.MANUAL_REVIEW_BELOW
    assert len(verdict.signals) > 3  # the verdict is explained, not asserted


def test_a_single_keyword_cannot_produce_a_confident_invoice() -> None:
    verdict = classification.classify_text("Betreff: Rechnung")
    assert verdict.confidence < classification.MANUAL_REVIEW_BELOW
    assert verdict.document_type is DocumentType.unknown


def test_a_reminder_is_not_an_invoice_although_it_says_rechnung() -> None:
    verdict = _classify_pdf(reminder_pdf())
    assert verdict.document_type is DocumentType.reminder


def test_a_quotation_is_not_an_invoice() -> None:
    verdict = _classify_pdf(quote_pdf())
    assert verdict.document_type is DocumentType.quote


def test_a_letter_is_neither() -> None:
    verdict = _classify_pdf(letter_pdf())
    assert verdict.document_type is DocumentType.other
    assert verdict.confidence < classification.MANUAL_REVIEW_BELOW


def test_a_structured_invoice_outranks_every_heuristic() -> None:
    verdict = classification.classify_structured("invoice", "cii")
    assert verdict.method is ClassificationMethod.structured_xml
    assert verdict.confidence == classification.STRUCTURED_CONFIDENCE
    # Even a machine-readable invoice is not 1.0 - the source can be wrong.
    assert verdict.confidence < 1.0


def test_text_classification_never_claims_certainty() -> None:
    padded = "Rechnung " * 50 + "Rechnungsnummer: R-1 Gesamtbetrag: 100,00 EUR Umsatzsteuer 20,00"
    verdict = classification.classify_text(
        padded, has_recognised_amount=True, has_recognised_number=True
    )
    assert verdict.confidence <= 0.90


def test_manual_review_is_forced_by_a_validation_issue() -> None:
    confident = classification.Classification(
        document_type=DocumentType.invoice,
        confidence=0.95,
        method=ClassificationMethod.text_heuristics,
    )
    # High confidence does not exempt a contradictory document from review.
    assert classification.requires_manual_review(confident, has_issues=True) is True
    assert classification.requires_manual_review(confident, has_issues=False) is False


def test_an_unknown_type_always_requires_review() -> None:
    verdict = classification.Classification(
        document_type=DocumentType.unknown,
        confidence=0.99,
        method=ClassificationMethod.format_only,
    )
    assert classification.requires_manual_review(verdict, has_issues=False) is True


def test_inconsistent_amounts_force_review() -> None:
    result = extract(inconsistent_pdf(), kind="pdf", limit=100_000)
    recognised = invoice_fields.recognise(result.text)
    issues = invoice_fields.validate(recognised, document_type="invoice")
    assert issues
    verdict = classification.classify_text(result.text, has_recognised_amount=True,
                                           has_recognised_number=True)
    assert classification.requires_manual_review(verdict, has_issues=bool(issues)) is True


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #
def _customer(name: str, *, number: str | None = None, domains: list[str] | None = None,
              status: CustomerStatus = CustomerStatus.active) -> Customer:
    customer = Customer(
        name=name,
        customer_number=number,
        known_email_domains=domains or [],
        status=status,
    )
    customer.id = uuid.uuid4()
    customer.tenant_id = TENANT
    return customer


def _project(name: str, *, number: str | None = None, customer: Customer | None = None,
             status: ProjectStatus = ProjectStatus.active) -> Project:
    project = Project(name=name, project_number=number, status=status)
    project.id = uuid.uuid4()
    project.tenant_id = TENANT
    project.customer_id = customer.id if customer else None
    return project


def test_a_customer_number_beats_a_name_resemblance() -> None:
    right = _customer("Ganz Anders GmbH", number="C-001")
    wrong = _customer("Muster GmbH")
    outcome = matching.match(
        [right, wrong],
        [],
        matching.MatchInput(customer_number="C-001", issuer_name="Muster GmbH"),
    )
    assert outcome.customer_id == right.id


def test_a_vat_id_recorded_on_a_customer_matches() -> None:
    customer = _customer("Testkunde", domains=[f"vat:{TEST_VAT_AT}"])
    outcome = matching.match(
        [customer], [], matching.MatchInput(recipient_vat_id=TEST_VAT_AT)
    )
    assert outcome.customer_id == customer.id
    assert any(signal.signal == "vat_id" for signal in outcome.signals)


def test_an_email_domain_matches_a_customer() -> None:
    customer = _customer("Kunde", domains=["kunde.example.com"])
    outcome = matching.match(
        [customer], [], matching.MatchInput(sender_address="buchhaltung@kunde.example.com")
    )
    assert outcome.customer_id == customer.id


def test_the_legal_form_does_not_prevent_a_name_match() -> None:
    customer = _customer("Muster")
    outcome = matching.match(
        [customer], [], matching.MatchInput(issuer_name="Muster GmbH", customer_number="C-001")
    )
    assert any(signal.signal.startswith("name") for signal in outcome.signals)


def test_two_equally_good_customers_produce_a_conflict_and_no_preselection() -> None:
    first = _customer("Doppelt GmbH", number="C-777")
    second = _customer("Doppelt GmbH", number="C-777")
    outcome = matching.match(
        [first, second], [], matching.MatchInput(customer_number="C-777")
    )
    assert outcome.customer_id is None
    assert outcome.conflicts
    assert outcome.conflicts[0]["kind"] == "ambiguous_customer"


def test_an_inactive_customer_is_never_proposed() -> None:
    inactive = _customer("Alt GmbH", number="C-001", status=CustomerStatus.inactive)
    outcome = matching.match([inactive], [], matching.MatchInput(customer_number="C-001"))
    assert outcome.customer_id is None


def test_a_weak_signal_does_not_reach_preselection() -> None:
    customer = _customer("Beispiel GmbH")
    outcome = matching.match(
        [customer], [], matching.MatchInput(mail_subject="etwas über Beispiel")
    )
    # Nothing matched hard enough; the reviewer chooses.
    assert outcome.customer_id is None
    assert outcome.customer_confidence < matching.PRESELECT_THRESHOLD


def test_a_project_of_another_customer_is_not_offered() -> None:
    customer = _customer("Kunde A", number="C-001")
    other = _customer("Kunde B", number="C-002")
    foreign_project = _project("Projekt B", number="P-001", customer=other)
    outcome = matching.match(
        [customer, other],
        [foreign_project],
        matching.MatchInput(customer_number="C-001", project_reference="P-001"),
    )
    assert outcome.customer_id == customer.id
    assert outcome.project_id is None


def test_a_project_number_in_the_document_matches() -> None:
    customer = _customer("Kunde", number="C-001")
    project = _project("Halle", number="P-001", customer=customer)
    outcome = matching.match(
        [customer],
        [project],
        matching.MatchInput(customer_number="C-001", project_reference="P-001"),
    )
    assert outcome.project_id == project.id
    assert outcome.project_confidence >= matching.PRESELECT_THRESHOLD


def test_the_only_active_project_is_a_hint_but_not_a_preselection() -> None:
    customer = _customer("Kunde", number="C-001")
    project = _project("Einziges", customer=customer)
    outcome = matching.match([customer], [project], matching.MatchInput(customer_number="C-001"))
    assert outcome.project_id is None  # below the threshold on purpose
    assert any(signal.signal == "only_project" for signal in outcome.signals)


def test_an_inactive_project_is_never_proposed() -> None:
    customer = _customer("Kunde", number="C-001")
    project = _project("Alt", number="P-001", customer=customer,
                       status=ProjectStatus.archived)
    outcome = matching.match(
        [customer], [project],
        matching.MatchInput(customer_number="C-001", project_reference="P-001"),
    )
    assert outcome.project_id is None


def test_agreeing_signals_raise_the_confidence() -> None:
    single = _customer("Kunde", number="C-001")
    combined = _customer("Kunde", number="C-001", domains=["kunde.example.com"])
    weak = matching.match([single], [], matching.MatchInput(customer_number="C-001"))
    strong = matching.match(
        [combined],
        [],
        matching.MatchInput(customer_number="C-001",
                            sender_address="a@kunde.example.com"),
    )
    assert strong.customer_confidence > weak.customer_confidence


def test_every_proposal_carries_a_readable_reason() -> None:
    customer = _customer("Kunde", number="C-001")
    outcome = matching.match([customer], [], matching.MatchInput(customer_number="C-001"))
    assert outcome.reasons
    assert all(isinstance(reason, str) and reason for reason in outcome.reasons)


def test_no_candidates_produces_an_honest_empty_result() -> None:
    outcome = matching.match([], [], matching.MatchInput(customer_number="C-001"))
    assert outcome.customer_id is None
    assert outcome.customer_confidence == 0.0
    assert "kein Kunde" in " ".join(outcome.reasons)


def test_a_previous_decision_is_a_signal_not_a_rule() -> None:
    remembered = _customer("Erinnert GmbH")
    outcome = matching.match(
        [remembered], [], matching.MatchInput(), previous_customer_ids=(remembered.id,)
    )
    # It contributes, but on its own it stays below the preselect threshold.
    assert outcome.customer_id is None
    assert any(signal.signal == "previous_decision" for signal in outcome.signals)


# --------------------------------------------------------------------------- #
# Archive paths
# --------------------------------------------------------------------------- #
def test_archive_target_follows_the_business_layout() -> None:
    target = archiving.build_target(
        tenant_id=TENANT,
        tenant_slug="alpha",
        customer_name="Grün & Söhne GmbH",
        project_name="Halle Nord",
        document_type=DocumentType.invoice,
        reference_date=date(2026, 3, 14),
        safe_name="Rechnung.pdf",
        detected_kind="pdf",
        invoice_number="RE-2026-0042",
    )
    # The tenant's own namespace: its id, so two tenants can never share a
    # directory, followed by the slug so the folder is still recognisable.
    namespace = f"{TENANT}-alpha"
    assert target.segments == (
        namespace, "Gruen-Soehne-GmbH", "Halle-Nord", "2026", "Rechnungen",
    )
    assert target.object_key.startswith(
        f"{namespace}/Gruen-Soehne-GmbH/Halle-Nord/2026/Rechnungen/"
    )
    assert target.filename.startswith("2026-03-14-RE-2026-0042")
    assert target.filename.endswith(".pdf")


def test_the_extension_follows_the_verified_type_not_the_claim() -> None:
    target = archiving.build_target(
        tenant_id=TENANT,
        tenant_slug="alpha",
        customer_name="K",
        project_name="P",
        document_type=DocumentType.invoice,
        reference_date=date(2026, 1, 1),
        safe_name="rechnung.pdf",
        detected_kind="png",  # the bytes say PNG
        invoice_number="R-1",
    )
    assert target.filename.endswith(".png")


def test_a_missing_date_does_not_invent_a_year() -> None:
    target = archiving.build_target(
        tenant_id=TENANT,
        tenant_slug="alpha",
        customer_name=None,
        project_name=None,
        document_type=DocumentType.unknown,
        reference_date=None,
        safe_name="datei.pdf",
        detected_kind="pdf",
        invoice_number=None,
    )
    assert "ohne-datum" in target.segments
    assert "ohne-kunde" in target.segments
    assert "ohne-projekt" in target.segments


def test_a_hostile_customer_name_cannot_escape_the_archive() -> None:
    target = archiving.build_target(
        tenant_id=TENANT,
        tenant_slug="alpha",
        customer_name="../../../etc",
        project_name="..\\..\\windows",
        document_type=DocumentType.invoice,
        reference_date=date(2026, 1, 1),
        safe_name="../../evil.pdf",
        detected_kind="pdf",
        invoice_number="../../R-1",
    )
    assert ".." not in target.object_key
    assert not target.object_key.startswith("/")


def test_each_document_type_has_its_own_folder() -> None:
    folders = {
        archiving.build_target(
            tenant_id=TENANT, tenant_slug="a", customer_name="k", project_name="p",
            document_type=document_type, reference_date=date(2026, 1, 1),
            safe_name="f.pdf", detected_kind="pdf", invoice_number=None,
        ).segments[-1]
        for document_type in DocumentType
    }
    assert len(folders) == len(DocumentType)


def test_idempotency_key_is_stable_and_content_bound() -> None:
    tenant, attachment = uuid.uuid4(), uuid.uuid4()
    first = archiving.idempotency_key(tenant_id=tenant, attachment_id=attachment,
                                      content_hash="abc")
    again = archiving.idempotency_key(tenant_id=tenant, attachment_id=attachment,
                                      content_hash="abc")
    other_content = archiving.idempotency_key(tenant_id=tenant, attachment_id=attachment,
                                              content_hash="def")
    other_tenant = archiving.idempotency_key(tenant_id=uuid.uuid4(),
                                             attachment_id=attachment, content_hash="abc")
    assert first == again
    assert first != other_content
    assert first != other_tenant
