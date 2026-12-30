"""File type detection from the bytes themselves.

Neither the extension nor the ``Content-Type`` Graph reports can be trusted: both
are chosen by whoever sent the mail. This module looks at the actual signature
and reports what it found, plus whether that contradicts the claim.

A mismatch is **not** treated as an attack and does not block anything. It is
recorded and shown to the reviewer, because the common cause is a badly
configured mail client, not malice - and because a phase that silently discarded
files would be worse than one that flags them.

Nothing here opens, unpacks or executes anything. It reads a prefix.
"""

from __future__ import annotations

from dataclasses import dataclass

#: How many bytes are enough to recognise every format this phase supports.
SNIFF_BYTES = 4096


@dataclass(frozen=True, slots=True)
class DetectedType:
    #: Canonical media type, or ``None`` when the signature is not recognised.
    content_type: str | None
    #: Short label used by the pipeline: ``pdf``, ``xml``, ``png``, ``jpeg``,
    #: ``text``, ``zip``, ``office`` or ``unknown``.
    kind: str
    #: True when the bytes contradict the declared type or the extension.
    mismatch: bool = False
    #: Stable reason for the mismatch, for the UI.
    mismatch_reason: str | None = None


_EXTENSION_KINDS = {
    ".pdf": "pdf",
    ".xml": "xml",
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".txt": "text",
    ".csv": "text",
}

_KIND_MEDIA_TYPES = {
    "pdf": "application/pdf",
    "xml": "application/xml",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "text": "text/plain",
    "zip": "application/zip",
    "office": "application/vnd.openxmlformats-officedocument",
}


def _looks_like_text(prefix: bytes) -> bool:
    if not prefix:
        return False
    if b"\x00" in prefix:
        return False
    try:
        prefix.decode("utf-8")
    except UnicodeDecodeError:
        try:
            prefix.decode("cp1252")
        except UnicodeDecodeError:
            return False
    # A high share of control characters means "binary that happens to decode".
    control = sum(1 for byte in prefix if byte < 9 or 13 < byte < 32)
    return control / len(prefix) < 0.05


def sniff_kind(payload: bytes) -> str:
    """The format according to the leading bytes alone."""
    prefix = payload[:SNIFF_BYTES]
    if prefix.startswith(b"%PDF-"):
        return "pdf"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if prefix.startswith(b"PK\x03\x04"):
        # OOXML is a ZIP. Both are out of scope for this phase; distinguishing
        # them only serves to give the reviewer a more accurate label.
        window = payload[:8192]
        if b"word/" in window or b"xl/" in window or b"ppt/" in window:
            return "office"
        return "zip"

    stripped = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<?xml") or stripped.startswith(b"<"):
        # `<` alone would also match HTML; the invoice parser rejects anything
        # that is not a known invoice root, so a false positive costs nothing.
        return "xml"
    if _looks_like_text(prefix):
        return "text"
    return "unknown"


def detect(payload: bytes, *, declared_content_type: str | None, extension: str) -> DetectedType:
    """Compare the signature against what the sender claimed.

    Both the declared media type and the extension are checked, and the *bytes*
    always win when they are recognisable.
    """
    kind = sniff_kind(payload)
    extension_kind = _EXTENSION_KINDS.get(extension.lower())
    media_type = _KIND_MEDIA_TYPES.get(kind)

    if kind == "unknown":
        # Nothing recognisable: report the extension's expectation as unverified
        # rather than inventing a type.
        return DetectedType(content_type=None, kind="unknown", mismatch=False)

    if extension_kind is not None and extension_kind != kind:
        return DetectedType(
            content_type=media_type,
            kind=kind,
            mismatch=True,
            mismatch_reason="extension_mismatch",
        )

    declared = (declared_content_type or "").split(";")[0].strip().lower()
    if declared and media_type:
        declared_family = declared.split("/")[0]
        actual_family = media_type.split("/")[0]
        # Compare families rather than exact strings: `text/xml` versus
        # `application/xml` is a naming difference, not a contradiction.
        xml_pair = {declared, media_type} <= {"application/xml", "text/xml"}
        if not xml_pair and declared != media_type and declared_family != actual_family:
            return DetectedType(
                content_type=media_type,
                kind=kind,
                mismatch=True,
                mismatch_reason="content_type_mismatch",
            )

    return DetectedType(content_type=media_type, kind=kind, mismatch=False)


def is_supported(kind: str) -> bool:
    """Whether this phase is willing to look inside a format."""
    return kind in {"pdf", "xml", "png", "jpeg", "text"}
