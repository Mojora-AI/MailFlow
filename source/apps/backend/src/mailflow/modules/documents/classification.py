"""Document classification.

The design goal is not maximum accuracy. It is **calibration**: a confidence of
0.9 must mean something a reviewer can rely on, and a single keyword must never
produce one. Concretely:

* A machine-readable invoice states its own type. That is the only path to a
  near-certain verdict, and it short-circuits everything else.
* Otherwise the verdict comes from *combined* evidence. A ``Rechnung`` heading on
  its own reaches the "manual review" band; a heading plus an invoice number plus
  a total plus a tax line reaches the "clear proposal" band.
* Types that are routinely confused with an invoice - reminders, quotations,
  orders, delivery notes and credit notes - have their own markers, and those
  markers *outrank* generic invoice vocabulary. A reminder says "Rechnung" too.

Nothing here is a model, nothing here learns, and every score comes with the
signals that produced it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from mailflow.modules.documents.models import ClassificationMethod, DocumentType


@dataclass(slots=True)
class Signal:
    name: str
    weight: float
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {"signal": self.name, "weight": round(self.weight, 3), "detail": self.detail}


@dataclass(slots=True)
class Classification:
    document_type: DocumentType
    confidence: float
    method: ClassificationMethod
    signals: list[Signal] = field(default_factory=list)

    @property
    def signal_dicts(self) -> list[dict[str, object]]:
        return [signal.as_dict() for signal in self.signals]


#: Markers that identify a *specific* document kind.
#:
#: These are document *titles*, never field labels. That distinction is load
#: bearing: an ordinary invoice routinely carries a line "Bestellnummer: 9911",
#: and treating that label as evidence that the document *is* an order would
#: misfile a large share of real invoices. Only words that name the document
#: itself belong here.
_TYPE_MARKERS: dict[DocumentType, tuple[str, ...]] = {
    DocumentType.reminder: (
        r"\bmahnung\b", r"\bzahlungserinnerung\b", r"\bmahngeb(ü|ue)hr", r"\b\d\.\s*mahnung\b",
        r"\bletzte\s+mahnung\b", r"\bpayment\s+reminder\b", r"\bdunning\b", r"\bverzugszinsen\b",
    ),
    DocumentType.credit_note: (
        r"\bgutschrift\b", r"\bcredit\s+note\b", r"\bstornorechnung\b", r"\bcorrective\s+invoice\b",
        r"\brechnungskorrektur\b",
    ),
    DocumentType.quote: (
        r"\bangebot\b", r"\bkostenvoranschlag\b", r"\bquotation\b", r"\bproforma\b",
    ),
    DocumentType.order: (
        r"\bbestellung\b", r"\bauftragsbest(ä|ae)tigung\b", r"\border\s+confirmation\b",
    ),
    DocumentType.delivery_note: (
        r"\blieferschein\b", r"\bdelivery\s+note\b", r"\bpacking\s+list\b",
        r"\bwarenbegleitschein\b",
    ),
}

#: How much of the text counts as the heading region. A document title stands at
#: the top; the same word further down is a cross-reference to another document
#: ("zu unserer Rechnung vom ...") and must not decide the type.
HEADING_REGION_CHARS = 600

#: Generic invoice vocabulary. Necessary but never sufficient.
_INVOICE_MARKERS = (
    r"\brechnung\b", r"\binvoice\b", r"\bfaktura\b", r"\brechnungsnummer\b",
    r"\binvoice\s+number\b", r"\bhonorarnote\b",
)

#: Structural evidence that a document really is a settlement document. These are
#: what lift a verdict out of the "keyword spotted" band.
_STRUCTURE_MARKERS = (
    (r"\b(rechnungs\s?-?\s?n(?:r|ummer)|invoice\s+(?:no|number))\b", 0.18, "Rechnungsnummer"),
    (r"\b(umsatzsteuer|mehrwertsteuer|mwst|ust|vat|tax)\b", 0.14, "Steuerangabe"),
    (r"\b(gesamt\s?-?betrag|rechnungsbetrag|zahlbetrag|total\s+amount|grand\s+total|"
     r"gesamtsumme|endbetrag)\b", 0.16, "Gesamtbetrag"),
    (r"\b(netto|net\s+amount|zwischensumme|subtotal)\b", 0.10, "Nettobetrag"),
    (r"\b[A-Z]{2}\d{2}[ ]?[A-Z0-9]{4}", 0.10, "IBAN"),
    (r"\b(ust\.?\s?-?\s?id|uid\s?-?\s?nr|vat\s?(?:reg)?\.?\s?(?:no|id))\b", 0.12, "UID-Nummer"),
    (r"\b(zahlbar|zahlungsziel|fällig|due\s+date|payment\s+terms|zahlungsbedingungen)\b",
     0.08, "Zahlungsbedingungen"),
    (r"\b(leistungszeitraum|leistungsdatum|lieferdatum|delivery\s+date)\b", 0.06, "Leistungsdatum"),
)

#: Confidence a structured invoice earns. Not 1.0: the parse can be right about
#: the syntax and still meet a document that is mislabelled at the source.
STRUCTURED_CONFIDENCE = 0.97
#: A classification below this is never preselected anywhere in the UI.
MANUAL_REVIEW_BELOW = 0.55


def _matches(patterns: tuple[str, ...], text: str) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            found.append(match.group(0).strip())
    return found


def classify_structured(document_type_name: str, syntax: str) -> Classification:
    """Verdict from a machine-readable invoice."""
    try:
        document_type = DocumentType(document_type_name)
    except ValueError:  # pragma: no cover - the parser only emits known values
        document_type = DocumentType.invoice
    return Classification(
        document_type=document_type,
        confidence=STRUCTURED_CONFIDENCE,
        method=ClassificationMethod.structured_xml,
        signals=[
            Signal(
                name="structured_invoice",
                weight=STRUCTURED_CONFIDENCE,
                detail=f"Maschinenlesbare E-Rechnung im Format {syntax.upper()}",
            )
        ],
    )


def classify_text(
    text: str,
    *,
    filename: str | None = None,
    mail_subject: str | None = None,
    has_recognised_amount: bool = False,
    has_recognised_number: bool = False,
) -> Classification:
    """Verdict from document text plus its envelope.

    ``has_recognised_*`` come from the field recognition step: an actually parsed
    number or amount is much stronger evidence than the word that labels it.
    """
    haystack = "\n".join(part for part in (text, filename or "", mail_subject or "") if part)
    if not haystack.strip():
        return Classification(
            document_type=DocumentType.unknown,
            confidence=0.0,
            method=ClassificationMethod.format_only,
            signals=[Signal("no_text", 0.0, "Es konnte kein Text ausgewertet werden")],
        )

    signals: list[Signal] = []

    # 1. Specific document kinds first. A reminder says "Rechnung" too, so
    #    generic invoice vocabulary must not be allowed to win over a title.
    #
    #    The marker only decides when it stands where a title stands - in the
    #    heading region, the filename or the subject. A mention buried in the
    #    body is a cross-reference to a different document and stays a weak
    #    signal, which is what keeps "zu unserer Rechnung" from turning every
    #    reminder-shaped sentence into a verdict.
    heading = text[:HEADING_REGION_CHARS] if text else ""
    for document_type, patterns in _TYPE_MARKERS.items():
        hits = _matches(patterns, haystack)
        if not hits:
            continue
        in_heading = bool(_matches(patterns, heading))
        prominent = bool(filename and _matches(patterns, filename)) or bool(
            mail_subject and _matches(patterns, mail_subject)
        )
        if not (in_heading or prominent):
            signals.append(
                Signal(
                    name=f"mention_{document_type.value}",
                    weight=0.0,
                    detail=(
                        f"„{', '.join(sorted(set(hits))[:2])}“ kommt vor, steht aber nicht "
                        "in der Überschrift - als Querverweis gewertet"
                    ),
                )
            )
            continue

        confidence = 0.86 if (len(hits) > 1 or prominent) else 0.66
        signals.append(
            Signal(
                name=f"marker_{document_type.value}",
                weight=confidence,
                detail=f"Kennzeichen gefunden: {', '.join(sorted(set(hits))[:3])}",
            )
        )
        if prominent:
            signals.append(
                Signal(f"prominent_{document_type.value}", 0.1,
                       "Kennzeichen steht im Dateinamen oder Betreff")
            )
        return Classification(
            document_type=document_type,
            confidence=min(confidence, 0.9),
            method=ClassificationMethod.text_heuristics,
            signals=signals,
        )

    # 2. Generic invoice vocabulary. On its own this is a weak base score.
    invoice_hits = _matches(_INVOICE_MARKERS, haystack)
    if not invoice_hits:
        signals.append(
            Signal("no_invoice_vocabulary", 0.0, "Keine rechnungstypischen Begriffe gefunden")
        )
        return Classification(
            document_type=DocumentType.other,
            confidence=0.30,
            method=ClassificationMethod.text_heuristics,
            signals=signals,
        )

    score = 0.30
    signals.append(
        Signal("invoice_vocabulary", 0.30,
               f"Rechnungsbegriffe gefunden: {', '.join(sorted(set(invoice_hits))[:3])}")
    )

    # 3. Structure is what turns vocabulary into a verdict.
    for pattern, weight, label in _STRUCTURE_MARKERS:
        if re.search(pattern, haystack, re.IGNORECASE):
            score += weight
            signals.append(Signal(f"structure_{label}", weight, f"{label} erkannt"))

    if has_recognised_number:
        score += 0.10
        signals.append(Signal("parsed_invoice_number", 0.10,
                              "Eine Rechnungsnummer wurde tatsächlich ausgelesen"))
    if has_recognised_amount:
        score += 0.10
        signals.append(Signal("parsed_amount", 0.10,
                              "Ein Betrag wurde tatsächlich ausgelesen"))

    # A text-only verdict never claims more than 0.9: the document could still be
    # something this phase does not know about.
    confidence = min(round(score, 3), 0.90)
    document_type = (
        DocumentType.invoice if confidence >= MANUAL_REVIEW_BELOW else DocumentType.unknown
    )
    if document_type is DocumentType.unknown:
        signals.append(
            Signal("insufficient_evidence", 0.0,
                   "Zu wenige übereinstimmende Merkmale für eine sichere Einstufung")
        )
    return Classification(
        document_type=document_type,
        confidence=confidence,
        method=ClassificationMethod.text_heuristics,
        signals=signals,
    )


def classify_format_only(kind: str, *, reason: str) -> Classification:
    """Verdict when the content could not be read at all."""
    return Classification(
        document_type=DocumentType.unknown,
        confidence=0.0,
        method=ClassificationMethod.format_only,
        signals=[Signal(f"format_{kind}", 0.0, reason)],
    )


def requires_manual_review(classification: Classification, *, has_issues: bool) -> bool:
    """Whether a person must look before anything else happens.

    Anything below the calibrated band, anything unknown, and anything with a
    validation contradiction. Note what is *not* here: a high confidence does not
    exempt a document from review - it only makes the review quick.
    """
    if has_issues:
        return True
    if classification.document_type is DocumentType.unknown:
        return True
    return classification.confidence < MANUAL_REVIEW_BELOW
