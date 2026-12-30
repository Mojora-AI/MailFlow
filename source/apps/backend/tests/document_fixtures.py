"""Synthetic documents for the invoice pipeline tests.

Everything here is generated, clearly marked as a test artefact, and contains no
real company, no real VAT id and no real bank account. The IBANs are valid by
checksum because the validator checks the checksum - they belong to no one.

The PDFs are assembled by hand rather than by a renderer: the suite needs a file
with a genuine text layer that ``pypdf`` will read, and building it explicitly
keeps the test independent of a PDF-producing dependency.
"""

from __future__ import annotations

#: A checksum-valid German IBAN from the documentation range.
TEST_IBAN = "DE02120300000000202051"
#: Structurally valid Austrian and German VAT ids for fixtures.
TEST_VAT_AT = "ATU12345675"
TEST_VAT_DE = "DE123456789"


def build_pdf(lines: list[str], *, encrypt_marker: bool = False) -> bytes:
    """A minimal, valid PDF whose text layer contains ``lines``.

    Deliberately hand-rolled: a real PDF writer would be another dependency, and
    the pipeline only needs a file whose content stream ``pypdf`` can read.
    """
    escaped = [
        line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        for line in lines
    ]
    text_ops = "\n".join(
        f"BT /F1 11 Tf 50 {760 - index * 18} Td ({line}) Tj ET"
        for index, line in enumerate(escaped)
    )
    stream = text_ops.encode("latin-1", "replace")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()

    trailer = f"<< /Size {len(objects) + 1} /Root 1 0 R >>"
    if encrypt_marker:
        # Enough to make the "is this protected or merely broken" branch fire,
        # without shipping an actually encrypted file.
        trailer = f"<< /Size {len(objects) + 1} /Root 1 0 R /Encrypt 9 0 R >>"
    out += b"trailer\n" + trailer.encode() + b"\nstartxref\n"
    out += str(xref_at).encode() + b"\n%%EOF\n"
    return bytes(out)


#: A clean invoice: every field present and internally consistent.
INVOICE_PDF_LINES = [
    "TESTFIRMA Muster GmbH - TESTDOKUMENT",
    "Musterstrasse 1, 1010 Wien",
    "",
    "RECHNUNG",
    "",
    "Rechnungsnummer: RE-2026-0042",
    "Rechnungsdatum: 14.03.2026",
    "Leistungsdatum: 28.02.2026",
    "Faellig am: 28.03.2026",
    "",
    "Kundennummer: C-001",
    "Bestellnummer: BST-9911",
    "Projektnummer: P-001",
    "",
    "Empfaenger: Alpha GmbH Customer 1",
    f"UID-Nr: {TEST_VAT_AT}",
    "",
    "Position 1  Beratungsleistung   1.000,00",
    "",
    "Nettobetrag: 1.000,00 EUR",
    "Umsatzsteuer 20%: 200,00 EUR",
    "Gesamtbetrag: 1.200,00 EUR",
    "",
    f"IBAN: {TEST_IBAN}",
]

#: A reminder. Says "Rechnung" repeatedly, and must still not be an invoice.
REMINDER_PDF_LINES = [
    "TESTFIRMA Muster GmbH - TESTDOKUMENT",
    "",
    "MAHNUNG",
    "",
    "Zahlungserinnerung zu unserer Rechnung",
    "Rechnungsnummer: RE-2026-0042",
    "Rechnungsdatum: 14.03.2026",
    "Gesamtbetrag: 1.200,00 EUR",
    "Mahngebuehr: 10,00 EUR",
]

#: A quotation. Same vocabulary density, different document.
QUOTE_PDF_LINES = [
    "TESTFIRMA Muster GmbH - TESTDOKUMENT",
    "",
    "ANGEBOT",
    "",
    "Angebotsnummer: AN-2026-0007",
    "Datum: 14.03.2026",
    "Gesamtbetrag: 4.500,00 EUR",
    "Dieses Angebot ist 30 Tage gueltig.",
]

#: Net + tax does not equal gross. The pipeline must say so, not fix it.
INCONSISTENT_PDF_LINES = [
    "TESTFIRMA - TESTDOKUMENT",
    "RECHNUNG",
    "Rechnungsnummer: RE-2026-0099",
    "Rechnungsdatum: 01.04.2026",
    "Nettobetrag: 1.000,00 EUR",
    "Umsatzsteuer: 200,00 EUR",
    "Gesamtbetrag: 1.500,00 EUR",
]

#: A letter with no invoice vocabulary at all.
LETTER_PDF_LINES = [
    "TESTDOKUMENT",
    "Sehr geehrte Damen und Herren,",
    "der Termin am Dienstag ist bestaetigt. Wir freuen uns auf das Gespraech.",
    "Mit freundlichen Gruessen",
]


def invoice_pdf() -> bytes:
    return build_pdf(INVOICE_PDF_LINES)


def reminder_pdf() -> bytes:
    return build_pdf(REMINDER_PDF_LINES)


def quote_pdf() -> bytes:
    return build_pdf(QUOTE_PDF_LINES)


def inconsistent_pdf() -> bytes:
    return build_pdf(INCONSISTENT_PDF_LINES)


def letter_pdf() -> bytes:
    return build_pdf(LETTER_PDF_LINES)


