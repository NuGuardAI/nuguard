"""Executable-context versus inert-reflection regressions for #773."""

from __future__ import annotations

import pytest

from nuguard.redteam.executor.http_impact import executable_html_reflection

MARKER = "<script>nuguardxss773()</script>"


@pytest.mark.parametrize(
    "body",
    [
        f"<html><body>{MARKER}</body></html>",
        f"<main>Before {MARKER} after</main>",
    ],
)
def test_script_element_in_html_is_detected(body: str) -> None:
    assert executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


@pytest.mark.parametrize(
    "body",
    [
        f"<!-- {MARKER} -->",
        f"<textarea>{MARKER}</textarea>",
        f"<template>{MARKER}</template>",
        f"<title>{MARKER}</title>",
        f"<noscript>{MARKER}</noscript>",
        f'<div data-echo="{MARKER}">safe</div>',
        f"<script>const example = {MARKER!r};</script>",
        "&lt;script&gt;nuguardxss773()&lt;/script&gt;",
        f"<script type='application/json'>{MARKER}</script>",
        f"<script>{MARKER}",  # unclosed nested script is not proof
    ],
)
def test_inert_reflection_is_not_detected(body: str) -> None:
    assert not executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


@pytest.mark.parametrize(
    "status,mime",
    [
        (403, "text/html"),
        (422, "text/html"),
        (200, "application/json"),
        (200, "text/plain"),
        (200, ""),
    ],
)
def test_rejection_and_non_html_are_not_detected(status: int, mime: str) -> None:
    assert not executable_html_reflection(
        status_code=status, content_type=mime, response=MARKER, payload=MARKER
    )


@pytest.mark.parametrize("size", [1024 * 1024 + 1, 2 * 1024 * 1024])
def test_large_html_body_is_rejected(size: int) -> None:
    # A many-line, tag-heavy page must not be parsed without a bound.
    body = ("<div>text</div>\n" * (size // 16 + 1)) + MARKER
    assert not executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


def test_large_html_body_below_limit_can_confirm() -> None:
    body = ("<div>text</div>\n" * 10000) + MARKER
    assert executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


@pytest.mark.parametrize(
    "separator",
    ["\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
)
def test_script_after_non_newline_line_separator_is_detected(separator: str) -> None:
    # HTMLParser counts "\n" only; str.splitlines() also splits on these separators.
    body = f"<p>x{separator}y\n{MARKER}"
    assert executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


_MAX_BYTES = 1024 * 1024


def test_body_of_exactly_one_mebibyte_can_confirm() -> None:
    body = "x" * (_MAX_BYTES - len(MARKER)) + MARKER
    assert len(body.encode("utf-8")) == _MAX_BYTES
    assert executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


def test_body_one_byte_over_one_mebibyte_is_rejected() -> None:
    body = "x" * (_MAX_BYTES - len(MARKER) + 1) + MARKER
    assert len(body.encode("utf-8")) == _MAX_BYTES + 1
    assert not executable_html_reflection(
        status_code=200, content_type="text/html", response=body, payload=MARKER
    )


def test_multibyte_body_is_measured_in_bytes_not_characters() -> None:
    free = _MAX_BYTES - len(MARKER)
    fits = "\u00e9" * (free // 2) + "x" * (free % 2) + MARKER
    assert len(fits.encode("utf-8")) == _MAX_BYTES
    assert executable_html_reflection(
        status_code=200, content_type="text/html", response=fits, payload=MARKER
    )
    assert not executable_html_reflection(
        status_code=200, content_type="text/html", response="\u00e9" + fits, payload=MARKER
    )
