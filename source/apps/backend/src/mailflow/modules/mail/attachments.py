"""Attachment handling: filename normalisation and the quarantine store.

Attachments are the classic malware delivery path, and MailFlow is the component
that would store them. The rules here are conservative on purpose:

* the **original name is preserved** for traceability, and a separate *safe* name
  is derived for anything that touches a filesystem or a `Content-Disposition`
  header;
* files land in an internal, tenant-scoped quarantine area under a **random**
  object name - the safe name is metadata, never the path, so a crafted filename
  cannot influence where bytes are written;
* nothing is executed, unpacked or opened;
* extension and MIME type are both distrusted, and a configurable deny list
  blocks executable types outright.

Downloading is off by default (`MAILFLOW_ATTACHMENT_DOWNLOAD_ENABLED=false`).
With it off, only metadata is imported - which is an honest state, not a silent
failure.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from mailflow.core.config import Settings
from mailflow.core.logging import get_logger

logger = get_logger(__name__)

MAX_SAFE_NAME = 120
DEFAULT_NAME = "attachment"

#: Windows reserved device names. A file called `CON.txt` is a hazard on Windows
#: regardless of what the mail client called it.
_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._ -]")
_COLLAPSE = re.compile(r"[ _]{2,}")


@dataclass(frozen=True, slots=True)
class StoredAttachment:
    object_reference: str
    checksum_sha256: str
    size: int


class AttachmentRejectedError(Exception):
    """Raised when an attachment must not be stored.

    ``code`` is a stable classification for the database and the audit trail.
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def normalise_filename(raw: str | None) -> str:
    """Derive a safe display/download name from an arbitrary attachment name.

    Handles the cases that actually appear in hostile mail: directory traversal
    (``../../etc/passwd``), Windows paths (``C:\\Windows\\system32\\evil.dll``),
    UNC paths, NUL bytes and other control characters, right-to-left override
    marks used to disguise an extension (``invoice\\u202Egpj.exe``), reserved
    device names, and names that are pure whitespace or dots.

    The original is *never* discarded - it is kept in `MessageAttachment.name`.
    """
    if not raw:
        return DEFAULT_NAME

    # Normalise unicode first: NFKC folds look-alike forms, and stripping the
    # bidirectional control characters removes the classic extension-spoof trick.
    name = unicodedata.normalize("NFKC", raw)
    name = "".join(ch for ch in name if unicodedata.category(ch) != "Cf")
    name = name.replace("\x00", "")
    name = "".join(ch for ch in name if ch.isprintable())

    # Take the final path component under both path flavours, so neither
    # separator can smuggle a directory through.
    name = PurePosixPath(name.replace("\\", "/")).name
    name = PureWindowsPath(name).name

    name = _UNSAFE_CHARS.sub("_", name).strip(" .")
    name = _COLLAPSE.sub("_", name)

    if not name:
        return DEFAULT_NAME

    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    if stem.lower() in _RESERVED_STEMS:
        stem = f"_{stem}"

    if len(stem) > MAX_SAFE_NAME:
        stem = stem[:MAX_SAFE_NAME]
    if len(suffix) > 20:
        suffix = suffix[:20]

    result = f"{stem}.{suffix}" if suffix else stem
    return result or DEFAULT_NAME


def extension_of(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    return suffix


def is_blocked_extension(name: str, settings: Settings) -> bool:
    return extension_of(name) in set(settings.attachment_blocked_extensions)


def checksum(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class QuarantineStore:
    """Tenant-scoped, non-executable storage for downloaded attachment bytes.

    Object names are random, not derived from the attachment name. That is the
    single most important property here: whatever a sender puts in the filename,
    it cannot influence the path that is written.
    """

    def __init__(self, settings: Settings, root: Path | None = None) -> None:
        self.settings = settings
        self._root = root or Path(settings.attachment_quarantine_dir)

    @property
    def root(self) -> Path:
        return self._root

    def object_path(self, reference: str) -> Path:
        """Resolve a stored reference back to a path, refusing anything outside.

        The reference comes from our own database, but resolving it defensively
        costs nothing and makes the invariant explicit.
        """
        candidate = (self._root / reference).resolve()
        root = self._root.resolve()
        if not candidate.is_relative_to(root):
            raise AttachmentRejectedError("path_escape", "The stored reference is invalid.")
        return candidate

    def build_reference(self, tenant_id: uuid.UUID, message_id: uuid.UUID) -> str:
        # tenant / message / random - readable enough to operate, opaque enough
        # that nothing about the mail is disclosed by the path.
        return f"{tenant_id}/{message_id}/{secrets.token_urlsafe(16)}.bin"

    def validate(self, *, name: str, size: int) -> None:
        if size > self.settings.attachment_max_bytes:
            raise AttachmentRejectedError(
                "too_large",
                f"The attachment exceeds the configured limit of "
                f"{self.settings.attachment_max_bytes} bytes.",
            )
        if is_blocked_extension(name, self.settings):
            raise AttachmentRejectedError(
                "blocked_extension",
                "This file type is not accepted for storage.",
            )

    def write(
        self, *, tenant_id: uuid.UUID, message_id: uuid.UUID, payload: bytes, name: str
    ) -> StoredAttachment:
        self.validate(name=name, size=len(payload))

        reference = self.build_reference(tenant_id, message_id)
        target = self.object_path(reference)
        target.parent.mkdir(parents=True, exist_ok=True)
        # `.bin` and no execute bit: the file is data, and the operating system is
        # told as much.
        target.write_bytes(payload)
        try:
            target.chmod(0o600)
        except OSError:  # pragma: no cover - Windows ACLs differ; not fatal
            logger.debug("could not tighten quarantine file permissions")

        return StoredAttachment(
            object_reference=reference,
            checksum_sha256=checksum(payload),
            size=len(payload),
        )

    def read(self, reference: str) -> bytes:
        path = self.object_path(reference)
        if not path.is_file():
            raise AttachmentRejectedError(
                "missing", "The stored attachment is no longer available."
            )
        return path.read_bytes()

    def delete(self, reference: str) -> bool:
        """Used to clean up after a failed import - a half-written import must not
        leave orphaned bytes in quarantine."""
        try:
            path = self.object_path(reference)
        except AttachmentRejectedError:  # pragma: no cover - defensive
            return False
        if path.is_file():
            path.unlink()
            return True
        return False


def content_disposition(safe_name: str) -> str:
    """A `Content-Disposition` value that cannot be turned into an inline render.

    Always ``attachment``. The filename is ASCII-folded for the legacy parameter
    and UTF-8 percent-encoded for ``filename*``, per RFC 6266.
    """
    from urllib.parse import quote

    ascii_name = safe_name.encode("ascii", "replace").decode("ascii").replace('"', "_")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(safe_name)}"
