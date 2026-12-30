"""Mail content sanitising.

Mail bodies are attacker-controlled content that happens to arrive over an
authenticated channel. Nothing here trusts them.

Two guarantees:

1. **Active content cannot survive.** Sanitising happens on the way *in*, so a raw
   payload never sits in the database waiting for someone to render it by
   accident. Scripts, forms, iframes, objects, embeds and every ``on*`` handler
   are removed; only a small allow-list of formatting tags remains.
2. **Remote content does not load by itself.** External images and other remote
   references are stripped and counted, so the UI can honestly say "3 external
   images were blocked" instead of silently phoning home to a tracking pixel the
   moment a reviewer opens the mail.

The heavy lifting is done by ``nh3`` (the Rust *ammonia* sanitiser), which parses
the document properly rather than pattern-matching it - the only approach that
survives contact with real mail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

import nh3

#: Formatting only. No script, no form, no iframe, no object, no embed, no style.
ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "col",
        "colgroup", "dd", "del", "div", "dl", "dt", "em", "h1", "h2", "h3", "h4",
        "h5", "h6", "hr", "i", "li", "ol", "p", "pre", "q", "s", "small", "span",
        "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
        "tr", "u", "ul",
    }
)

#: `style` is deliberately absent: it can load remote content
#: (`background-image: url(...)`) and drive layout-based exfiltration.
ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
    "col": {"span"},
    "colgroup": {"span"},
}

#: Only these URL schemes may appear in a link. No `javascript:`, no `data:`.
ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto", "tel"})

#: Elements that pull remote content. Counted, then removed entirely.
_REMOTE_TAG_RE = re.compile(
    r"<\s*(img|image|iframe|frame|embed|object|source|video|audio|track|link)\b[^>]*>",
    re.IGNORECASE,
)
_CSS_URL_RE = re.compile(r"url\s*\(\s*['\"]?\s*(https?:|//)", re.IGNORECASE)
_BLOCK_BOUNDARY_RE = re.compile(
    r"</\s*(p|div|br|tr|li|h[1-6]|table|blockquote|pre)\s*>", re.IGNORECASE
)
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class SanitizedBody:
    """The result of cleaning one mail body."""

    #: Safe HTML, or ``None`` when the source was plain text.
    html: str | None
    #: Plain-text projection, always present.
    text: str
    preview: str
    content_type: str
    #: True when anything was removed.
    sanitized: bool
    #: How many remote references were blocked.
    blocked_remote_content: int
    truncated: bool


def count_remote_references(html: str) -> int:
    return len(_REMOTE_TAG_RE.findall(html)) + len(_CSS_URL_RE.findall(html))


def html_to_text(html: str) -> str:
    """A readable plain-text projection.

    Not a full renderer - just enough that a reviewer can read the message in the
    safe text view without any HTML being interpreted at all.
    """
    text = re.sub(r"(?is)<\s*(script|style|head)\b.*?<\s*/\s*\1\s*>", " ", html)
    text = _BLOCK_BOUNDARY_RE.sub("\n", text)
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
    text = _TAG_RE.sub(" ", text)
    text = unescape(text)
    text = _WHITESPACE_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


def sanitize_html(html: str) -> str:
    return nh3.clean(
        html,
        tags=set(ALLOWED_TAGS),
        attributes={tag: set(attrs) for tag, attrs in ALLOWED_ATTRIBUTES.items()},
        url_schemes=set(ALLOWED_URL_SCHEMES),
        strip_comments=True,
        link_rel="noopener noreferrer nofollow",
    )


def sanitize_body(
    raw: str | None,
    *,
    content_type: str | None,
    max_chars: int = 400_000,
) -> SanitizedBody:
    """Clean one mail body for storage.

    ``max_chars`` bounds the work: an unusually large body is truncated *before*
    sanitising, so a hostile 200 MB document cannot turn into a denial of service.
    """
    source = raw or ""
    truncated = False
    if len(source) > max_chars:
        source = source[:max_chars]
        truncated = True

    is_html = (content_type or "").strip().lower() == "html"

    if not is_html:
        text = source.strip()
        return SanitizedBody(
            html=None,
            text=text,
            preview=make_preview(text),
            content_type="text",
            sanitized=False,
            blocked_remote_content=0,
            truncated=truncated,
        )

    blocked = count_remote_references(source)
    cleaned = sanitize_html(source)
    text = html_to_text(source)

    # Comparing lengths is a cheap, honest signal: nh3 only ever removes.
    changed = len(cleaned) != len(source) or blocked > 0

    return SanitizedBody(
        html=cleaned,
        text=text,
        preview=make_preview(text),
        content_type="html",
        sanitized=changed,
        blocked_remote_content=blocked,
        truncated=truncated,
    )


def make_preview(text: str, *, limit: int = 240) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"
