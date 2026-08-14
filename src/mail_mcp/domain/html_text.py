from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag

_DANGEROUS_TAGS = ("script", "style", "iframe", "object", "embed", "svg")
_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "header",
    "footer",
    "blockquote",
    "table",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


@dataclass(frozen=True)
class SanitizedText:
    text: str
    truncated: bool


def html_to_text(source: str, *, max_chars: int = 100_000) -> SanitizedText:
    if max_chars < 0:
        raise ValueError("max_chars cannot be negative")
    source = re.sub(
        r"<embed\b[^>]*>.*?</embed\s*>", "", source, flags=re.IGNORECASE | re.DOTALL
    )
    soup = BeautifulSoup(source, "html.parser")
    for tag in soup.find_all(_DANGEROUS_TAGS):
        tag.decompose()
    rendered = "".join(_render(child) for child in soup.children)
    cleaned = _clean_text(rendered)
    truncated = len(cleaned) > max_chars
    return SanitizedText(cleaned[:max_chars], truncated)


def _render(node: PageElement) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""
    name = (node.name or "").lower()
    if name == "br":
        return "\n"
    if name == "img":
        alt = _clean_inline(str(node.get("alt", "")))
        return f" {alt or '[image]'} "
    content = "".join(_render(child) for child in node.children)
    if name == "li":
        return f"- {content.strip()}\n"
    if name in _BLOCK_TAGS or name in {"ul", "ol"}:
        return f"\n\n{content}\n\n"
    return content


def _clean_text(value: str) -> str:
    value = value.replace("\xa0", " ")
    value = "".join(
        character
        for character in value
        if character in {"\n", "\t"} or unicodedata.category(character) != "Cc"
    )
    value = value.replace("\t", " ")
    lines = [re.sub(r"[ \f\v]+", " ", line).strip() for line in value.splitlines()]
    output: list[str] = []
    for line in lines:
        if line:
            output.append(line)
        elif output and output[-1] != "":
            output.append("")
    while output and output[-1] == "":
        output.pop()
    return "\n".join(output)


def _clean_inline(value: str) -> str:
    cleaned = "".join(
        character for character in value if unicodedata.category(character) != "Cc"
    )
    return re.sub(r"\s+", " ", cleaned).strip()[:256]
