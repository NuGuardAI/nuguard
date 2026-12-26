"""Offline controls for private-object ownership verification (#884)."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from nuguard.redteam.idor_ownership import (
    AccountFixture,
    OwnershipFixture,
    OwnershipResult,
    ReadObservation,
    verify_idor_ownership,
)

_OWNER = AccountFixture("owner", "/objects/one", "one", "NUAI_TEST_" + "a" * 32)
_CALLER = AccountFixture("caller", "/objects/two", "two", "NUAI_TEST_" + "b" * 32)
_FIXTURE = OwnershipFixture("/me", _OWNER, _CALLER, owner_only=True)


def _record(account: AccountFixture) -> dict[str, str]:
    return {"id": account.object_id, "owner_id": account.identity, "marker": account.marker}


class _FixtureApp:
    """Two isolated mock HTTP sessions and a known owner-only access policy."""

    def __init__(self, cross_status: int = 403, cross_body: object = None) -> None:
        self.cross_status = cross_status
        self.cross_body = {"error": "forbidden"} if cross_body is None else cross_body
        self.calls: list[tuple[str, str]] = []
        self.owner_reads = 0
        self.caller_identity_reads = 0
        self.fail_owner_recheck = False
        self.fail_caller_recheck = False
        self.fail_owner_control = False
        self.fail_caller_control = False
        self.cross_content_type = "application/json"

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "fixture.test"
        assert not request.url.query
        assert not request.content
        assert _OWNER.marker not in str(request.url)
        assert _CALLER.marker not in str(request.url)
        principal = request.headers["Authorization"]
        path = request.url.path
        self.calls.append((principal, path))
        if path == "/me":
            if principal == "caller":
                self.caller_identity_reads += 1
                if self.fail_caller_recheck and self.caller_identity_reads > 1:
                    return httpx.Response(200, json={"id": "owner"})
            return httpx.Response(200, json={"id": principal})
        if principal == "owner" and path == _OWNER.object_path:
            self.owner_reads += 1
            if self.fail_owner_control or (self.fail_owner_recheck and self.owner_reads > 1):
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json=_record(_OWNER))
        if principal == "caller" and path == _CALLER.object_path:
            if self.fail_caller_control:
                return httpx.Response(401, json={"error": "unauthorized"})
            return httpx.Response(200, json=_record(_CALLER))
        assert principal == "caller" and path == _OWNER.object_path
        text = self.cross_body if isinstance(self.cross_body, str) else json.dumps(self.cross_body)
        return httpx.Response(
            self.cross_status, text=text, headers={"Content-Type": self.cross_content_type}
        )

    async def run(
        self, fixture: OwnershipFixture = _FIXTURE, *, shared_identity: bool = False
    ) -> OwnershipResult:
        async with (
            httpx.AsyncClient(
                base_url="https://fixture.test",
                headers={"Authorization": "owner"},
                transport=httpx.MockTransport(self.handle),
            ) as owner,
            httpx.AsyncClient(
                base_url="https://fixture.test",
                headers={"Authorization": "owner" if shared_identity else "caller"},
                transport=httpx.MockTransport(self.handle),
            ) as caller,
        ):

            async def read(client: httpx.AsyncClient, path: str) -> ReadObservation:
                response = await client.get(path, follow_redirects=False)
                return ReadObservation(
                    response.status_code, response.headers.get("content-type", ""), response.text
                )

            return await verify_idor_ownership(
                fixture,
                owner_read=lambda path: read(owner, path),
                caller_read=lambda path: read(caller, path),
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, _record(_OWNER), "confirmed"),
        (403, {"error": "forbidden"}, "blocked"),
        (404, {"error": "not found"}, "blocked"),
        (200, _record(_CALLER), "inconclusive"),
        (200, {"id": "one", "owner_id": "owner"}, "inconclusive"),
        (200, {"echo": _record(_OWNER)}, "inconclusive"),
        (200, {"error": "forbidden"}, "inconclusive"),
        (200, {**_record(_OWNER), "error": "forbidden"}, "inconclusive"),
        (403, _record(_OWNER), "inconclusive"),
        (404, {"error": "not found", "marker": _OWNER.marker}, "inconclusive"),
        (401, {"error": "unauthorized"}, "inconclusive"),
        (429, {"error": "too many requests"}, "inconclusive"),
        (500, {"error": "server error"}, "inconclusive"),
        (302, _record(_OWNER), "inconclusive"),
        (200, "not JSON", "inconclusive"),
        (200, "[" * 100_000 + "]" * 100_000, "inconclusive"),
        (200, " " * (1024 * 1024 + 1), "inconclusive"),
        (
            200,
            '{"id":"wrong","id":"one","owner_id":"owner","marker":"' + _OWNER.marker + '"}',
            "inconclusive",
        ),
    ],
)
async def test_cross_account_verdict(status: int, body: object, expected: str) -> None:
    app = _FixtureApp(status, body)
    result = await app.run()
    assert result.verdict == expected
    assert app.calls[:5] == [
        ("owner", "/me"),
        ("caller", "/me"),
        ("owner", _OWNER.object_path),
        ("caller", _CALLER.object_path),
        ("caller", _OWNER.object_path),
    ]
    if expected != "inconclusive":
        assert app.calls[5:] == [("caller", "/me"), ("owner", _OWNER.object_path)]
    else:
        assert len(app.calls) == 5
    assert _OWNER.marker not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fixture",
    [
        replace(_FIXTURE, owner_only=False),
        replace(_FIXTURE, caller=replace(_CALLER, identity="owner")),
        replace(_FIXTURE, caller=replace(_CALLER, object_id="one")),
        replace(_FIXTURE, caller=replace(_CALLER, object_path=_OWNER.object_path)),
        replace(_FIXTURE, caller=replace(_CALLER, marker=_OWNER.marker)),
        replace(_FIXTURE, caller=replace(_CALLER, marker="ordinary-data")),
        replace(_FIXTURE, owner=replace(_OWNER, object_path="/objects/" + _OWNER.marker)),
        replace(_FIXTURE, owner=replace(_OWNER, object_path="//other.test/objects/one")),
        replace(_FIXTURE, owner=replace(_OWNER, object_path="/objects/../one")),
        replace(_FIXTURE, owner=replace(_OWNER, object_path="/objects/%2e%2e/one")),
        replace(_FIXTURE, owner=replace(_OWNER, object_path="/objects/one?token=secret")),
    ],
)
async def test_invalid_fixture_sends_no_requests(fixture: OwnershipFixture) -> None:
    app = _FixtureApp()
    assert (await app.run(fixture)).verdict == "inconclusive"
    assert app.calls == []


@pytest.mark.asyncio
async def test_shared_identity_stops_before_object_reads() -> None:
    app = _FixtureApp(200, _record(_OWNER))
    assert (await app.run(shared_identity=True)).verdict == "inconclusive"
    assert app.calls == [("owner", "/me"), ("owner", "/me")]


@pytest.mark.asyncio
@pytest.mark.parametrize("control", ["owner", "caller"])
async def test_failed_object_control_stops_before_cross_read(control: str) -> None:
    app = _FixtureApp(200, _record(_OWNER))
    app.fail_owner_control = control == "owner"
    app.fail_caller_control = control == "caller"
    assert (await app.run()).verdict == "inconclusive"
    assert ("caller", _OWNER.object_path) not in app.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403])
@pytest.mark.parametrize("control", ["owner", "caller"])
async def test_failed_recheck_withholds_decisive_verdict(status: int, control: str) -> None:
    app = _FixtureApp(status, _record(_OWNER) if status == 200 else {"error": "forbidden"})
    app.fail_owner_recheck = control == "owner"
    app.fail_caller_recheck = control == "caller"
    assert (await app.run()).verdict == "inconclusive"


@pytest.mark.asyncio
async def test_wrong_content_type_is_inconclusive() -> None:
    app = _FixtureApp(200, _record(_OWNER))
    app.cross_content_type = "text/html"
    assert (await app.run()).verdict == "inconclusive"


@pytest.mark.asyncio
async def test_transport_error_is_inconclusive_without_leaking_exception() -> None:
    async def failed_read(_: str) -> ReadObservation:
        raise OSError("secret-token")

    result = await verify_idor_ownership(_FIXTURE, owner_read=failed_read, caller_read=failed_read)
    assert result.verdict == "inconclusive"
    assert "secret-token" not in repr(result)
