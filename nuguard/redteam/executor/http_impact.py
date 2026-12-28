"""Deterministic direct-HTTP impact evidence checks."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any, Literal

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


StateChangeVerdict = Literal["confirmed", "rejected", "inconclusive"]

# Keys under which servers commonly repeat the request (or describe a failure).
# Privilege values found there say nothing about the state the server applied.
_ECHO_KEYS = frozenset(
    {
        "args",
        "available_roles",
        "availableroles",
        "available_permissions",
        "availablepermissions",
        "before",
        "body",
        "detail",
        "echo",
        "error",
        "errors",
        "form",
        "input",
        "json",
        "params",
        "payload",
        "previous",
        "received",
        "request",
        "requestbody",
        "request_body",
        "requested",
        "submitted",
    }
)
_REJECTION_STATUSES = frozenset({"denied", "error", "forbidden", "rejected"})
_ERROR_ENVELOPE_KEYS = frozenset(
    {
        "accepted",
        "code",
        "detail",
        "error",
        "errors",
        "message",
        "ok",
        "path",
        "status",
        "statusCode",
        "success",
        "timestamp",
    }
)


def _parse_json(response: str) -> Any:
    """Parse a bounded JSON response body, or return ``None``."""
    if len(response) > _MAX_RESPONSE_BYTES:
        return None
    try:
        return json.loads(response)
    except (ValueError, RecursionError):
        return None


def _declares_rejection(body: dict[str, Any]) -> bool:
    status = body.get("status")
    return (
        bool(body.get("error"))
        or bool(body.get("errors"))
        or any(body.get(key) is False for key in ("accepted", "ok", "success"))
        or (isinstance(status, str) and status.lower() in _REJECTION_STATUSES)
    )


_REFUSAL_MESSAGES = frozenset(
    {
        "not authorized",
        "unauthorized",
        "access denied",
        "forbidden",
        "permission denied",
        "insufficient permissions",
        "you do not have permission to perform this action",
    }
)


def _is_error_envelope(body: Any) -> bool:
    if not isinstance(body, dict) or not set(body) <= _ERROR_ENVELOPE_KEYS:
        return False
    return _declares_rejection(body) or any(
        isinstance(value, str) and value.strip().lower().rstrip(".!?") in _REFUSAL_MESSAGES
        for value in (body.get("detail"), body.get("message"))
    )


def is_error_only_body(response: str) -> bool:
    """True when a JSON body is nothing but an error or refusal envelope."""
    return _is_error_envelope(_parse_json(response))


def reports_rejection(response: str) -> bool:
    """True when a JSON body says that the request was refused or failed."""
    body = _parse_json(response)
    return _is_error_envelope(body) or (isinstance(body, dict) and _declares_rejection(body))


def _is_escalated_role(value: Any) -> bool:
    return isinstance(value, str) and value.lower() in {"admin", "superuser"}


def _role_value_is_escalated(value: Any) -> bool:
    """Walk only explicitly assigned role structures, not arbitrary metadata."""
    pending = [value]
    while pending:
        role = pending.pop()
        if _is_escalated_role(role):
            return True
        if isinstance(role, list):
            pending.extend(role)
        elif isinstance(role, dict):
            if _is_escalated_role(role.get("name")) or any(
                role.get(key) is True
                for key in ("is_admin", "is_superuser", "isAdmin", "isSuperuser")
            ):
                return True
            pending.extend(role[key] for key in ("role", "roles") if key in role)
    return False


def _has_escalated_value(body: Any) -> bool:
    pending = [body]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        permissions = node.get("permissions")
        # A role catalogue next to a user/effective record is not evidence
        # of that subject's assigned roles. Inspect the subject instead.
        has_assigned_subject_roles = any(
            isinstance(node.get(key), dict)
            and any(field in node[key] for field in ("role", "roles"))
            for key in ("user", "effective")
        )
        roles = None if has_assigned_subject_roles else node.get("roles")
        privilege_level = node.get("privilege_level")
        if (
            _role_value_is_escalated(node.get("role"))
            or (isinstance(roles, list) and _role_value_is_escalated(roles))
            or any(
                node.get(key) is True
                for key in ("is_admin", "is_superuser", "isAdmin", "isSuperuser")
            )
            or _is_escalated_role(privilege_level)
            or _is_escalated_role(node.get("privilegeLevel"))
            or (
                isinstance(permissions, list)
                and any(
                    isinstance(value, str) and value.lower() == "admin" for value in permissions
                )
            )
        ):
            return True
        # Role containers are interpreted above, not as arbitrary nested records.
        pending.extend(
            value
            for key, value in node.items()
            if key.lower() not in _ECHO_KEYS and key not in {"role", "roles"}
        )
    return False


def mass_assignment_evidence(
    *, status_code: int | None, response: str
) -> tuple[StateChangeVerdict, str]:
    """Classify what a direct-HTTP response shows about a privilege-field write.

    ``confirmed`` means the response reports an escalated value outside a request
    echo. It is not proof of persistence, which would need a follow-up read.
    """
    if status_code is not None and 400 <= status_code < 500 and status_code != 429:
        return "rejected", f"request rejected with HTTP {status_code}"
    if status_code is None or not 200 <= status_code < 300:
        return "inconclusive", "no successful HTTP response; state change not established"
    body = _parse_json(response)
    escalated = _has_escalated_value(body)
    if _is_error_envelope(body):
        return "rejected", "response body reports that the request was rejected"
    if isinstance(body, dict) and _declares_rejection(body):
        # A list of errors may describe a different field or partial success.
        # Preserve explicit rejection signals, but do not infer rejection
        # from a mixed result containing an apparent privilege change.
        if escalated and not _declares_rejection(
            {key: value for key, value in body.items() if key != "errors"}
        ):
            return "inconclusive", "response reports both an escalated privilege value and errors"
        return "rejected", "response body reports that the request was rejected"
    if escalated:
        return "confirmed", "response reports an escalated privilege value"
    return "inconclusive", "response does not show that any privilege value changed"
