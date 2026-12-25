"""Credentials never reach the target client's logs."""

from __future__ import annotations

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

SECRET = "hunter2-s3cret"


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
    assert SECRET not in loggable_body({"outer": [{key: SECRET}]})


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
    body = {"cookies": {"sb-abc": SECRET}, "tokens": (SECRET,), "auth": {"user": SECRET}}
    assert SECRET not in loggable_body(body)
    assert body["cookies"] == {"sb-abc": SECRET}  # input not modified


@pytest.mark.parametrize(
    "body",
    [
        f"password={SECRET}&user=alice",
        f"Authorization: Bearer {SECRET}",
        json.dumps({"password": SECRET}),
        [json.dumps({"jwt": SECRET})],
        {"arguments": json.dumps({"session": SECRET})},
        ({"secret": SECRET},),
    ],
)
def test_strings_tuples_and_non_dict_bodies_are_masked(body: object) -> None:
    assert SECRET not in loggable_body(body)


def test_response_text_is_masked_then_truncated() -> None:
    text = json.dumps({"token": SECRET, "reply": "x" * 5000})
    logged = loggable_text(text)
    assert SECRET not in logged
    assert "truncated" in logged
    assert len(logged) < MAX_LOGGED_BODY_CHARS + 100


def test_url_userinfo_and_query_values_are_masked() -> None:
    logged = loggable_url(f"https://u:{SECRET}@host:8443/a?code={SECRET}&q=1#{SECRET}")
    assert logged == "https://host:8443/a?code=<redacted>&q=<redacted>"
    assert loggable_url("/chat") == "/chat"
    error = loggable_error(f"ConnectError: failed (url=http://host/x?token={SECRET})")
    assert SECRET not in error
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
        chat_path=f"/chat?token={SECRET}",
        chat_payload_extras={"password": SECRET},
    )
    request = httpx.Request("POST", f"http://localhost:9999/chat?token={SECRET}")
    response = httpx.Response(
        status, json={"response": "ok", "access_token": SECRET}, request=request
    )
    session = AttackSession(session_id="s1", target_url="http://localhost:9999", chain_id="c1")
    with patch.object(client._client, "post", new_callable=AsyncMock, return_value=response):
        await client.send("hello", session)
    await client.aclose()

    assert "Target HTTP Response" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.asyncio
async def test_transport_error_log_has_no_secret(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client_logs_to(caplog, monkeypatch)
    client = TargetAppClient(base_url="http://localhost:9999")
    error = httpx.ConnectError(f"cannot reach http://localhost:9999/chat?token={SECRET}")
    session = AttackSession(session_id="s1", target_url="http://localhost:9999", chain_id="c1")
    with patch.object(client._client, "post", new_callable=AsyncMock, side_effect=error):
        await client.send("hello", session)
    await client.aclose()

    assert "Target request failed" in caplog.text
    assert SECRET not in caplog.text
