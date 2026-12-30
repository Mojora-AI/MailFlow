"""Text extraction from stored attachment bytes.

The order is deliberate and matches how certain each source is:

1. **Structured XML** - the document states its own facts. Handled in
   :mod:`.xml_invoice`; this module only routes to it.
2. **Embedded PDF text** - deterministic, no interpretation, no model.
3. **Plain text** - decoded with a bounded set of encodings.
4. **Images and scanned PDFs** - require OCR. MailFlow ships none, so the honest
   result is :data:`ExtractionStatus.ocr_unavailable` and a manual review, not a
   guess.

The OCR seam is a protocol rather than a call, so a later Local AI Core adapter
plugs in without touching the pipeline. It is intentionally not implemented here.

An extraction failure never propagates: every path returns a status. One
unreadable attachment must not be able to stop the rest of a mailbox.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from mailflow.core.logging import get_logger
from mailflow.modules.documents.models import ExtractionStatus
from mailflow.modules.documents.xml_invoice import (
    StructuredInvoice,
    XmlInvoiceError,
)
from mailflow.modules.documents.xml_invoice import parse as parse_xml_invoice

logger = get_logger(__name__)

#: Below this, a PDF's "text layer" is page furniture rather than content.
MIN_MEANINGFUL_CHARS = 40
#: Reading every page of a 900-page document costs time and buys nothing for
#: invoice recognition, which lives on the first pages.
MAX_PDF_PAGES = 40


@dataclass(slots=True)
class ExtractionResult:
    status: ExtractionStatus
    text: str = ""
    #: ``pdf_text``, ``xml_cii``, ``xml_ubl``, ``plain_text`` or ``none``.
    method: str = "none"
    structured: StructuredInvoice | None = None
    error_code: str | None = None
    error_message: str | None = None
    #: True when the format could carry text but none was found - the signature
    #: of a scan. Drives the "OCR required" message.
    needs_ocr: bool = False


@runtime_checkable
class OcrProvider(Protocol):
    """Seam for a future optical character recognition adapter.

    No implementation ships with MailFlow. When one is added (Local AI Core is
    the intended host), it plugs in here and the pipeline does not change.
    """

    async def recognise(self, payload: bytes, *, media_type: str) -> str: ...


def sanitise_text(text: str) -> str:
    """Make extracted text storable and readable.

    Real PDFs produce ``\\x00`` from certain font encodings, and PostgreSQL
    rejects a NUL byte in a ``text`` column outright - so an ordinary invoice
    would otherwise take the whole analysis down.

    Control characters are replaced by a **space**, not deleted. In the invoice
    that first hit this, the number stood in the text layer as
    ``AB7XK2Q9\\x000001``; deleting the byte produced ``AB7XK2Q90001``, a string
    that appears nowhere in the document and reads like a real invoice number.
    A space keeps the tokens apart, so the recogniser reports what it can
    actually see rather than a plausible invention.

    Tab, newline and carriage return are kept - they are the layout.
    """
    if not text:
        return text
    return "".join(
        ch if ch in "\t\n\r" or (ch >= " " and ch != "\x7f") else " " for ch in text
    )


def _decode_text(payload: bytes, limit: int) -> str:
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return payload.decode(encoding)[:limit]
        except UnicodeDecodeError:
            continue
    # `latin-1` above cannot fail, so this is unreachable in practice; keeping
    # the fallback explicit is cheaper than reasoning about it later.
    return payload.decode("utf-8", errors="replace")[:limit]


def _extract_pdf(payload: bytes, limit: int) -> ExtractionResult:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - dependency is declared
        return ExtractionResult(
            status=ExtractionStatus.unsupported,
            error_code="pdf_reader_unavailable",
            error_message="Die PDF-Verarbeitung ist auf dieser Installation nicht verfügbar.",
        )

    try:
        reader = PdfReader(io.BytesIO(payload))
    except Exception as error:  # a malformed PDF raises a wide range of types
        # A file that fails to open *and* carries an /Encrypt dictionary is
        # password protected, not damaged - and the two need different advice.
        if _looks_encrypted(payload):
            return _encrypted_result(error)
        logger.info("pdf could not be opened", extra={"error_code": "pdf_unreadable"})
        return ExtractionResult(
            status=ExtractionStatus.failed,
            error_code="pdf_unreadable",
            error_message="Die PDF-Datei ist beschädigt oder nicht lesbar.",
        )

    try:
        encrypted = bool(reader.is_encrypted)
    except Exception as error:  # a broken /Encrypt reference lands here
        return _encrypted_result(error)

    if encrypted:
        # An empty user password is the common "protected against editing" case
        # and may legitimately be opened; a real password is not circumvented.
        try:
            opened = int(reader.decrypt(""))
        except Exception:  # pypdf raises several unrelated types here
            opened = 0
        if not opened:
            return ExtractionResult(
                status=ExtractionStatus.unsupported,
                error_code="pdf_encrypted",
                error_message=(
                    "Die PDF-Datei ist passwortgeschützt und wird nicht geöffnet. "
                    "Bitte manuell prüfen."
                ),
            )

    pieces: list[str] = []
    total = 0
    try:
        pages = reader.pages[:MAX_PDF_PAGES]
    except Exception as error:  # the page tree itself can be broken
        if _looks_encrypted(payload):
            return _encrypted_result(error)
        return ExtractionResult(
            status=ExtractionStatus.failed,
            error_code="pdf_unreadable",
            error_message="Die PDF-Datei ist beschädigt oder nicht lesbar.",
        )

    try:
        for page in pages:
            text = page.extract_text() or ""
            if text:
                pieces.append(text)
                total += len(text)
            if total >= limit:
                break
    except Exception as error:  # a damaged page must not abort the run
        logger.info("pdf page extraction failed", extra={"error_code": "pdf_page_failed"})
        if not pieces:
            return ExtractionResult(
                status=ExtractionStatus.failed,
                error_code="pdf_unreadable",
                error_message="Die PDF-Datei ist beschädigt oder nicht lesbar.",
            )
        logger.debug("continuing with partial pdf text", exc_info=error)

    text = "\n".join(pieces)[:limit]
    if len(text.strip()) < MIN_MEANINGFUL_CHARS:
        return ExtractionResult(
            status=ExtractionStatus.ocr_unavailable,
            text=text,
            method="pdf_text",
            needs_ocr=True,
            error_code="ocr_unavailable",
            error_message=(
                "Die PDF-Datei enthält keinen auslesbaren Text (vermutlich ein Scan). "
                "Es ist keine Texterkennung eingerichtet - bitte manuell prüfen."
            ),
        )

    partial = len(reader.pages) > MAX_PDF_PAGES
    return ExtractionResult(
        status=ExtractionStatus.partial if partial else ExtractionStatus.succeeded,
        text=text,
        method="pdf_text",
    )


def _looks_encrypted(payload: bytes) -> bool:
    return b"/Encrypt" in payload[:8192] or b"/Encrypt" in payload[-8192:]


def _encrypted_result(error: Exception) -> ExtractionResult:
    logger.debug("encrypted pdf refused", exc_info=error)
    return ExtractionResult(
        status=ExtractionStatus.unsupported,
        error_code="pdf_encrypted",
        error_message=(
            "Die PDF-Datei ist passwortgeschützt und wird nicht geöffnet. Bitte manuell prüfen."
        ),
    )


def _extract_xml(payload: bytes, limit: int) -> ExtractionResult:
    try:
        invoice = parse_xml_invoice(payload)
    except XmlInvoiceError as error:
        if error.code == "xml_not_an_invoice":
            # Still useful as text: an unknown XML may well be readable and the
            # heuristics can look at it. It just is not authoritative.
            return ExtractionResult(
                status=ExtractionStatus.partial,
                text=_decode_text(payload, limit),
                method="plain_text",
                error_code=error.code,
                error_message=error.message,
            )
        return ExtractionResult(
            status=ExtractionStatus.unsupported,
            error_code=error.code,
            error_message=error.message,
        )

    return ExtractionResult(
        status=ExtractionStatus.succeeded,
        text=invoice.text_content[:limit],
        method=f"xml_{invoice.syntax}",
        structured=invoice,
    )


def extract(payload: bytes, *, kind: str, limit: int) -> ExtractionResult:
    """Extract text from ``payload``, never raising.

    Every path returns through :func:`sanitise_text`, so no caller has to
    remember that a document can contain bytes the database will not take.
    """
    result = _extract(payload, kind=kind, limit=limit)
    result.text = sanitise_text(result.text)
    if result.structured is not None:
        result.structured.text_content = sanitise_text(result.structured.text_content)
    return result


def _extract(payload: bytes, *, kind: str, limit: int) -> ExtractionResult:
    try:
        if kind == "xml":
            return _extract_xml(payload, limit)
        if kind == "pdf":
            return _extract_pdf(payload, limit)
        if kind == "text":
            text = _decode_text(payload, limit)
            if not text.strip():
                return ExtractionResult(
                    status=ExtractionStatus.partial,
                    method="plain_text",
                    error_code="empty_file",
                    error_message="Die Datei enthält keinen Text.",
                )
            return ExtractionResult(
                status=ExtractionStatus.succeeded, text=text, method="plain_text"
            )
        if kind in {"png", "jpeg"}:
            return ExtractionResult(
                status=ExtractionStatus.ocr_unavailable,
                needs_ocr=True,
                error_code="ocr_unavailable",
                error_message=(
                    "Bilddateien benötigen eine Texterkennung. Es ist keine eingerichtet - "
                    "bitte manuell prüfen."
                ),
            )
        return ExtractionResult(
            status=ExtractionStatus.unsupported,
            error_code="unsupported_format",
            error_message="Dieses Dateiformat wird in dieser Phase nicht ausgewertet.",
        )
    except Exception as error:  # the pipeline must survive any file
        logger.error("extraction failed", extra={"error_code": "extraction_failed"}, exc_info=error)
        return ExtractionResult(
            status=ExtractionStatus.failed,
            error_code="extraction_failed",
            error_message="Die Datei konnte nicht ausgewertet werden.",
        )
