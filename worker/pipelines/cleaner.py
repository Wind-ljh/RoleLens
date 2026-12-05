"""Block-aware HTML-to-text cleaner and plain-text normalizer.

Fixes the inline-tag line-break bug (e.g., `<span>202</span><span>7</span>年`
must remain `"2027年"`, never `"202\\n7\\n年"`). Only block-level elements
introduce line breaks; inline tags never emit newlines.
"""

from __future__ import annotations

import re
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "tfoot",
        "thead",
        "tr",
        "ul",
    }
)

CELL_TAGS: frozenset[str] = frozenset({"td", "th"})
SKIP_TAGS: frozenset[str] = frozenset({"script", "style", "noscript", "template", "svg"})

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def _emit_newline(buf: list[str]) -> None:
    if not buf:
        return
    if not buf[-1].endswith("\n"):
        buf.append("\n")


def _walk_dom(node: Tag | NavigableString, buf: list[str], in_pre: bool = False) -> None:
    if isinstance(node, Comment):
        return

    if isinstance(node, NavigableString):
        text = str(node).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
        text = _ZERO_WIDTH_RE.sub("", text)
        if not text:
            return
        if in_pre:
            buf.append(text)
            return
        # Inside HTML outside <pre>, source-code newlines/tabs are whitespace, not line breaks.
        # Preserve single space only when separating non-CJK tokens or meaningful whitespace.
        if text.strip() == "":
            # Pure indentation/line-wrap whitespace in HTML source
            if buf and not buf[-1].endswith(("\n", " ", "\t")):
                # Avoid injecting spaces between adjacent CJK characters wrapped in source HTML
                prev_char = buf[-1][-1]
                if prev_char.isascii() and prev_char.isalnum():
                    buf.append(" ")
            return
        normalized = re.sub(r"\s+", " ", text)
        # Avoid leading space right after a block newline
        if buf and buf[-1].endswith("\n"):
            normalized = normalized.lstrip(" ")
        buf.append(normalized)
        return

    if not isinstance(node, Tag):
        return

    tag_name = (node.name or "").lower()
    if tag_name in SKIP_TAGS:
        return

    if tag_name == "br":
        buf.append("\n")
        return

    is_block = tag_name in BLOCK_TAGS
    is_cell = tag_name in CELL_TAGS
    next_in_pre = in_pre or (tag_name == "pre")

    if is_block:
        _emit_newline(buf)

    for child in node.children:
        _walk_dom(child, buf, in_pre=next_in_pre)

    if is_cell:
        if buf and not buf[-1].endswith(("\n", " ", "\t")):
            buf.append("\t")
    elif is_block:
        _emit_newline(buf)


def clean_plain_text(text: str) -> str:
    """Normalize raw plain text (e.g., V2EX Markdown) into clean line-based text."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)

    lines: list[str] = []
    for raw_line in cleaned.split("\n"):
        line = _HORIZONTAL_SPACE_RE.sub(" ", raw_line).strip()
        lines.append(line)

    joined = "\n".join(lines)
    joined = _MULTI_NEWLINE_RE.sub("\n\n", joined)
    return joined.strip()


def clean_html_to_text(html: str) -> str:
    """Convert HTML into clean plain text with strict block-level line breaks only.

    Inline tags (`span`, `font`, `strong`, `b`, `em`, `a`, `u`, etc.) are flattened
    in place without introducing line breaks.
    """
    if not html:
        return ""

    soup = BeautifulSoup(html, "lxml")
    root = soup.body if soup.body is not None else soup

    buf: list[str] = []
    _walk_dom(root, buf, in_pre=False)

    raw_text = "".join(buf)
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    lines: list[str] = []
    for raw_line in raw_text.split("\n"):
        # Preserve tab separators between table cells while collapsing extra spaces
        parts = [
            _HORIZONTAL_SPACE_RE.sub(" ", part).strip()
            for part in raw_line.split("\t")
        ]
        line = " | ".join(p for p in parts if p)
        lines.append(line)

    # Collapse consecutive blank lines to at most a single blank line
    compacted: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if not prev_blank and compacted:
                compacted.append("")
                prev_blank = True
        else:
            compacted.append(line)
            prev_blank = False

    return "\n".join(compacted).strip()
