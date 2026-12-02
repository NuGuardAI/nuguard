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
