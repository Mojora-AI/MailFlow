"""Which attachments are worth processing.

A mail signature carries a logo. A newsletter carries a tracking pixel. A
calendar invitation carries an ``.ics``. None of them is an invoice, and a review
queue full of company logos is a review queue nobody looks at.

The filter is **conservative in the safe direction**: the default for anything
inline or referenced by the message body is *exclude*, because that is what a
signature graphic looks like. Excluding is not deleting - the attachment row
stays with a recorded reason, so an operator can see why it was skipped and a
person can still process it by hand.

Pure and side-effect free, so every rule below is directly testable.
"""

from __future__ import annotations

from dataclasses import dataclass

from mailflow.core.config import Settings
from mailflow.modules.mail.attachments import extension_of, is_blocked_extension

#: Images below this are decoration: logos, separators, tracking pixels. A
#: scanned invoice is never 4 kB.
MIN_IMAGE_BYTES = 25_000

#: Anything at all below this cannot be a document.
MIN_DOCUMENT_BYTES = 512

#: Extensions the pipeline can look inside. Kept as a constant rather than read
#: from the declared MIME type, which is the sender's claim.
DOCUMENT_EXTENSIONS = frozenset({".pdf", ".xml"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})
TEXT_EXTENSIONS = frozenset({".txt"})

#: File names that are technical artefacts of the mail transport rather than
#: business documents.
_TECHNICAL_NAMES = frozenset(
    {
        "winmail.dat",       # TNEF wrapper
        "smime.p7s",         # signature block
        "smime.p7m",
        "ATT00001.txt",
        "image001.png",      # Outlook's own inline naming
        "image002.png",
        "image003.png",
        "oledata.mso",
    }
)

_TECHNICAL_EXTENSIONS = frozenset({".ics", ".vcf", ".p7s", ".p7m", ".dat", ".asc"})


@dataclass(frozen=True, slots=True)
class Relevance:
    """Why an attachment will or will not be processed."""

    relevant: bool
    #: Stable classification for the audit trail and the UI.
    code: str
    #: A short German sentence, shown as-is.
    reason: str


RELEVANT = Relevance(True, "relevant", "Wird als Geschäftsdokument verarbeitet.")


@dataclass(frozen=True, slots=True)
class AttachmentFacts:
    """What is known before the bytes are fetched.

    Everything here comes from Graph's metadata, so none of it is trusted for
    anything but *scheduling*. The real file type is established after the
    download by inspecting the signature.
    """

    name: str
    safe_name: str
    size: int
    is_inline: bool
    content_id: str | None
    content_type: str | None
    attachment_type: str


def classify(facts: AttachmentFacts, settings: Settings) -> Relevance:
    """Decide whether an attachment is worth fetching and analysing."""
    extension = extension_of(facts.safe_name)

    # An item or reference attachment is a pointer to another mail or a cloud
    # file, not a file we hold. Following either would leave the read-only
    # boundary this product is built on.
    if facts.attachment_type != "file":
        return Relevance(
            False,
            "not_a_file",
            "Kein Dateianhang (eingebettete Nachricht oder Verweis).",
        )

    if is_blocked_extension(facts.safe_name, settings):
        return Relevance(False, "blocked_extension", "Dieser Dateityp wird nicht gespeichert.")

    if facts.name in _TECHNICAL_NAMES or extension in _TECHNICAL_EXTENSIONS:
        return Relevance(
            False, "technical_attachment", "Technischer Anhang, kein Geschäftsdokument."
        )

    # Inline and content-id are the signature of a graphic the body references.
    # This is the conservative default the module docstring describes: a genuine
    # invoice sent inline is rare, and it is still reachable by hand.
    if facts.is_inline or facts.content_id:
        return Relevance(
            False,
            "inline_content",
            "Eingebetteter Inhalt (z. B. Signaturgrafik) - wird nicht als Dokument "
            "verarbeitet.",
        )

    if facts.size <= 0:
        return Relevance(False, "empty_file", "Die Datei ist leer.")

    if facts.size > settings.attachment_max_bytes:
        return Relevance(
            False, "too_large", "Der Anhang überschreitet die zulässige Größe."
        )

    if extension in IMAGE_EXTENSIONS:
        if facts.size < MIN_IMAGE_BYTES:
            return Relevance(
                False,
                "small_image",
                "Kleines Bild (vermutlich Logo oder Zählpixel).",
            )
        # A large image may well be a scan. It is scheduled, and the pipeline
        # will report honestly that no text recognition is available.
        return RELEVANT

    if extension in DOCUMENT_EXTENSIONS or extension in TEXT_EXTENSIONS:
        if facts.size < MIN_DOCUMENT_BYTES:
            return Relevance(
                False, "too_small", "Die Datei ist zu klein für ein Geschäftsdokument."
            )
        return RELEVANT

    if extension not in set(settings.document_supported_extensions):
        return Relevance(
            False,
            "unsupported_format",
            "Dieses Dateiformat wird in dieser Phase nicht automatisch ausgewertet.",
        )

    return RELEVANT
