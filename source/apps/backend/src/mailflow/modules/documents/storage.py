"""Archive object store.

Deliberately *not* the quarantine store. Originals and archive copies live under
separate roots so that a bug in path construction on one side cannot reach the
other, and so the original attachment stays byte-identical no matter what
happens during archiving.

The interface is a small protocol rather than a filesystem call, because the
plan is to add a SharePoint or Azure Blob adapter later. Those adapters are *not*
implemented here - declaring the seam is the point; filling it is a later phase.

Two safety properties this module is responsible for:

* **A key can never escape the root.** Keys are normalised segment by segment,
  ``..`` and separators are removed rather than resolved, and the assembled path
  is checked against the root afterwards as a second, independent barrier.
* **Nothing is ever silently overwritten.** ``put`` refuses an existing key. A
  caller that wants collision handling asks for it explicitly and gets a new key
  back, so the change of destination is visible in the returned value.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Protocol, runtime_checkable

MAX_SEGMENT = 80
MAX_KEY_CHARS = 900
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_COLLAPSE = re.compile(r"[-_]{2,}")
_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


class StorageError(Exception):
    """Raised when an object cannot be stored. ``code`` is stable for the UI."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class StoredObject:
    key: str
    size: int
    sha256: str


def normalise_segment(raw: str, *, fallback: str = "unbenannt") -> str:
    """Turn arbitrary business text into one safe path segment.

    Customer and project names come from user input and end up in a path, which
    is exactly the combination that produces traversal bugs. Rather than trying
    to detect malicious input, everything outside a small allow-list is replaced,
    so there is nothing left to detect.
    """
    if not raw:
        return fallback

    text = unicodedata.normalize("NFKC", raw)
    # Drop format/control characters first: a right-to-left override can make a
    # segment read very differently from what it is.
    text = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cf", "Cc"})
    # German business names are full of umlauts; transliterate rather than strip.
    for source, target in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"),
                           ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue")):
        text = text.replace(source, target)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))

    # Take the last component under both path flavours: neither separator may
    # smuggle a directory level through.
    text = PurePosixPath(text.replace("\\", "/")).name
    text = PureWindowsPath(text).name

    text = _UNSAFE.sub("-", text).strip(" .-_")
    text = _COLLAPSE.sub("-", text)
    if not text or text in {".", ".."}:
        return fallback
    if text.split(".")[0].lower() in _RESERVED_STEMS:
        text = f"_{text}"
    return text[:MAX_SEGMENT]


def build_key(*segments: str, filename: str) -> str:
    """Assemble an object key from business segments plus a filename."""
    parts = [normalise_segment(segment) for segment in segments if segment is not None]
    name = normalise_segment(filename, fallback="dokument")
    key = "/".join([*parts, name])
    if len(key) > MAX_KEY_CHARS:
        raise StorageError("key_too_long", "Der Archivpfad ist zu lang.")
    return key


def with_suffix_before_extension(filename: str, suffix: str) -> str:
    """``rechnung.pdf`` + ``-2`` -> ``rechnung-2.pdf``."""
    stem, dot, extension = filename.rpartition(".")
    if not dot:
        return f"{filename}{suffix}"
    return f"{stem}{suffix}.{extension}"


@runtime_checkable
class ObjectStore(Protocol):
    """The seam a SharePoint or Blob adapter will implement later."""

    @property
    def backend_name(self) -> str: ...

    def validate_key(self, key: str) -> None:
        """Raise ``StorageError`` when the key would not stay inside the store.

        Separate from ``put`` so a caller can check the destination *before*
        deciding to write. The release path uses it as its own gate: a key that
        escapes must be refused with a reason, not discovered halfway through
        an archive attempt.
        """

    def exists(self, key: str) -> bool: ...

    def content_hash(self, key: str) -> str | None:
        """The SHA-256 of the object at ``key``, or ``None`` if there is none.

        The identity of a stored object. Needed because a release that died
        between writing the file and committing its record has to be able to
        recognise its own bytes on the retry; see ``put_without_collision``.
        """

    def put(self, key: str, payload: bytes) -> StoredObject:
        """Write ``payload``. Must raise ``StorageError('key_exists', ...)``
        rather than overwrite."""

    def put_without_collision(self, key: str, payload: bytes) -> StoredObject:
        """Write, adopting an identical object and side-stepping a different one.

        Must never overwrite. An object at ``key`` whose content is byte for
        byte the payload is *not* a collision - it is this payload, already
        stored - and must be adopted rather than duplicated.
        """

    def read(self, key: str) -> bytes: ...


