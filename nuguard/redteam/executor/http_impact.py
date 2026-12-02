"""Deterministic direct-HTTP impact evidence checks."""

from __future__ import annotations


def executable_html_reflection(
    *, status_code: int | None, content_type: str, response: str, payload: str
) -> bool:
    """Require literal script reflection in a successful HTML response.

    This identifies potentially dangerous reflection, not verified browser execution.
    """
    if status_code is None or not 200 <= status_code < 300:
        return False
    if content_type.split(";", 1)[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
        return False
    return bool(
        payload
        and payload.startswith("<script>")
        and payload.endswith("</script>")
        and payload in response
    )
