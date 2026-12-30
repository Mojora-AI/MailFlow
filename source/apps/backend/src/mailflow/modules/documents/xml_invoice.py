"""Structured electronic invoice parsing (CII and UBL).

A machine-readable invoice is the one case where MailFlow can be *certain* about
what a document is and what it says. That is why structured XML is tried first
and outranks every textual heuristic.

Two European syntaxes cover practically everything in circulation here:

* **CII** - UN/CEFACT Cross Industry Invoice, the syntax inside ZUGFeRD and
  Factur-X, and one of the two XRechnung syntaxes.
* **UBL** - OASIS Universal Business Language, the other XRechnung syntax.

Security notes, because XML parsing is where documents attack parsers:

* ``DOCTYPE`` is rejected outright before parsing. That removes external entity
  expansion and the billion-laughs family in one step rather than relying on
  parser defaults staying safe across versions.
* The input is size bounded by the caller.
* Only element text is read. No schema is fetched, no network access happens,
  and nothing in the document can cause a file to be opened.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

MAX_XML_BYTES = 12 * 1024 * 1024

#: ``BT-3`` type codes from UNTDID 1001 that this phase distinguishes.
_TYPE_CODES = {
    "380": "invoice",
    "381": "credit_note",
    "384": "invoice",       # corrected invoice
    "389": "invoice",       # self-billed
    "875": "invoice",
    "876": "invoice",
    "877": "invoice",
    "220": "order",
    "230": "order",
    "270": "delivery_note",
    "325": "quote",         # proforma, treated as a quotation for review
}


class XmlInvoiceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(slots=True)
class StructuredInvoice:
    """Fields read from a machine-readable invoice.

    Every value is either genuinely present in the document or ``None``. There is
    no defaulting here on purpose - "not stated" and "zero" are different facts.
    """

    syntax: str  # "cii" or "ubl"
    document_type: str = "invoice"
    type_code: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    service_date: date | None = None
    due_date: date | None = None
    issuer_name: str | None = None
    issuer_vat_id: str | None = None
    recipient_name: str | None = None
    recipient_vat_id: str | None = None
    iban: str | None = None
    currency: str | None = None
    net_amount: Decimal | None = None
    tax_amount: Decimal | None = None
    gross_amount: Decimal | None = None
    order_number: str | None = None
    project_reference: str | None = None
    customer_number: str | None = None
    payment_reference: str | None = None
    text_content: str = ""
    notes: list[str] = field(default_factory=list)


def _reject_doctype(payload: bytes) -> None:
    head = payload[:4096].lstrip()
    if b"<!DOCTYPE" in head.upper() or b"<!ENTITY" in payload[:65536].upper():
        raise XmlInvoiceError(
            "xml_doctype_rejected",
            "Die XML-Datei enthält eine Dokumenttyp-Deklaration und wird nicht verarbeitet.",
        )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(element: ElementTree.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


def _find(root: ElementTree.Element, *local_path: str) -> ElementTree.Element | None:
    """Namespace-agnostic descendant search by local names.

    Matching on local names avoids maintaining a namespace map per profile
    (ZUGFeRD, Factur-X and XRechnung all differ in their URIs while agreeing on
    the element names).
    """
    current: list[ElementTree.Element] = [root]
    for name in local_path:
        following: list[ElementTree.Element] = []
        for node in current:
            following.extend(child for child in node if _local(child.tag) == name)
        if not following:
            return None
        current = following
    return current[0]


def _find_all_local(root: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [node for node in root.iter() if _local(node.tag) == name]


def _first_text(root: ElementTree.Element, name: str) -> str | None:
    for node in root.iter():
        if _local(node.tag) == name:
            value = _text(node)
            if value:
                return value
    return None


def parse_date(raw: str | None, *, fmt: str | None = None) -> date | None:
    """Parse the date formats these syntaxes actually use.

    ``fmt`` is CII's ``format`` attribute: ``102`` means ``YYYYMMDD``.
    """
    if not raw:
        return None
    value = raw.strip()
    if fmt == "102" or (len(value) == 8 and value.isdigit()):
        try:
            return datetime.strptime(value, "%Y%m%d").date()
        except ValueError:
            return None
    for pattern in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%d.%m.%Y"):
        try:
            return datetime.strptime(value[: len(pattern) + 6], pattern).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    value = raw.strip().replace(" ", "")
    if not value:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _clean_vat_id(raw: str | None) -> str | None:
    if not raw:
        return None
    value = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    return value or None


def _clean_iban(raw: str | None) -> str | None:
    if not raw:
        return None
    value = re.sub(r"\s", "", raw).upper()
    return value or None


def detect_syntax(root: ElementTree.Element) -> str | None:
    name = _local(root.tag)
    if name == "CrossIndustryInvoice":
        return "cii"
    if name in {"Invoice", "CreditNote"}:
        return "ubl"
    return None


def parse(payload: bytes) -> StructuredInvoice:
    """Parse an electronic invoice, or raise :class:`XmlInvoiceError`."""
    if len(payload) > MAX_XML_BYTES:
        raise XmlInvoiceError("xml_too_large", "Die XML-Datei ist zu groß.")
    _reject_doctype(payload)

    try:
        root = ElementTree.fromstring(payload)  # noqa: S314 - DOCTYPE refused above
    except ElementTree.ParseError as error:
        raise XmlInvoiceError("xml_malformed", "Die XML-Datei ist nicht lesbar.") from error

    syntax = detect_syntax(root)
    if syntax is None:
        raise XmlInvoiceError(
            "xml_not_an_invoice", "Die XML-Datei ist keine bekannte E-Rechnung."
        )

    invoice = _parse_cii(root) if syntax == "cii" else _parse_ubl(root)
    invoice.text_content = collect_text(root)
    return invoice


def collect_text(root: ElementTree.Element) -> str:
    """A flat text projection, used by classification and by the reviewer view."""
    pieces: list[str] = []
    for node in root.iter():
        value = _text(node)
        if value:
            pieces.append(f"{_local(node.tag)}: {value}")
    return "\n".join(pieces)


def _parse_cii(root: ElementTree.Element) -> StructuredInvoice:
    invoice = StructuredInvoice(syntax="cii")

    document = _find(root, "ExchangedDocument")
    if document is not None:
        invoice.invoice_number = _first_text(document, "ID")
        type_code = _first_text(document, "TypeCode")
        invoice.type_code = type_code
        invoice.document_type = _TYPE_CODES.get(type_code or "", "invoice")
        issue = _find(document, "IssueDateTime", "DateTimeString")
        if issue is not None:
            invoice.invoice_date = parse_date(_text(issue), fmt=issue.get("format"))
        invoice.notes = [
            value for node in _find_all_local(document, "Content") if (value := _text(node))
        ][:10]

    trade = _find(root, "SupplyChainTradeTransaction")
    if trade is None:
        return invoice

    agreement = _find(trade, "ApplicableHeaderTradeAgreement")
    if agreement is not None:
        seller = _find(agreement, "SellerTradeParty")
        if seller is not None:
            invoice.issuer_name = _first_text(seller, "Name")
            invoice.issuer_vat_id = _clean_vat_id(_first_text(seller, "ID"))
            for registration in _find_all_local(seller, "SpecifiedTaxRegistration"):
                identifier = _find(registration, "ID")
                if identifier is not None and identifier.get("schemeID") == "VA":
                    invoice.issuer_vat_id = _clean_vat_id(_text(identifier))
        buyer = _find(agreement, "BuyerTradeParty")
        if buyer is not None:
            invoice.recipient_name = _first_text(buyer, "Name")
            for registration in _find_all_local(buyer, "SpecifiedTaxRegistration"):
                identifier = _find(registration, "ID")
                if identifier is not None and identifier.get("schemeID") == "VA":
                    invoice.recipient_vat_id = _clean_vat_id(_text(identifier))
            invoice.customer_number = _first_text(buyer, "ID")
        order = _find(agreement, "BuyerOrderReferencedDocument")
        if order is not None:
            invoice.order_number = _first_text(order, "IssuerAssignedID")
        project = _find(agreement, "SpecifiedProcuringProject")
        if project is not None:
            invoice.project_reference = _first_text(project, "ID") or _first_text(project, "Name")

    delivery = _find(trade, "ApplicableHeaderTradeDelivery")
    if delivery is not None:
        actual = _find(delivery, "ActualDeliverySupplyChainEvent", "OccurrenceDateTime",
                       "DateTimeString")
        if actual is not None:
            invoice.service_date = parse_date(_text(actual), fmt=actual.get("format"))

    settlement = _find(trade, "ApplicableHeaderTradeSettlement")
    if settlement is not None:
        invoice.currency = _first_text(settlement, "InvoiceCurrencyCode")
        invoice.payment_reference = _first_text(settlement, "PaymentReference")
        account = _find(settlement, "SpecifiedTradeSettlementPaymentMeans",
                        "PayeePartyCreditorFinancialAccount")
        if account is not None:
            invoice.iban = _clean_iban(_first_text(account, "IBANID"))
        terms = _find(settlement, "SpecifiedTradePaymentTerms")
        if terms is not None:
            due = _find(terms, "DueDateDateTime", "DateTimeString")
            if due is not None:
                invoice.due_date = parse_date(_text(due), fmt=due.get("format"))
        totals = _find(settlement, "SpecifiedTradeSettlementHeaderMonetarySummation")
        if totals is not None:
            invoice.net_amount = parse_decimal(_first_text(totals, "TaxBasisTotalAmount"))
            invoice.tax_amount = parse_decimal(_first_text(totals, "TaxTotalAmount"))
            invoice.gross_amount = parse_decimal(_first_text(totals, "GrandTotalAmount"))
        if invoice.project_reference is None:
            project = _find(settlement, "SpecifiedProcuringProject")
            if project is not None:
                invoice.project_reference = _first_text(project, "ID")

    return invoice


def _parse_ubl(root: ElementTree.Element) -> StructuredInvoice:
    invoice = StructuredInvoice(syntax="ubl")
    is_credit_note = _local(root.tag) == "CreditNote"

    for child in root:
        name = _local(child.tag)
        if name == "ID" and invoice.invoice_number is None:
            invoice.invoice_number = _text(child)
        elif name == "IssueDate":
            invoice.invoice_date = parse_date(_text(child))
        elif name == "DueDate":
            invoice.due_date = parse_date(_text(child))
        elif name in {"InvoiceTypeCode", "CreditNoteTypeCode"}:
            invoice.type_code = _text(child)
        elif name == "DocumentCurrencyCode":
            invoice.currency = _text(child)
        elif name == "BuyerReference" and invoice.customer_number is None:
            invoice.customer_number = _text(child)
        elif name == "Note":
            value = _text(child)
            if value:
                invoice.notes.append(value)

    invoice.document_type = _TYPE_CODES.get(
        invoice.type_code or "", "credit_note" if is_credit_note else "invoice"
    )
    if is_credit_note:
        # The root element is the stronger statement: a credit note that carries
        # a generic type code is still a credit note.
        invoice.document_type = "credit_note"

    period = _find(root, "InvoicePeriod", "EndDate")
    if period is not None:
        invoice.service_date = parse_date(_text(period))

    order = _find(root, "OrderReference", "ID")
    if order is not None:
        invoice.order_number = _text(order)

    project = _find(root, "ProjectReference", "ID")
    if project is not None:
        invoice.project_reference = _text(project)

    supplier = _find(root, "AccountingSupplierParty", "Party")
    if supplier is not None:
        invoice.issuer_name = (
            _first_text(supplier, "RegistrationName") or _first_text(supplier, "Name")
        )
        invoice.issuer_vat_id = _clean_vat_id(_company_vat_id(supplier))

    customer = _find(root, "AccountingCustomerParty", "Party")
    if customer is not None:
        invoice.recipient_name = (
            _first_text(customer, "RegistrationName") or _first_text(customer, "Name")
        )
        invoice.recipient_vat_id = _clean_vat_id(_company_vat_id(customer))

    payment = _find(root, "PaymentMeans")
    if payment is not None:
        invoice.payment_reference = _first_text(payment, "PaymentID")
        account = _find(payment, "PayeeFinancialAccount", "ID")
        if account is not None:
            invoice.iban = _clean_iban(_text(account))

    tax_total = _find(root, "TaxTotal", "TaxAmount")
    if tax_total is not None:
        invoice.tax_amount = parse_decimal(_text(tax_total))

    totals = _find(root, "LegalMonetaryTotal")
    if totals is not None:
        invoice.net_amount = parse_decimal(_first_text(totals, "TaxExclusiveAmount"))
        invoice.gross_amount = parse_decimal(_first_text(totals, "TaxInclusiveAmount"))
        if invoice.currency is None:
            node = _find(totals, "PayableAmount")
            if node is not None:
                invoice.currency = node.get("currencyID")

    return invoice


def _company_vat_id(party: ElementTree.Element) -> str | None:
    for scheme in _find_all_local(party, "PartyTaxScheme"):
        identifier = _find(scheme, "CompanyID")
        if identifier is not None:
            value = _text(identifier)
            if value:
                return value
    return None
