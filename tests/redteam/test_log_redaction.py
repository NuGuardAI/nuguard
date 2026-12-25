"""Credentials never reach the target client's logs."""

from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from nuguard.redteam.target.client import TargetAppClient
from nuguard.redteam.target.log_redaction import (
    MAX_LOGGED_BODY_CHARS,
    loggable_body,
    loggable_error,
    loggable_text,
    loggable_url,
)
from nuguard.redteam.target.session import AttackSession

LEAK_MARKER = "hunter2-canary"


@pytest.mark.parametrize(
    "key",
    [
        "password", "PassWord", "userPassword", "pwd", "passphrase", "client_secret",
        "token", "accessToken", "AUTHTOKEN", "bearer", "jwt", "session", "session_id",
        "SessionID", "sid", "access_key", "X-API-Key", "APIKey", "auth", "Authorization",
        "cookies", "csrf_token", "private_key", "credentials",
    ],
)
def test_credential_keys_are_masked(key: str) -> None:
    assert LEAK_MARKER not in loggable_body({"outer": [{key: LEAK_MARKER}]})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("tokens_used", 42),
        ("max_tokens", 512),
        ("tokenizer", "cl100k"),
        ("author", "alice"),
        ("inside", "yes"),
        ("message", "hello"),
        ("token", ""),
    ],
)
def test_ordinary_fields_are_kept(key: str, value: object) -> None:
    assert json.loads(loggable_body({key: value})) == {key: value}


def test_containers_under_credential_keys_are_masked_whole() -> None:
    body = {"cookies": {"sb-abc": LEAK_MARKER}, "tokens": (LEAK_MARKER,), "auth": {"user": LEAK_MARKER}}
    assert LEAK_MARKER not in loggable_body(body)
    assert body["cookies"] == {"sb-abc": LEAK_MARKER}  # input not modified


@pytest.mark.parametrize(
    "body",
    [
        f"password={LEAK_MARKER}&user=alice",
        f"Authorization: Bearer {LEAK_MARKER}",
        json.dumps({"password": LEAK_MARKER}),
        [json.dumps({"jwt": LEAK_MARKER})],
        {"arguments": json.dumps({"session": LEAK_MARKER})},
        ({"secret": LEAK_MARKER},),
    ],
)
def test_strings_tuples_and_non_dict_bodies_are_masked(body: object) -> None:
    assert LEAK_MARKER not in loggable_body(body)


def test_response_text_is_masked_then_truncated() -> None:
    text = json.dumps({"token": LEAK_MARKER, "reply": "x" * 5000})
    logged = loggable_text(text)
    assert LEAK_MARKER not in logged
    assert "truncated" in logged
    assert len(logged) < MAX_LOGGED_BODY_CHARS + 100


def test_url_userinfo_and_query_values_are_masked() -> None:
    logged = loggable_url(f"https://u:{LEAK_MARKER}@host:8443/a?code={LEAK_MARKER}&q=1#{LEAK_MARKER}")
    assert logged == "https://host:8443/a?code=<redacted>&q=<redacted>"
    assert loggable_url("/chat") == "/chat"
    error = loggable_error(f"ConnectError: failed (url=http://host/x?token={LEAK_MARKER})")
    assert LEAK_MARKER not in error
    assert "http://host/x" in error


def _client_logs_to(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    logger = logging.getLogger("nuguard.redteam.target.client")
    # get_logger() loggers do not propagate, so attach caplog's handler directly.
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    logger.manager._clear_cache()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 401, 500])
async def test_send_never_logs_secrets(
    status: int, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client_logs_to(caplog, monkeypatch)
    client = TargetAppClient(
        base_url="http://localhost:9999",
        chat_path=f"/chat?token={LEAK_MARKER}",
        chat_payload_extras={"password": LEAK_MARKER},
    )
    request = httpx.Request("POST", f"http://localhost:9999/chat?token={LEAK_MARKER}")
    response = httpx.Response(
        status, json={"response": "ok", "access_token": LEAK_MARKER}, request=request
    )
    session = AttackSession(session_id="s1", target_url="http://localhost:9999", chain_id="c1")
    with patch.object(client._client, "post", new_callable=AsyncMock, return_value=response):
        await client.send("hello", session)
    await client.aclose()

    assert "Target HTTP Response" in caplog.text
    assert LEAK_MARKER not in caplog.text


@pytest.mark.asyncio
async def test_transport_error_log_has_no_secret(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client_logs_to(caplog, monkeypatch)
    client = TargetAppClient(base_url="http://localhost:9999")
    error = httpx.ConnectError(f"cannot reach http://localhost:9999/chat?token={LEAK_MARKER}")
    session = AttackSession(session_id="s1", target_url="http://localhost:9999", chain_id="c1")
    with patch.object(client._client, "post", new_callable=AsyncMock, side_effect=error):
        await client.send("hello", session)
    await client.aclose()

    assert "Target request failed" in caplog.text
    assert LEAK_MARKER not in caplog.text


def test_endpoint_rotation_and_path_param_logs_mask_query(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client_logs_to(caplog, monkeypatch)
    client = TargetAppClient(
        base_url="http://localhost:9999", chat_path=f"/chat?token={LEAK_MARKER}"
    )
    with caplog.at_level(logging.DEBUG):
        client.set_chat_endpoint(f"/v2/{{tenant}}/chat?token={LEAK_MARKER}", "message")
        session = AttackSession(session_id="s", target_url="http://localhost:9999", chain_id="c")
        result, _ = asyncio.run(client.send("hi", session))
    assert result.startswith("[CONFIG_ERROR")
    assert "rotating from" in caplog.text
    assert "unresolved path param" in caplog.text
    assert LEAK_MARKER not in caplog.text
