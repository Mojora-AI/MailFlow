"""Archive target computation.

The layout is business-readable on purpose - someone will eventually look at
these folders without MailFlow in front of them:

    <tenant-id>-<tenant-slug>/<kunde>/<projekt>/<jahr>/<dokumenttyp>/<datei>

Every segment goes through :func:`~.storage.normalise_segment`, so customer and
project names - which are user input and end up in a path - cannot introduce a
separator, a traversal step or a reserved device name.

The filename keeps the original extension **only after** the file type was
verified from its signature. An attachment claiming ``.pdf`` while being
something else is archived under the extension its bytes justify, so the archive
does not inherit the lie.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date

from mailflow.modules.audit import values as audit_values
from mailflow.modules.documents.models import DocumentType
from mailflow.modules.documents.storage import MAX_SEGMENT, build_key, normalise_segment

#: German folder names for the archive, so the layout reads correctly to the
#: people who will browse it.
_TYPE_FOLDERS = {
    DocumentType.invoice: "Rechnungen",
    DocumentType.credit_note: "Gutschriften",
    DocumentType.quote: "Angebote",
    DocumentType.order: "Bestellungen",
    DocumentType.delivery_note: "Lieferscheine",
    DocumentType.reminder: "Mahnungen",
    DocumentType.other: "Sonstige",
    DocumentType.unknown: "Ungeklaert",
}

_KIND_EXTENSIONS = {
    "pdf": ".pdf",
    "xml": ".xml",
    "png": ".png",
    "jpeg": ".jpg",
    "text": ".txt",
}


@dataclass(frozen=True, slots=True)
class ArchiveTarget:
    object_key: str
    #: The segments, so the UI can show the destination as a readable path
    #: instead of asking the user to parse a key.
    segments: tuple[str, ...]
    filename: str
    year: str


def archive_filename(
    *,
    safe_name: str,
    detected_kind: str | None,
    invoice_number: str | None,
    invoice_date: date | None,
    document_type: DocumentType,
) -> str:
    """Build a stable, readable archive filename.

    Prefixing with the date and the invoice number makes a directory listing
    sort chronologically and stay searchable. The original name is preserved as
    the tail, because that is what the sender called it and a reviewer may need
    to recognise it.
    """
    stem, dot, extension = safe_name.rpartition(".")
    original_stem = stem if dot else safe_name
    verified_extension = _KIND_EXTENSIONS.get(detected_kind or "")
    if verified_extension:
        suffix = verified_extension
    elif dot and len(extension) <= 8 and extension.isalnum():
        # No signature verdict: keep the declared extension, but only if it is
        # harmless in shape. Never invent one.
        suffix = f".{extension.lower()}"
    else:
        suffix = ""

    parts: list[str] = []
    if invoice_date is not None:
        parts.append(invoice_date.isoformat())
    if invoice_number:
        parts.append(normalise_segment(invoice_number, fallback="ohne-nummer"))
    elif document_type in {DocumentType.invoice, DocumentType.credit_note}:
        parts.append("ohne-nummer")
    parts.append(normalise_segment(original_stem, fallback="dokument"))

    return "-".join(part for part in parts if part)[:150] + suffix


def tenant_namespace(*, tenant_id: uuid.UUID, tenant_slug: str) -> str:
    """The directory one tenant's archive lives in, and no other tenant's.

    Derived from the tenant's **id**, not from its name. A slug is unique in the
    database, but `normalise_segment` is not injective: it folds runs of
    separators, replaces everything outside a small allow-list, strips the edges
    and transliterates umlauts, so ``a--b``, ``a b`` and ``a+b`` all become
    ``a-b``. Two legitimately distinct tenants could therefore land in one
    directory - and once archiving became crash-safe by adopting an object whose
    bytes match, a shared directory plus identical bytes meant one tenant could
    take over another's file. The tenant-scoped database check cannot catch that:
    it deliberately cannot see a foreign record at all.

    The id leads and the readable slug follows. That order is deliberate: the
    length cap can then only ever shorten the readable half, so no two tenants
    can truncate into the same namespace. A UUID's own characters are already
    inside the allow-list, so nothing here can be mangled into somebody else's
    prefix.
    """
    readable = normalise_segment(tenant_slug, fallback="mandant")
    return f"{tenant_id}-{readable}"[:MAX_SEGMENT]


def build_target(
    *,
    tenant_id: uuid.UUID,
    tenant_slug: str,
    customer_name: str | None,
    project_name: str | None,
    document_type: DocumentType,
    reference_date: date | None,
    safe_name: str,
    detected_kind: str | None,
    invoice_number: str | None,
) -> ArchiveTarget:
    """Compute where a document would be archived.

    Pure: it writes nothing. The preview the user approves and the write that
    follows call this same function, so what was shown is what is used.

    ``tenant_id`` comes from the session-derived tenant context, never from a
    request - it is the authority for which namespace this document may reach.
    """
    year = str(reference_date.year) if reference_date else "ohne-datum"
    customer_segment = normalise_segment(customer_name or "", fallback="ohne-kunde")
    project_segment = normalise_segment(project_name or "", fallback="ohne-projekt")
    type_segment = _TYPE_FOLDERS.get(document_type, "Sonstige")
    tenant_segment = tenant_namespace(tenant_id=tenant_id, tenant_slug=tenant_slug)

    filename = archive_filename(
        safe_name=safe_name,
        detected_kind=detected_kind,
        invoice_number=invoice_number,
        invoice_date=reference_date,
        document_type=document_type,
    )
    segments = (tenant_segment, customer_segment, project_segment, year, type_segment)
    key = build_key(*segments, filename=filename)
    return ArchiveTarget(object_key=key, segments=segments, filename=filename, year=year)


def category_label(document_type: DocumentType) -> str:
    """The archive category a document type is filed under, as a person reads it.

    The same table the path is built from, so what the preview names and where
    the document lands cannot drift apart. It is a business word - "Rechnungen",
    not a path segment - and it carries no namespace, no root and no key.
    """
    return _TYPE_FOLDERS.get(document_type, "Sonstige")


def target_token(object_key: str) -> str:
    """An opaque handle for a computed destination.

    A caller that approved a destination has to be able to say *which* one, so
    the two-step archive release can refuse a target that moved in between.
    Handing out the key itself to do that would publish the archive's namespace
    - which begins with the tenant's id - for no reason the caller has any use
    for. A digest answers the only question the round trip asks: is this still
    the same destination.
    """
    return audit_values.fingerprint(object_key)


def idempotency_key(
    *, tenant_id: uuid.UUID, attachment_id: uuid.UUID, content_hash: str
) -> str:
    """The key that makes archiving safe to repeat.

    Bound to the *content*, not to the destination: re-archiving the same bytes
    of the same attachment is the same operation even if the customer assignment
    changed the folder in between. A different file produces a different key and
    is therefore a different archive record.
    """
    material = f"{tenant_id}:{attachment_id}:{content_hash}".encode()
    return hashlib.sha256(material).hexdigest()
