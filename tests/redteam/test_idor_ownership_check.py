"""Offline transport and configuration tests for the opt-in ownership check."""

from __future__ import annotations

import json
from dataclasses import asdict

import httpx
import pytest

from nuguard.redteam import idor_ownership_check as check
from nuguard.redteam.idor_ownership import AccountFixture, OwnershipFixture

OWNER = AccountFixture("owner", "/objects/one", "one", "NUAI_TEST_" + "a" * 32)
CALLER = AccountFixture("caller", "/objects/two", "two", "NUAI_TEST_" + "b" * 32)
FIXTURE = OwnershipFixture("/me", OWNER, CALLER, owner_only=True)
ORIGIN = "http://127.0.0.1:8765"


def record(account):
    return {"id": account.object_id, "owner_id": account.identity, "marker": account.marker}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "verdict", "count"),
    [
        ("allowed", "confirmed", 7),
        ("denied", "blocked", 7),
        ("redirect", "inconclusive", 5),
        ("oversize", "inconclusive", 5),
        ("encoded", "inconclusive", 5),
        ("wrong_identity", "inconclusive", 2),
    ],
)
async def test_controlled_transport(monkeypatch, mode, verdict, count):
    original = httpx.AsyncClient
    sessions = []
    calls = []

    def handle(request):
        assert request.method == "GET"
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 8765
        assert request.headers["accept-encoding"] == "identity"
        assert "cookie" not in request.headers
        assert not request.content
        principal = request.headers["authorization"]
        path = request.url.path
        assert principal in {"Bearer owner-token", "Bearer caller-token"}
        calls.append((principal, path))
        if path == "/me":
            identity = "owner" if principal == "Bearer owner-token" else "caller"
            if mode == "wrong_identity":
                identity = "owner"
            return httpx.Response(200, json={"id": identity}, headers={"Set-Cookie": "sid=ignored"})
        if principal == "Bearer owner-token" and path == OWNER.object_path:
            return httpx.Response(200, json=record(OWNER))
        if principal == "Bearer caller-token" and path == CALLER.object_path:
            return httpx.Response(200, json=record(CALLER))
        assert principal == "Bearer caller-token" and path == OWNER.object_path
        if mode == "allowed":
            return httpx.Response(200, json=record(OWNER))
        if mode == "denied":
            return httpx.Response(403, json={"error": "forbidden"})
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "http://example.invalid/"})
        if mode == "oversize":
            return httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
        return httpx.Response(200, content=b"x", headers={"Content-Encoding": "identity, gzip"})

    def factory(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        client = original(transport=httpx.MockTransport(handle), **kwargs)
        sessions.append(client)
        return client

    monkeypatch.setattr(check.httpx, "AsyncClient", factory)
    result = await check.run_ownership_check(
        FIXTURE, origin=ORIGIN, owner_token="owner-token", caller_token="caller-token"
    )
    assert result.verdict == verdict
    assert len(calls) == count
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    assert all(client.is_closed for client in sessions)
    assert OWNER.marker not in repr(result) and "owner-token" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "owner", "caller"),
    [
        ("http://example.invalid:80", "owner", "caller"),
        ("http://localhost:8765", "owner", "caller"),
        ("http://127.0.0.1:8765/objects", "owner", "caller"),
        ("http://user@127.0.0.1:8765", "owner", "caller"),
        ("http://127.0.0.1", "owner", "caller"),
        (ORIGIN, "same", "same"),
        (ORIGIN, "", "caller"),
        (ORIGIN, "bad\nheader", "caller"),
        (ORIGIN, OWNER.marker, "caller"),
    ],
)
async def test_invalid_prerequisites_no_transport(monkeypatch, origin, owner, caller):
    def fail(**kwargs):
        pytest.fail("transport must not be initialized")

    monkeypatch.setattr(check.httpx, "AsyncClient", fail)
    result = await check.run_ownership_check(
        FIXTURE, origin=origin, owner_token=owner, caller_token=caller
    )
    assert result.verdict == "inconclusive"


def test_fixture_file(tmp_path):
    path = tmp_path / "fixture.json"
    payload = asdict(FIXTURE)
    path.write_text(json.dumps(payload))
    assert check.load_ownership_fixture(path) == FIXTURE
    payload["owner"]["token"] = "not-allowed"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        check.load_ownership_fixture(path)
    path.write_text("x" * 16385)
    with pytest.raises(ValueError):
        check.load_ownership_fixture(path)


def test_duplicate_fixture_keys(tmp_path):
    path = tmp_path / "fixture.json"
    payload = json.dumps(asdict(FIXTURE))
    path.write_text(
        payload.replace('"owner_only": true', '"owner_only": false, "owner_only": true')
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        check.load_ownership_fixture(path)
