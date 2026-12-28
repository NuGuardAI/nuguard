"""Whole-word keyword matching for SBOM names and descriptions."""

from __future__ import annotations

import re
from collections.abc import Iterable

# "PDFReader" -> "PDF Reader", "uploadFile" -> "upload File"
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _words(text: str) -> str:
    """Lowercase *text* and reduce every separator, including ``_`` and ``-``, to a space."""
    return " ".join(re.findall(r"[^\W_]+", _CAMEL_BOUNDARY.sub(" ", text).lower()))


def mentions_any(text: str, keywords: Iterable[str]) -> bool:
    """Return True when *text* contains a keyword as a word, not inside another word.

    Simple inflections count (``files``, ``uploaded``, ``scanner``).

    >>> mentions_any("read_file", ["file"]), mentions_any("user_profile", ["file"])
    (True, False)
    """
    haystack = _words(text)
    return any(
        re.search(
            rf"(?<![a-z]){re.escape(_words(kw))}(?:s|d|ed|er|ing|ner|ned|ning|ion)?(?![a-z])",
            haystack,
        )
        for kw in keywords
    )