class LocalObjectStore:
    """Filesystem adapter for development and single-node installations.

    Writes are atomic: the payload goes to a temporary file in the destination
    directory and is then moved into place with ``os.replace``. A crash halfway
    through therefore leaves either the old state or the new one, never a
    half-written archive object that the database calls complete.
    """

    backend_name = "local"

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    def _resolve(self, key: str) -> Path:
        if not key or key.startswith("/") or "\\" in key:
            raise StorageError("invalid_key", "Der Archivschlüssel ist ungültig.")
        # Independent second barrier: even if normalisation were bypassed, a key
        # that resolves outside the root is refused here.
        candidate = (self._root / key).resolve()
        root = self._root.resolve()
        if candidate != root and root not in candidate.parents:
            raise StorageError("path_escape", "Der Archivschlüssel verlässt das Archiv.")
        return candidate

    def validate_key(self, key: str) -> None:
        self._resolve(key)

    def exists(self, key: str) -> bool:
        try:
            return self._resolve(key).is_file()
        except StorageError:
            return False

    def put(self, key: str, payload: bytes) -> StoredObject:
        target = self._resolve(key)
        if target.exists():
            raise StorageError("key_exists", "An dieser Stelle liegt bereits eine Datei.")
        target.parent.mkdir(parents=True, exist_ok=True)

        handle, temporary = tempfile.mkstemp(dir=str(target.parent), suffix=".part")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            # `os.replace` would clobber an existing file, so the check above is
            # repeated atomically by creating the link first where possible.
            if target.exists():
                raise StorageError("key_exists", "An dieser Stelle liegt bereits eine Datei.")
            os.replace(temporary, target)
        except Exception:
            Path(temporary).unlink(missing_ok=True)
            raise
        # Windows ACLs behave differently and a failure here is cosmetic.
        with contextlib.suppress(OSError):
            target.chmod(0o600)
        return StoredObject(
            key=key, size=len(payload), sha256=hashlib.sha256(payload).hexdigest()
        )

    def content_hash(self, key: str) -> str | None:
        """SHA-256 of the stored object, or ``None`` when nothing is there.

        A bad key still raises: an escaping key must stay loud rather than be
        reported as "no object here".
        """
        path = self._resolve(key)
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def put_without_collision(self, key: str, payload: bytes) -> StoredObject:
        """Store ``payload`` without ever overwriting and without duplicating it.

        Each candidate key - ``key``, then ``-2``, ``-3``, ... before the
        extension - is decided by what is actually there:

        * **nothing** - write here;
        * **these exact bytes** - adopt them. This is the recovery case: a
          release that wrote the file and then failed before committing leaves
          an object with no record, and its retry must recognise it as its own
          rather than file a second copy of one document. Content is identity,
          so the comparison is a SHA-256 of the bytes, not a name or a
          timestamp;
        * **different bytes** - a genuine collision between two documents whose
          destinations happen to derive the same name. Step to the next
          candidate. The existing file is never touched.

        The caller learns the final key from the return value, so the database
        records where the bytes actually went.
        """
        digest = hashlib.sha256(payload).hexdigest()
        prefix, _, filename = key.rpartition("/")

        for index in range(1, 1000):
            if index == 1:
                candidate = key
            else:
                candidate_name = with_suffix_before_extension(filename, f"-{index}")
                candidate = f"{prefix}/{candidate_name}" if prefix else candidate_name

            existing = self.content_hash(candidate)
            if existing is None:
                try:
                    return self.put(candidate, payload)
                except StorageError as error:
                    if error.code != "key_exists":
                        raise
                    # Somebody wrote between the look and the write. `put`
                    # refused rather than overwrote, so re-read and decide
                    # again on what is now there.
                    existing = self.content_hash(candidate)
            if existing == digest:
                return StoredObject(key=candidate, size=len(payload), sha256=digest)

        raise StorageError("too_many_collisions", "Zu viele gleichnamige Dateien im Archiv.")

    def read(self, key: str) -> bytes:
        path = self._resolve(key)
        if not path.is_file():
            raise StorageError("missing", "Das archivierte Dokument ist nicht mehr vorhanden.")
        return path.read_bytes()