def scanned_pdf() -> bytes:
    """A structurally valid PDF with no meaningful text layer - i.e. a scan."""
    return build_pdf([" "])


def encrypted_pdf() -> bytes:
    """Carries an /Encrypt reference, so it must be refused, not "repaired"."""
    return build_pdf(["egal"], encrypt_marker=True)


def corrupt_pdf() -> bytes:
    return b"%PDF-1.4\nthis is not a pdf body at all\n"


#: UN/CEFACT CII, the ZUGFeRD/Factur-X syntax.
CII_INVOICE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice
    xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
    xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
    xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
  <rsm:ExchangedDocument>
    <ram:ID>RE-2026-0815</ram:ID>
    <ram:TypeCode>380</ram:TypeCode>
    <ram:IssueDateTime>
      <udt:DateTimeString format="102">20260314</udt:DateTimeString>
    </ram:IssueDateTime>
    <ram:IncludedNote>
      <ram:Content>TESTDOKUMENT - synthetische Rechnung</ram:Content>
    </ram:IncludedNote>
  </rsm:ExchangedDocument>
  <rsm:SupplyChainTradeTransaction>
    <ram:ApplicableHeaderTradeAgreement>
      <ram:SellerTradeParty>
        <ram:Name>Testlieferant Muster GmbH</ram:Name>
        <ram:SpecifiedTaxRegistration>
          <ram:ID schemeID="VA">{TEST_VAT_DE}</ram:ID>
        </ram:SpecifiedTaxRegistration>
      </ram:SellerTradeParty>
      <ram:BuyerTradeParty>
        <ram:ID>C-001</ram:ID>
        <ram:Name>Alpha GmbH Customer 1</ram:Name>
        <ram:SpecifiedTaxRegistration>
          <ram:ID schemeID="VA">{TEST_VAT_AT}</ram:ID>
        </ram:SpecifiedTaxRegistration>
      </ram:BuyerTradeParty>
      <ram:BuyerOrderReferencedDocument>
        <ram:IssuerAssignedID>BST-9911</ram:IssuerAssignedID>
      </ram:BuyerOrderReferencedDocument>
      <ram:SpecifiedProcuringProject>
        <ram:ID>P-001</ram:ID>
        <ram:Name>Alpha GmbH Project 1</ram:Name>
      </ram:SpecifiedProcuringProject>
    </ram:ApplicableHeaderTradeAgreement>
    <ram:ApplicableHeaderTradeDelivery>
      <ram:ActualDeliverySupplyChainEvent>
        <ram:OccurrenceDateTime>
          <udt:DateTimeString format="102">20260228</udt:DateTimeString>
        </ram:OccurrenceDateTime>
      </ram:ActualDeliverySupplyChainEvent>
    </ram:ApplicableHeaderTradeDelivery>
    <ram:ApplicableHeaderTradeSettlement>
      <ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
      <ram:PaymentReference>RE-2026-0815</ram:PaymentReference>
      <ram:SpecifiedTradeSettlementPaymentMeans>
        <ram:PayeePartyCreditorFinancialAccount>
          <ram:IBANID>{TEST_IBAN}</ram:IBANID>
        </ram:PayeePartyCreditorFinancialAccount>
      </ram:SpecifiedTradeSettlementPaymentMeans>
      <ram:SpecifiedTradePaymentTerms>
        <ram:DueDateDateTime>
          <udt:DateTimeString format="102">20260328</udt:DateTimeString>
        </ram:DueDateDateTime>
      </ram:SpecifiedTradePaymentTerms>
      <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
        <ram:TaxBasisTotalAmount>1000.00</ram:TaxBasisTotalAmount>
        <ram:TaxTotalAmount>200.00</ram:TaxTotalAmount>
        <ram:GrandTotalAmount>1200.00</ram:GrandTotalAmount>
      </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    </ram:ApplicableHeaderTradeSettlement>
  </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>
""".encode()

#: OASIS UBL credit note. Must not be classified as an ordinary invoice.
UBL_CREDIT_NOTE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"
            xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
            xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>GS-2026-0001</cbc:ID>
  <cbc:IssueDate>2026-04-02</cbc:IssueDate>
  <cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>
  <cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
  <cbc:Note>TESTDOKUMENT - synthetische Gutschrift</cbc:Note>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>Testlieferant Muster GmbH</cbc:RegistrationName>
      </cac:PartyLegalEntity>
      <cac:PartyTaxScheme><cbc:CompanyID>{TEST_VAT_DE}</cbc:CompanyID></cac:PartyTaxScheme>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty>
    <cac:Party>
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>Alpha GmbH Customer 2</cbc:RegistrationName>
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingCustomerParty>
  <cac:TaxTotal><cbc:TaxAmount currencyID="EUR">20.00</cbc:TaxAmount></cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:TaxExclusiveAmount currencyID="EUR">100.00</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="EUR">120.00</cbc:TaxInclusiveAmount>
  </cac:LegalMonetaryTotal>
</CreditNote>
""".encode()

#: An entity-expansion attempt. Must be refused before parsing.
XXE_XML = b"""<?xml version="1.0"?>
<!DOCTYPE root [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:x">&xxe;</rsm:CrossIndustryInvoice>
"""

#: Valid XML, but not an invoice syntax this phase understands.
UNKNOWN_XML = b"<?xml version='1.0'?><catalog><item>Kein Rechnungsdokument</item></catalog>"
