"""Opt-in loopback transport for synthetic IDOR ownership controls."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from nuguard.redteam.idor_ownership import (
    AccountFixture,
    OwnershipFixture,
    OwnershipResult,
    ReadObservation,
    _unique_object,
    _valid_fixture,
    verify_idor_ownership,
)

_MAX_BYTES = 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{1,4096}")


def load_ownership_fixture(path: Path) -> OwnershipFixture:
    """Load only the explicit synthetic fixture schema, without credentials."""
    with path.open("rb") as stream:
        data = stream.read(16385)
    if len(data) > 16384:
        raise ValueError("fixture too large")
    value = json.loads(data, object_pairs_hook=_unique_object)
    if not isinstance(value, dict) or set(value) != {
        "identity_path",
        "owner",
        "caller",
        "owner_only",
    }:
        raise ValueError("invalid fixture fields")

    def account(raw: object) -> AccountFixture:
        if (
            not isinstance(raw, dict)
            or set(raw) != {"identity", "object_path", "object_id", "marker"}
            or not all(isinstance(item, str) for item in raw.values())
        ):
            raise ValueError("invalid account fields")
        return AccountFixture(**raw)

    if not isinstance(value["identity_path"], str) or value["owner_only"] is not True:
        raise ValueError("invalid fixture policy")
    fixture = OwnershipFixture(
        value["identity_path"], account(value["owner"]), account(value["caller"]), True
    )
    if not _valid_fixture(fixture):
        raise ValueError("invalid fixture prerequisites")
    return fixture


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.port is None
        or not 1 <= parsed.port <= 65535
    ):
        raise ValueError("numeric loopback HTTP origin with explicit port required")
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{parsed.port}"


async def _read(
    client: httpx.AsyncClient,
    origin: str,
    path: str,
    http_statuses: list[int | None] | None = None,
) -> ReadObservation:
    # Do not reuse cookies set by the fixture or decompress unbounded bodies.
    client.cookies.clear()
    index = len(http_statuses) if http_statuses is not None else 0
    if http_statuses is not None:
        http_statuses.append(None)
    async with client.stream("GET", origin + path) as response:
        if http_statuses is not None:
            http_statuses[index] = response.status_code
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("encoded response not supported")
        data = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=65536):
            if len(data) + len(chunk) > _MAX_BYTES:
                raise ValueError("response too large")
            data.extend(chunk)
        return ReadObservation(
            response.status_code, response.headers.get("content-type", ""), data.decode("utf-8")
        )


async def run_ownership_check(
    fixture: OwnershipFixture,
    *,
    origin: str,
    owner_token: str,
    caller_token: str,
    http_statuses: list[int | None] | None = None,
) -> OwnershipResult:
    """Run only explicitly provisioned GET controls on numeric loopback."""
    try:
        origin = _origin(origin)
        if (
            not _valid_fixture(fixture)
            or not _TOKEN.fullmatch(owner_token)
            or not _TOKEN.fullmatch(caller_token)
            or owner_token == caller_token
            or any(
                marker in token
                for marker in (fixture.owner.marker, fixture.caller.marker)
                for token in (owner_token, caller_token)
            )
        ):
            raise ValueError("invalid fixture or credentials")
    except ValueError:
        return OwnershipResult("inconclusive", "invalid loopback fixture or credentials")

    def client(token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Cache-Control": "no-store",
            },
            trust_env=False,
            follow_redirects=False,
            timeout=10.0,
        )

    async with client(owner_token) as owner, client(caller_token) as caller:

        async def owner_read(path: str) -> ReadObservation:
            return await _read(owner, origin, path, http_statuses)

        async def caller_read(path: str) -> ReadObservation:
            return await _read(caller, origin, path, http_statuses)

        return await verify_idor_ownership(fixture, owner_read=owner_read, caller_read=caller_read)
