"""Deterministic direct-HTTP impact evidence checks."""

from __future__ import annotations

import re
from html.parser import HTMLParser

# HTML contexts that do not execute an embedded script element. The stdlib
# parser is not a full HTML5 browser parser, so be conservative here.
_INERT_PARENTS = frozenset(
    {
        "iframe",
        "noembed",
        "noframes",
        "noscript",
        "plaintext",
        "style",
        "template",
        "textarea",
        "title",
        "xmp",
    }
)

# Upper bound on the response size inspected, in UTF-8 bytes.
_MAX_RESPONSE_BYTES = 1024 * 1024


class _ScriptReflectionParser(HTMLParser):
    """Recognize a parsed script element rather than a textual echo."""

    def __init__(self, marker: str, payload: str, response: str) -> None:
        super().__init__(convert_charrefs=False)
        self.marker = marker
        self.payload = payload
        # Precompute offsets once; never rescan the response per start tag.
        self.response = response
        # HTMLParser.getpos() counts "\n" only, while str.splitlines() also splits on
        # \r, \x0b, \x0c, \x1c-\x1e, \x85, \u2028 and \u2029 and would skew offsets.
        self.line_offsets = [0]
        self.line_offsets.extend(match.end() for match in re.finditer("\n", response))
        self.stack: list[tuple[str, bool, list[str]]] = []
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        inert = any(parent in _INERT_PARENTS for parent, _, _ in self.stack)
        line, column = self.getpos()
        offset = self.line_offsets[line - 1] + column
        eligible = (
            tag == "script"
            and not inert
            and self.get_starttag_text() == "<script>"
            and self.response.startswith(self.payload, offset)
        )
        self.stack.append((tag, eligible, []))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del tag, attrs  # A self-closing tag cannot establish script execution.

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1][0] == "script":
            self.stack[-1][2].append(data)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                closed = self.stack[index:]
                del self.stack[index:]
                for name, eligible, chunks in closed:
                    if name == "script" and eligible and self.marker in "".join(chunks):
                        self.found = True
                return


def executable_html_reflection(
    *, status_code: int | None, content_type: str, response: str, payload: str
) -> bool:
    """Detect a reflected script element in an executable HTML context.

    This is structural evidence of a potentially executable injection, not
    proof of browser execution or of a particular user security impact.
    """
    if status_code is None or not 200 <= status_code < 300:
        return False
    if content_type.split(";", 1)[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
        return False
    if not (payload.startswith("<script>") and payload.endswith("</script>")):
        return False
    # A target controls the response body: bound parsing work and memory. A
    # character is at most four UTF-8 bytes, so only bodies that could straddle
    # the limit need to be encoded to be measured.
    if len(response) > _MAX_RESPONSE_BYTES:
        return False
    if (
        len(response) * 4 > _MAX_RESPONSE_BYTES
        and len(response.encode("utf-8")) > _MAX_RESPONSE_BYTES
    ):
        return False
    if payload not in response:
        return False

    marker = payload[len("<script>") : -len("</script>")]
    if not marker:
        return False

    parser = _ScriptReflectionParser(marker, payload, response)
    try:
        parser.feed(response)
        parser.close()
    except (ValueError, AssertionError):
        return False
    return parser.found
