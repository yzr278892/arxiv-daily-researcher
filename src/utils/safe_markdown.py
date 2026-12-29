"""Context-aware helpers for rendering external data into Markdown.

Reports and notifications combine program-owned Markdown/HTML structure with
paper metadata and LLM output.  Escaping the latter at the boundary keeps a
title, abstract, or model response from becoming a heading, link, raw HTML
element, or platform-specific formatting directive.
"""

from __future__ import annotations

import html
import re
from urllib.parse import quote

from utils.safe_url import safe_http_url


# These characters can change Markdown/GFM structure.  ``<``, ``>``, ``&``
# and quotes are handled by ``html.escape`` after this pass, so HTML entities
# remain valid text entities rather than receiving a stray Markdown backslash.
_MARKDOWN_CONTROL_CHARACTERS = frozenset(r"\\*_{}[]()!|~")
_MARKDOWN_URL_SAFE_CHARACTERS = ":/?#[]@!$&'*+,;=%"
_LINE_PREFIX = re.compile(r"^(\s{0,3})([#>+\-=]|\d+\.)(?=\s|$)")
_BACKTICK_SENTINEL = "\x00markdown-backtick\x00"

# Some translations double the backslashes around a formula and retain the
# original backslashes in its TeX commands.
LATEX_MATH_SPAN = re.compile(
    r"(?<!\\)\\{1,2}\((?P<tex_inline>(?:\\(?!\\?[()])[^\n]|[^\\\n])*?)\\{1,2}\)"
    r"|(?<!\\)\\{1,2}\[(?P<tex_display>[\s\S]*?)(?<!\\)\\{1,2}\]"
    r"|(?<![\\$])\$\$(?!\$)(?P<dollar_display>(?:\\[\s\S]|[^\\$])*?)\$\$(?!\$)"
    r"|(?<![\\$])\$(?![\s$])(?P<dollar_inline>(?:\\[^\n]|[^\\$\n])+?)(?<!\s)\$(?![\d$])"
)
# Keep embedded links and markup escaped in readers without a math extension.
_UNSAFE_MATH_MARKUP = re.compile(
    r"<[A-Za-z!?/][^<>]*>|\]\s*[\[(]|\x60|[\x00-\x08\x0b-\x1f]"
    r"|^[ \t]{0,3}(?:#{1,6}|>|[-+*]|\d+[.)])(?=\s|$)",
    re.MULTILINE,
)


class MarkdownFragment(str):
    """A Markdown fragment produced by this module, rather than external text."""


def markdown_text(value: object, *, multiline: bool = True) -> str:
    """Return external text that is safe to insert into Markdown structure.

    Program-generated Markdown should be composed separately around this
    value.  Newlines are retained for paragraphs, quotations and lists by
    default; table cells and link labels can request a single-line value.
    """
    if value is None:
        return ""
    if isinstance(value, MarkdownFragment):
        return str(value)

    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if not multiline:
        text = " ".join(text.split("\n"))

    # Strip control characters which have no useful report representation but
    # can confuse downstream webhook/Markdown consumers.  Tabs and newlines
    # are retained when applicable for readable prose.
    text = "".join(
        character
        if character in {"\n", "\t"} or ord(character) >= 0x20
        else "\uFFFD"
        for character in text
    )
    # A backslash does not neutralize a backtick inside a Markdown code span.
    # Convert it to a character reference after HTML escaping instead, so the
    # parser never sees a literal delimiter while ordinary prose still displays
    # the original character.
    text = text.replace("`", _BACKTICK_SENTINEL)
    markdown_escaped = "".join(
        f"\\{character}" if character in _MARKDOWN_CONTROL_CHARACTERS else character
        for character in text
    )
    # These characters only introduce Markdown block syntax at the start of a
    # line.  Escaping them there avoids gratuitously changing normal prose such
    # as hyphenated paper titles, equations, decimal numbers, or identifiers.
    markdown_escaped = "\n".join(
        _LINE_PREFIX.sub(lambda match: f"{match.group(1)}\\{match.group(2)}", line)
        for line in markdown_escaped.split("\n")
    )
    return html.escape(markdown_escaped, quote=True).replace(_BACKTICK_SENTINEL, "&#96;")


def normalize_latex_math_delimiters(text: str) -> str:
    """Use KaTeX-compatible dollar delimiters for paired TeX expressions."""
    def normalize(match: re.Match[str]) -> str:
        kind = match.lastgroup
        if not kind.startswith("tex_"):
            return match[0]
        expression = match[kind].strip()
        if not expression:
            return match[0]
        delimiter = "$$" if kind == "tex_display" else "$"
        return f"{delimiter}{expression}{delimiter}"

    return LATEX_MATH_SPAN.sub(normalize, text)


def markdown_math_text(value: object) -> MarkdownFragment:
    """Escape prose and preserve TeX in explicitly delimited math."""
    if value is None:
        return MarkdownFragment("")
    source = str(value).replace("\r\n", "\n").replace("\r", "\n")
    parts = []
    end = 0
    for match in LATEX_MATH_SPAN.finditer(source):
        kind = match.lastgroup
        expression = match[kind].strip()
        if not expression or _UNSAFE_MATH_MARKUP.search(expression):
            continue
        if kind.endswith("_inline") and match.start() == end and parts and parts[-1].endswith("$"):
            # Adjacent inline delimiters would otherwise form a dollar run.
            parts.append(" ")
        else:
            parts.append(markdown_text(source[end : match.start()]).replace("$", "&#36;"))
        if kind.endswith("_display"):
            parts.append(f"\n\n$$\n{expression}\n$$\n\n")
        else:
            parts.append(f"${expression}$")
        end = match.end()
    parts.append(markdown_text(source[end:]).replace("$", "&#36;"))
    return MarkdownFragment("".join(parts))


def markdown_table_cell(value: object) -> str:
    """Return a safe one-line Markdown table cell."""
    return markdown_text(value, multiline=False)


def markdown_link(label: object, url: object) -> MarkdownFragment:
    """Return a safe Markdown link, or an empty string for an unsafe URL.

    URL percent-encoding excludes the Markdown-closing parenthesis and spaces,
    so a valid HTTP(S) URL cannot escape the destination portion of the link.
    """
    safe_url = safe_http_url(url, prefer_https=True)
    if not safe_url:
        return MarkdownFragment("")

    destination = quote(safe_url, safe=_MARKDOWN_URL_SAFE_CHARACTERS)
    return MarkdownFragment(f"[{markdown_text(label, multiline=False)}]({destination})")
