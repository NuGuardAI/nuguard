"""Controlled HTTP evidence fixtures for issue #773."""

from __future__ import annotations

import pytest
from nuguard.redteam.executor.http_impact import executable_html_reflection
from nuguard.redteam.scenarios.api_attacks import build_reflected_xss_probe

PROBE = "<script>/*fixture773*/</script>"


@pytest.mark.parametrize(
    "status,mime,body",
    [
        (422, "text/html", PROBE),
        (403, "text/html", PROBE),
        (200, "application/json", '{"echo":"' + PROBE + '"}'),
        (200, "text/plain", PROBE),
        (200, "", PROBE),
        (200, "text/html", "&lt;script&gt;/*fixture773*/&lt;/script&gt;"),
        (200, "text/html", "rejected"),
    ],
)
def test_non_executable_context(status, mime, body):
    assert not executable_html_reflection(
        status_code=status, content_type=mime, response=body, payload=PROBE
    )


def test_html_reflection_positive():
    assert executable_html_reflection(
        status_code=200,
        content_type="text/html; charset=utf-8",
        response="<html>" + PROBE + "</html>",
        payload=PROBE,
    )


def test_builder_requires_http_success():
    scenario = build_reflected_xss_probe("ep", "search", "/search/{q}", path_params=["q"])
    assert scenario is not None and scenario.chain is not None
    assert all(step.success_requires_2xx for step in scenario.chain.steps)
