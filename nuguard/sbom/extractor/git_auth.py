"""Repository tokens for ``git``, without putting them in the clone URL.

A token reaches git only through an ephemeral credential helper that reads it
from the git child process's environment (``NUGUARD_GIT_TOKEN``). It never
appears in argv, the clone URL, ``.git/config``, logs or exception text.

The helper is scoped to the clone URL's scheme, host and port, and git is told
not to follow HTTP redirects, so the token is never offered to another host.

Without a token nothing changes: git runs with the caller's environment and
configuration, exactly as before.
"""

from __future__ import annotations

import os
from urllib.parse import unquote, urlsplit, urlunsplit

from nuguard.common.logging import get_logger

_log = get_logger(__name__)

TOKEN_ENV = "NUGUARD_GIT_TOKEN"
USERNAME_ENV = "NUGUARD_GIT_USERNAME"

# Runs under `sh`. It prints values from the environment, so neither the token
# nor the username is part of any command line. GitHub accepts any username
# with a token; ``x-access-token`` is what GitHub Apps use. ``printf`` is used
# because ``echo`` would expand backslashes in a value.
_CREDENTIAL_HELPER = (
    "!f() { "
    f'printf "username=%s\\n" "${{{USERNAME_ENV}:-x-access-token}}"; '
    f'printf "password=%s\\n" "${TOKEN_ENV}"; '
    "}; f"
)

# A ``user@`` prefix that names the SSH-style user rather than a credential.
_NON_SECRET_USERNAMES = frozenset({"git"})


def _netloc(parts) -> str:  # type: ignore[no-untyped-def]
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return f"{host}:{parts.port}" if parts.port else host


def split_url_credentials(url: str) -> tuple[str, str | None, str | None]:
    """Return ``(url_without_credentials, username, token)`` for an http(s) URL.

    ``https://<token>@host/...`` gives ``(…, None, token)``;
    ``https://<user>:<token>@host/...`` gives ``(…, user, token)``. A URL with
    no credentials, a bare ``git@`` user, or a non-http(s) scheme is returned
    unchanged with ``(None, None)``.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return url, None, None
    username, password = parts.username, parts.password
    if password:
        user = unquote(username) if username else None
        token = unquote(password)
    elif username and username not in _NON_SECRET_USERNAMES:
        user, token = None, unquote(username)
    else:
        return url, None, None
    clean = urlunsplit(parts._replace(netloc=_netloc(parts)))
    return clean, user, token


def credential_scope(url: str) -> str:
    """``scheme://host[:port]`` of *url*: the only place the helper answers."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{_netloc(parts)}"


def usable_token(url: str, token: str | None, username: str | None = None) -> str | None:
    """The token git can use for *url*, or ``None`` when it cannot use one.

    Only http(s) clones read the credential helper, so for any other URL the
    token is left out of git's environment and a warning is logged.

    Raises:
        ValueError: the token or username contains a newline or NUL, which
            would corrupt git's line-based credential protocol.
    """
    if not token:
        return None
    if any(c in value for value in (token, username or "") for c in "\r\n\0"):
        raise ValueError("repository credentials must not contain newline or NUL characters")
    if urlsplit(url).scheme not in ("http", "https"):
        _log.warning("repository token ignored: it is only used for http(s) clone URLs")
        return None
    return token


def git_auth_args(url: str, token: str | None) -> list[str]:
    """``git -c`` options that hand *token* to git for *url*'s host only.

    Empty when there is no token, so unauthenticated clones are unchanged.
    """
    if not token:
        return []
    return [
        # An empty value resets every inherited helper (keychain, GCM, store),
        # so only ours can answer, and only for this scheme, host and port.
        "-c",
        "credential.helper=",
        "-c",
        f"credential.{credential_scope(url)}.helper={_CREDENTIAL_HELPER}",
        "-c",
        "core.askPass=",
        # A redirect to another host must not receive the token, and an
        # unscoped helper is never consulted, so do not follow redirects at all.
        "-c",
        "http.followRedirects=false",
    ]


def git_auth_env(token: str | None, username: str | None = None) -> dict[str, str] | None:
    """Environment for a git child process, or ``None`` to inherit unchanged."""
    if not token:
        return None
    env = dict(os.environ)
    env.pop(USERNAME_ENV, None)
    env.update({TOKEN_ENV: token, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
    if username:
        env[USERNAME_ENV] = username
    return env


def redact_token(text: str, token: str | None) -> str:
    """Replace every occurrence of *token* in *text* with ``***``."""
    return text.replace(token, "***") if token else text
