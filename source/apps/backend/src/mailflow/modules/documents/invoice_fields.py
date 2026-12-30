"""Recognition, normalisation and validation of invoice fields.

Three rules run through this module:

* **A field that was not found stays ``None``.** There is no "probably" here. An
  empty result is a fact the reviewer can act on; a guessed value is one they
  cannot distinguish from a real one.
* **Raw and normalised are both kept.** ``1.234,56 EUR`` is what was on the page,
  ``1234.56`` is what the system computes with. A reviewer checking against the
  document needs the former.
* **Validation reports, it does not repair.** When net + tax does not equal
  gross, that contradiction is surfaced. Silently adjusting a number on an
  invoice would be the worst possible behaviour.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from mailflow.modules.documents.models import FieldSource

if TYPE_CHECKING:
    from mailflow.modules.documents.xml_invoice import StructuredInvoice

#: Rounding slack for the net + tax = gross check. Line-level rounding can
#: legitimately shift a header total by a cent or two.
AMOUNT_TOLERANCE = Decimal("0.02")

_EVIDENCE_WINDOW = 90


@dataclass(slots=True)
class FieldCandidate:
    key: str
    raw_value: str
    normalized_value: str | None
    confidence: float
    source: FieldSource
    evidence: str | None = None


@dataclass(slots=True)
class RecognisedInvoice:
    """Everything recognised from one document, with provenance."""

    fields: dict[str, FieldCandidate] = field(default_factory=dict)
    issues: list[dict[str, str]] = field(default_factory=list)

    def put(self, candidate: FieldCandidate) -> None:
        """Keep the more confident candidate for a field."""
        existing = self.fields.get(candidate.key)
        if existing is None or candidate.confidence > existing.confidence:
            self.fields[candidate.key] = candidate

    def value(self, key: str) -> str | None:
        candidate = self.fields.get(key)
        return candidate.normalized_value if candidate else None

    def decimal(self, key: str) -> Decimal | None:
        raw = self.value(key)
        if raw is None:
            return None
        try:
            return Decimal(raw)
        except InvalidOperation:
            return None

    def date(self, key: str) -> date | None:
        raw = self.value(key)
        if raw is None:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #
_MONTHS = {
    "januar": 1, "jan": 1, "february": 2, "februar": 2, "feb": 2, "march": 3, "märz": 3,
    "maerz": 3, "mrz": 3, "mar": 3, "april": 4, "apr": 4, "mai": 5, "may": 5, "juni": 6,
    "jun": 6, "july": 7, "juli": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sept": 9, "sep": 9, "october": 10, "oktober": 10, "okt": 10, "oct": 10,
    "november": 11, "nov": 11, "december": 12, "dezember": 12, "dez": 12, "dec": 12,
}


def normalise_date(raw: str) -> date | None:
    """Parse the date shapes that appear on German and English invoices."""
    value = raw.strip().rstrip(".,;")
    if not value:
        return None

    for pattern in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            parsed = datetime.strptime(value, pattern).date()
        except ValueError:
            continue
        # `%d/%m/%Y` and `%m/%d/%Y` are genuinely ambiguous for day <= 12. The
        # day-first reading is tried first, which is correct for the German
        # market this product serves; ambiguity is flagged by the caller.
        return parsed

    match = re.match(r"^(\d{1,2})\.?\s+([A-Za-zäöüÄÖÜ]+)\.?\s+(\d{4})$", value)
    if match:
        month = _MONTHS.get(match.group(2).lower())
        if month:
            try:
                return date(int(match.group(3)), month, int(match.group(1)))
            except ValueError:
                return None
    return None


def normalise_amount(raw: str) -> Decimal | None:
    """Convert a written amount into a :class:`Decimal`.

    Handles the German ``1.234,56`` and the English ``1,234.56`` by looking at
    which separator comes last, which is the only reliable discriminator without
    knowing the locale.
    """
    value = raw.strip()
    value = re.sub(r"[^\d,.\-]", "", value)
    if not value or not re.search(r"\d", value):
        return None

    negative = value.startswith("-")
    value = value.lstrip("-")

    last_comma = value.rfind(",")
    last_dot = value.rfind(".")
    if last_comma > last_dot:
        value = value.replace(".", "").replace(",", ".")
    elif last_dot > last_comma:
        value = value.replace(",", "")
    else:
        value = value.replace(",", "").replace(".", "")

    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return -amount if negative else amount


def normalise_iban(raw: str) -> str | None:
    value = re.sub(r"\s", "", raw).upper()
    return value if value else None


def iban_is_valid(candidate: str) -> bool:
    """ISO 13616 check: structure plus the mod-97 checksum."""
    value = re.sub(r"\s", "", candidate).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", value):
        return False
    rearranged = value[4:] + value[:4]
    digits = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    try:
        return int(digits) % 97 == 1
    except ValueError:  # pragma: no cover - the regex already excludes this
        return False


#: Length of the national part per country, for the formats a German business
#: actually meets. Countries outside the table are accepted on structure alone.
_VAT_PATTERNS = {
    "DE": r"DE\d{9}",
    "AT": r"ATU\d{8}",
    "CH": r"CHE\d{9}(MWST|TVA|IVA)?",
    "IT": r"IT\d{11}",
    "FR": r"FR[A-Z0-9]{2}\d{9}",
    "NL": r"NL\d{9}B\d{2}",
    "BE": r"BE0\d{9}",
    "PL": r"PL\d{10}",
    "CZ": r"CZ\d{8,10}",
    "ES": r"ES[A-Z0-9]\d{7}[A-Z0-9]",
    "LU": r"LU\d{8}",
    "DK": r"DK\d{8}",
    "SE": r"SE\d{12}",
    "HU": r"HU\d{8}",
}


def normalise_vat_id(raw: str) -> str | None:
    value = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    return value or None


#: Country prefixes a VAT identification number can actually begin with.
#:
#: Without this list the fallback below accepts any two letters, and the phrase
#: "VAT - Austria 20% on ..." on a real invoice was read as the VAT id
#: "AUSTRIA20". A recognised-but-wrong identifier is worse than none: it looks
#: like a fact, and it is the field the customer matcher trusts most.
_VAT_COUNTRIES = frozenset(
    {
        "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "EL", "ES", "FI", "FR",
        "HR", "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO",
        "SE", "SI", "SK",  # EU
        "CH", "GB", "NO", "IS", "LI", "XI",  # EEA / UK / Northern Ireland
    }
)


def vat_id_is_plausible(candidate: str) -> bool:
    value = normalise_vat_id(candidate) or ""
    if len(value) < 8 or len(value) > 16:
        return False
    country = value[:2]
    if country not in _VAT_COUNTRIES:
        return False
    pattern = _VAT_PATTERNS.get(country)
    if pattern:
        return bool(re.fullmatch(pattern, value))
    # A known country with no exact pattern on file: the remainder still has to
    # look like an identifier rather than a sentence, so digits are required.
    remainder = value[2:]
    return bool(re.fullmatch(r"[A-Z0-9]{6,14}", remainder)) and any(
        ch.isdigit() for ch in remainder
    )


_CURRENCY_SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP", "CHF": "CHF"}


def normalise_currency(raw: str) -> str | None:
    value = raw.strip().upper()
    if value in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[value]
    if raw.strip() in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[raw.strip()]
    if re.fullmatch(r"[A-Z]{3}", value):
        return value
    return None


# --------------------------------------------------------------------------- #
# Recognition from free text
# --------------------------------------------------------------------------- #
# The separator between a label and its value. U+2013 EN DASH is included
# because German invoices use it where English would use a colon; it is written
# as an escape so the source stays unambiguous ASCII.
_LABEL = "(?:[ 	]*[:\\-\u2013][ 	]*|[ 	]+)"

_NUMBER_LABELS = (
    r"rechnungs\s?-?\s?nummer", r"rechnungs\s?-?\s?nr\.?", r"rechnung\s+nr\.?",
    r"invoice\s+number", r"invoice\s+no\.?", r"beleg\s?-?\s?nr\.?",
    r"gutschrifts?\s?-?\s?nr\.?",
)
_DATE_LABELS = (
    r"rechnungs\s?-?\s?datum", r"invoice\s+date", r"belegdatum", r"datum",
)
_SERVICE_DATE_LABELS = (
    r"leistungs\s?-?\s?datum", r"leistungszeitraum", r"liefer\s?-?\s?datum",
    r"lieferdatum", r"service\s+date", r"delivery\s+date",
)
_DUE_LABELS = (
    r"fällig\s+am", r"fälligkeits\s?-?\s?datum", r"zahlbar\s+bis", r"due\s+date",
)
_ORDER_LABELS = (
    r"bestell\s?-?\s?nummer", r"bestell\s?-?\s?nr\.?", r"auftrags\s?-?\s?nr\.?",
    r"order\s+number", r"po\s+number", r"purchase\s+order",
)
_PROJECT_LABELS = (
    r"projekt\s?-?\s?nummer", r"projekt\s?-?\s?nr\.?", r"projekt", r"project\s+number",
    r"project\s+reference", r"projektreferenz",
)
_CUSTOMER_LABELS = (
    r"kunden\s?-?\s?nummer", r"kunden\s?-?\s?nr\.?", r"customer\s+number",
    r"customer\s+no\.?", r"debitor(?:en)?\s?-?\s?nr\.?",
)
_NET_LABELS = (
    r"netto\s?-?\s?betrag", r"nettosumme", r"gesamt\s+netto", r"summe\s+netto",
    r"zwischensumme", r"net\s+amount", r"subtotal", r"netto",
)
#: Word boundaries are not cosmetic here: without them ``ust`` matches inside
#: "Austria" and ``vat`` inside "private".
_TAX_LABELS = (
    r"\bumsatzsteuer\b", r"\bmehrwertsteuer\b", r"\bsteuerbetrag\b",
    r"\bust\.?\b", r"\bmwst\.?\b", r"\bvat\b", r"\btax\b",
)

#: Phrases that turn a tax label into a *net* label. A real invoice line
#: "Total excluding tax €90.00" was otherwise read as a tax amount of 90.00,
#: which then contradicted the gross total. Found by the Phase 3 live canary.
_TAX_EXCLUSION = re.compile(
    r"(?:excluding|excl\.?|exclusive\s+of|without|net\s+of|ohne|exkl\.?|zzgl\.?|"
    r"netto)\s*$",
    re.IGNORECASE,
)
_GROSS_LABELS = (
    r"gesamt\s?-?\s?betrag", r"rechnungs\s?-?\s?betrag", r"bruttobetrag",
    r"gesamtsumme", r"endbetrag", r"zahlbetrag", r"total\s+amount", r"grand\s+total",
    r"amount\s+due", r"gesamt\s+brutto", r"brutto", r"gesamt", r"total",
)

# Capture groups for the value that follows a label.
_VALUE_PATTERN = r"([A-Za-z0-9][A-Za-z0-9._/\-]{1,60})"
_DATE_PATTERN = (
    r"(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}\.?\s+[A-Za-zäöüÄÖÜ]+\.?\s+\d{4})"
)
# The trailing lookahead keeps a tax *rate* out of a tax *amount*: on
# "Umsatzsteuer 20%: 200,00" the number to capture is 200,00, and without this
# the 20 would be stored as the tax amount - which then silently breaks the
# net + tax = gross check on every second invoice.
_AMOUNT_PATTERN = (
    r"(-?\s?\d{1,3}(?:[.\s]\d{3})*(?:[.,]\d{2})|-?\s?\d+[.,]\d{2}|-?\s?\d+)(?![ \t]*%)"
)

#: An optional percentage between a label and its amount, as in
#: "Umsatzsteuer 20%: 200,00" or "MwSt. 7,7 %  76,00".
_OPTIONAL_RATE = r"(?:[ \t]*\d{1,2}(?:[.,]\d{1,2})?[ \t]*%)?"

#: An optional currency indicator directly before the amount: "Total €108.00".
#:
#: U+FFFD is in the set deliberately. A PDF whose font encoding the extractor
#: cannot map turns the euro sign into the replacement character, and without
#: this the label and the number stop being adjacent - which is exactly why a
#: real invoice came back with no amounts at all.
_OPTIONAL_CURRENCY = "(?:[ \t]*(?:EUR|USD|CHF|GBP|[€$£�])[ \t]*)?"


def _evidence(text: str, start: int, end: int) -> str:
    left = max(0, start - _EVIDENCE_WINDOW // 2)
    right = min(len(text), end + _EVIDENCE_WINDOW // 2)
    return " ".join(text[left:right].split())[:400]


def _search_labelled(
    text: str,
    labels: tuple[str, ...],
    token: str,
    *,
    reject_when_preceded_by: re.Pattern[str] | None = None,
) -> tuple[str, int, int] | None:
    """Find the first labelled value, skipping matches the caller rules out.

    ``reject_when_preceded_by`` is checked against the text immediately before
    the label, which is how "Total excluding tax" is kept from being read as a
    tax amount.
    """
    for label in labels:
        pattern = re.compile(
            label + _OPTIONAL_RATE + _LABEL + _OPTIONAL_CURRENCY + token, re.IGNORECASE
        )
        for match in pattern.finditer(text):
            if reject_when_preceded_by is not None:
                prefix = text[max(0, match.start() - 40) : match.start()]
                if reject_when_preceded_by.search(prefix):
                    continue
            return match.group(1), match.start(), match.end()
    return None


def recognise(
    text: str,
    *,
    filename: str | None = None,
    mail_subject: str | None = None,
) -> RecognisedInvoice:
    """Recognise invoice fields in extracted document text."""
    result = RecognisedInvoice()
    if not text:
        return result

    def add_labelled(
        key: str,
        labels: tuple[str, ...],
        token: str,
        confidence: float,
        normaliser: Callable[[str], object | None] = str.strip,
        reject_when_preceded_by: re.Pattern[str] | None = None,
    ) -> None:
        found = _search_labelled(
            text, labels, token, reject_when_preceded_by=reject_when_preceded_by
        )
        if not found:
            return
        raw, start, end = found
        normalized = normaliser(raw)
        if normalized is None:
            return
        result.put(
            FieldCandidate(
                key=key,
                raw_value=raw.strip()[:600],
                normalized_value=str(normalized)[:600],
                confidence=confidence,
                source=FieldSource.document_text,
                evidence=_evidence(text, start, end),
            )
        )

    add_labelled("invoice_number", _NUMBER_LABELS, _VALUE_PATTERN, 0.85)
    add_labelled("invoice_date", _DATE_LABELS, _DATE_PATTERN, 0.80, normalise_date)
    add_labelled("service_date", _SERVICE_DATE_LABELS, _DATE_PATTERN, 0.70, normalise_date)
    add_labelled("due_date", _DUE_LABELS, _DATE_PATTERN, 0.70, normalise_date)
    add_labelled("order_number", _ORDER_LABELS, _VALUE_PATTERN, 0.75)
    add_labelled("project_reference", _PROJECT_LABELS, _VALUE_PATTERN, 0.60)
    add_labelled("customer_number", _CUSTOMER_LABELS, _VALUE_PATTERN, 0.75)
    add_labelled("net_amount", _NET_LABELS, _AMOUNT_PATTERN, 0.70, normalise_amount)
    add_labelled(
        "tax_amount", _TAX_LABELS, _AMOUNT_PATTERN, 0.65, normalise_amount,
        reject_when_preceded_by=_TAX_EXCLUSION,
    )
    add_labelled("gross_amount", _GROSS_LABELS, _AMOUNT_PATTERN, 0.75, normalise_amount)

    _recognise_iban(text, result)
    _recognise_vat_ids(text, result)
    _recognise_currency(text, result)

    if filename:
        _recognise_from_filename(filename, result)
    if mail_subject:
        _recognise_from_subject(mail_subject, result)

    return result


def _recognise_iban(text: str, result: RecognisedInvoice) -> None:
    pattern = re.compile(r"\b([A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}[ ]?[A-Z0-9]{0,4})\b")
    for match in pattern.finditer(text):
        candidate = normalise_iban(match.group(1))
        if candidate and iban_is_valid(candidate):
            result.put(
                FieldCandidate(
                    key="iban",
                    raw_value=match.group(1).strip()[:600],
                    normalized_value=candidate,
                    # The mod-97 checksum makes a false positive very unlikely,
                    # so this is one of the few fields that earns a high score
                    # from a single occurrence.
                    confidence=0.95,
                    source=FieldSource.document_text,
                    evidence=_evidence(text, match.start(), match.end()),
                )
            )
            return


def _recognise_vat_ids(text: str, result: RecognisedInvoice) -> None:
    labelled = re.compile(
        r"(?:ust\.?\s?-?\s?id\.?\s?nr\.?|umsatzsteuer\s?-?\s?identifikationsnummer|"
        r"uid\s?-?\s?nr\.?|vat\s?(?:reg\.?)?\s?(?:no\.?|number|id)?)"
        + _LABEL
        + r"([A-Z]{2}[ ]?[A-Z0-9][A-Z0-9 ]{5,16})",
        re.IGNORECASE,
    )
    found: list[tuple[str, int, int]] = [
        (match.group(1), match.start(), match.end()) for match in labelled.finditer(text)
    ]
    if not found:
        bare = re.compile(r"\b((?:DE|ATU?|CHE|FR|IT|NL|BE|PL|CZ|ES|LU|DK|SE|HU)[A-Z0-9]{8,13})\b")
        found = [(m.group(1), m.start(), m.end()) for m in bare.finditer(text)]

    plausible = [
        (normalise_vat_id(raw), raw, start, end)
        for raw, start, end in found
        if vat_id_is_plausible(raw)
    ]
    if not plausible:
        return

    # The first VAT id on an invoice is the issuer's in the overwhelming
    # majority of layouts; a second distinct one is the recipient's. Both stay
    # proposals, and the confidence reflects that this is a convention.
    issuer = plausible[0]
    result.put(
        FieldCandidate(
            key="issuer_vat_id",
            raw_value=issuer[1].strip()[:600],
            normalized_value=issuer[0],
            confidence=0.70,
            source=FieldSource.document_text,
            evidence=_evidence(text, issuer[2], issuer[3]),
        )
    )
    for candidate in plausible[1:]:
        if candidate[0] != issuer[0]:
            result.put(
                FieldCandidate(
                    key="recipient_vat_id",
                    raw_value=candidate[1].strip()[:600],
                    normalized_value=candidate[0],
                    confidence=0.55,
                    source=FieldSource.document_text,
                    evidence=_evidence(text, candidate[2], candidate[3]),
                )
            )
            break


def _recognise_currency(text: str, result: RecognisedInvoice) -> None:
    match = re.search(r"(?<![A-Z])(EUR|USD|CHF|GBP)(?![A-Z])|€|\$|£", text)
    if not match:
        return
    token = match.group(0)
    currency = normalise_currency(token)
    if currency:
        result.put(
            FieldCandidate(
                key="currency",
                raw_value=token,
                normalized_value=currency,
                confidence=0.75,
                source=FieldSource.document_text,
                evidence=_evidence(text, match.start(), match.end()),
            )
        )


def _recognise_from_filename(filename: str, result: RecognisedInvoice) -> None:
    match = re.search(r"(?:RE|RG|INV|Rechnung)[-_ ]?(\d{3,})", filename, re.IGNORECASE)
    if match and "invoice_number" not in result.fields:
        result.put(
            FieldCandidate(
                key="invoice_number",
                raw_value=match.group(0),
                normalized_value=match.group(1),
                # A filename is a hint, not a statement: low on purpose, so it
                # never preselects on its own.
                confidence=0.35,
                source=FieldSource.filename,
                evidence=filename[:400],
            )
        )


def _recognise_from_subject(subject: str, result: RecognisedInvoice) -> None:
    match = re.search(
        r"(?:rechnung|invoice)\s*(?:nr\.?|no\.?|#)?\s*([A-Z0-9][A-Z0-9\-/]{2,})",
        subject,
        re.IGNORECASE,
    )
    if match and "invoice_number" not in result.fields:
        result.put(
            FieldCandidate(
                key="invoice_number",
                raw_value=match.group(0)[:600],
                normalized_value=match.group(1)[:600],
                confidence=0.40,
                source=FieldSource.mail_subject,
                evidence=subject[:400],
            )
        )


def merge_structured(
    result: RecognisedInvoice, structured: StructuredInvoice
) -> RecognisedInvoice:
    """Overlay values from a machine-readable invoice.

    Structured values carry ``0.99``: the document *states* them, so they beat
    every textual candidate. They are still proposals - a person confirms them.
    """
    mapping: list[tuple[str, object]] = [
        ("invoice_number", structured.invoice_number),
        ("invoice_date", structured.invoice_date),
        ("service_date", structured.service_date),
        ("due_date", structured.due_date),
        ("issuer_name", structured.issuer_name),
        ("issuer_vat_id", structured.issuer_vat_id),
        ("recipient_name", structured.recipient_name),
        ("recipient_vat_id", structured.recipient_vat_id),
        ("iban", structured.iban),
        ("currency", structured.currency),
        ("net_amount", structured.net_amount),
        ("tax_amount", structured.tax_amount),
        ("gross_amount", structured.gross_amount),
        ("order_number", structured.order_number),
        ("project_reference", structured.project_reference),
        ("customer_number", structured.customer_number),
        ("payment_reference", structured.payment_reference),
    ]
    for key, value in mapping:
        if value is None or value == "":
            continue
        text_value = value.isoformat() if isinstance(value, date) else str(value)
        result.put(
            FieldCandidate(
                key=key,
                raw_value=text_value[:600],
                normalized_value=text_value[:600],
                confidence=0.99,
                source=FieldSource.structured_xml,
                evidence=f"{structured.syntax.upper()}-Datenfeld",
            )
        )
    return result


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
#: Every validation issue, said in one sentence and without the numbers.
#:
#: Each issue already carries a `message` naming the concrete values - "Netto
#: (1000.00) und Steuer (0.00) ergeben nicht den Bruttobetrag (1200.00)" - and
#: that is what belongs next to the invoice fields, where a reviewer can act on
#: it. These labels are for the places that may not carry document content: a
#: gate detail is stored on the decision row and handed to the browser, so it
#: says *what kind* of contradiction was found and never what the amounts were.
#:
#: One table, next to the codes it describes. A code minted here without an
#: entry is reported as an unnamed finding rather than printed raw.
VALIDATION_ISSUE_LABELS: dict[str, str] = {
    "amount_mismatch": "Die erkannten Rechnungsbeträge stimmen rechnerisch nicht überein.",
    "negative_amount": "Ein Betrag ist negativ, obwohl keine Gutschrift erkannt wurde.",
    "invalid_iban": "Die erkannte IBAN ist nicht gültig.",
    "invalid_vat_id": "Eine erkannte UID-Nummer hat kein gültiges Format.",
    "due_before_invoice": "Das Fälligkeitsdatum liegt vor dem Rechnungsdatum.",
    "missing_invoice_number": "Es wurde keine Rechnungsnummer erkannt.",
    "invalid_currency": "Die Währung ist nicht eindeutig erkannt.",
}


def describe_validation_issues(codes: Iterable[str]) -> str:
    """The sentence a gate shows for a set of validation issue codes.

    A code is an identifier for us, not a sentence for a reviewer, so an
    unrecognised one is counted rather than printed: a future code must be able
    to appear without leaking into the interface. Duplicates collapse - two
    negative amounts are one kind of finding - and the order is the codes' own,
    so the same snapshot always produces the same sentence.
    """
    described: list[str] = []
    unnamed = 0
    for code in sorted(set(codes)):
        label = VALIDATION_ISSUE_LABELS.get(code)
        if label is None:
            unnamed += 1
        elif label not in described:
            described.append(label)

    if unnamed:
        described.append(
            "Ein weiterer Prüfhinweis liegt vor."
            if unnamed == 1
            else f"{unnamed} weitere Prüfhinweise liegen vor."
        )
    # The empty case is the *passing* gate, whose detail is phrased as the
    # failure would be - the same convention every other gate follows.
    return " ".join(described) or "Es liegen offene Validierungshinweise vor."


def validate(result: RecognisedInvoice, *, document_type: str) -> list[dict[str, str]]:
    """Check the recognised values against each other.

    Returns findings; it never changes a value.
    """
    issues: list[dict[str, str]] = []

    net = result.decimal("net_amount")
    tax = result.decimal("tax_amount")
    gross = result.decimal("gross_amount")

    if (
        net is not None
        and tax is not None
        and gross is not None
        and abs((net + tax) - gross) > AMOUNT_TOLERANCE
    ):
        issues.append(
            {
                "code": "amount_mismatch",
                "field": "gross_amount",
                "message": (
                    f"Netto ({net}) und Steuer ({tax}) ergeben nicht den Bruttobetrag "
                    f"({gross})."
                ),
            }
        )

    for key, amount in (("net_amount", net), ("tax_amount", tax), ("gross_amount", gross)):
        if amount is not None and amount < 0 and document_type != "credit_note":
            issues.append(
                {
                    "code": "negative_amount",
                    "field": key,
                    "message": (
                        "Der Betrag ist negativ, das Dokument ist aber nicht als Gutschrift "
                        "erkannt."
                    ),
                }
            )

    iban = result.value("iban")
    if iban and not iban_is_valid(iban):
        issues.append(
            {"code": "invalid_iban", "field": "iban", "message": "Die IBAN ist nicht gültig."}
        )

    for key in ("issuer_vat_id", "recipient_vat_id"):
        vat_value = result.value(key)
        if vat_value and not vat_id_is_plausible(vat_value):
            issues.append(
                {
                    "code": "invalid_vat_id",
                    "field": key,
                    "message": "Die UID-Nummer hat kein gültiges Format.",
                }
            )

    invoice_date = result.date("invoice_date")
    due_date = result.date("due_date")
    if invoice_date and due_date and due_date < invoice_date:
        issues.append(
            {
                "code": "due_before_invoice",
                "field": "due_date",
                "message": "Das Fälligkeitsdatum liegt vor dem Rechnungsdatum.",
            }
        )

    if document_type in {"invoice", "credit_note"} and not result.value("invoice_number"):
        issues.append(
            {
                "code": "missing_invoice_number",
                "field": "invoice_number",
                "message": "Es wurde keine Rechnungsnummer erkannt.",
            }
        )

    currency = result.value("currency")
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        issues.append(
            {
                "code": "invalid_currency",
                "field": "currency",
                "message": "Die Währung ist nicht eindeutig erkannt.",
            }
        )

    return issues
