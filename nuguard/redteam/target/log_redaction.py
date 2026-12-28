"""Make target request and response data safe to write to logs.

Three shapes are handled: request/response bodies (:func:`loggable_body`,
:func:`loggable_text`), URLs (:func:`loggable_url`) and free-text diagnostics
such as exception messages (:func:`loggable_error`).

Limits: a secret under a key that does not look credential-like, in a value
with no recognisable secret shape, is not detected. These helpers only affect
what is logged; the data sent to and returned by the target is unchanged.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from nuguard.sbom.redaction import REDACTED, redact_secrets

MAX_LOGGED_BODY_CHARS = 2000

# Unambiguous fragments, matched anywhere in the key with separators removed.
# ``token`` excludes "tokens" (usage counts) and "tokenizer".
_SENSITIVE_FRAGMENT_RE = re.compile(
    r"password|passwd|passphrase|secret|token(?!s|iz)|apikey|accesskey|privatekey"
    r"|authori[sz]ation|cookie|credential|csrf|xsrf|sessionid|sessid"
)
# Short names that must be a whole word of the key, so "author" or "inside" pass.
_SENSITIVE_WORDS = frozenset({"auth", "bearer", "jwt", "pwd", "session", "sid"})
_KEY_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"<>)\]]+")


def _is_sensitive(key: str, value: Any) -> bool:
    """True when *value*, stored under *key*, must be masked."""
    if value is None or isinstance(value, bool) or value == "":
        return False
    words = [w.lower() for w in _KEY_WORD_RE.findall(key)]
    joined = "".join(words)
    if _SENSITIVE_FRAGMENT_RE.search(joined) or _SENSITIVE_WORDS.intersection(words):
        return True
    # "tokens" holds secrets when it is text, and usage counts when numeric.
    return "tokens" in joined and not isinstance(value, (int, float, dict))


def _redact(value: Any) -> Any:
    """Copy of *value* with secrets masked; the input is not modified."""
    if isinstance(value, dict):
        return {
            k: REDACTED if _is_sensitive(str(k), v) else _redact(v) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


def _redact_string(text: str) -> str:
    """Mask secrets in a string, including a JSON document held in a string."""
    if text.lstrip().startswith(("{", "[")):
        try:
            return json.dumps(_redact(json.loads(text)))
        except (ValueError, RecursionError):
            pass
    return redact_secrets(text)


def _truncate(text: str) -> str:
    if len(text) <= MAX_LOGGED_BODY_CHARS:
        return text
    return f"{text[:MAX_LOGGED_BODY_CHARS]}... [truncated, {len(text)} chars]"


def loggable_body(body: Any) -> str:
    """Serialise a request body for logging with credentials masked."""
    return json.dumps(_redact(body), default=str)


def loggable_text(text: str) -> str:
    """A response body for logging: credentials masked, then truncated."""
    # str(): logging must never fail a request, whatever it is handed.
    return _truncate(_redact_string(str(text)))


def loggable_url(url: object) -> str:
    """*url* (absolute or relative) without userinfo, fragment or query values."""
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return REDACTED
    query = "&".join(
        f"{key}={REDACTED}" for key, _ in parse_qsl(parts.query, keep_blank_values=True)
    )
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def loggable_error(message: object) -> str:
    """A diagnostic message with embedded URLs and credentials masked."""
    text = _URL_IN_TEXT_RE.sub(lambda m: loggable_url(m.group(0)), str(message))
    return _truncate(redact_secrets(text))
