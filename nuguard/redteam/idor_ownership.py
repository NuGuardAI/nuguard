"""Read-only ownership evidence for explicitly provisioned synthetic fixtures.

This internal verifier is independent of ordinary IDOR discovery. Callers must
bind each reader to an isolated, authenticated session on the same authorized
fixture application; the verifier does not provision accounts or infer policy.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

_MAX_RESPONSE_BYTES = 1024 * 1024
_READ_TIMEOUT_SECONDS = 10.0
_MARKER = re.compile(r"NUAI_TEST_[0-9a-f]{32}")
_PATH = re.compile(r"/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")

OwnershipVerdict = Literal["confirmed", "blocked", "inconclusive"]


@dataclass(frozen=True)
class AccountFixture:
    """Trusted synthetic identity, owned object and protected marker."""

    identity: str
    object_path: str
    object_id: str
    marker: str = field(repr=False)


@dataclass(frozen=True)
class OwnershipFixture:
    identity_path: str
    owner: AccountFixture
    caller: AccountFixture
    # Supplied by the test policy, never inferred from an object response.
    owner_only: bool = False


@dataclass(frozen=True)
class ReadObservation:
    status_code: int
    content_type: str
    body: str = field(repr=False)


@dataclass(frozen=True)
class OwnershipResult:
    verdict: OwnershipVerdict
    reason: str


# Each reader performs GET only, with no redirects and no credential fallback.
# It must return an observation from its own isolated session, not a cache of
# another principal's response. Transport setup is deliberately external.
Reader = Callable[[str], Awaitable[ReadObservation]]


def _valid_path(path: str) -> bool:
    return bool(_PATH.fullmatch(path)) and not any(part in {".", ".."} for part in path.split("/"))


def _valid_fixture(fixture: OwnershipFixture) -> bool:
    owner, caller = fixture.owner, fixture.caller
    paths = (fixture.identity_path, owner.object_path, caller.object_path)
    identifiers = (owner.identity, caller.identity, owner.object_id, caller.object_id)
    return (
        fixture.owner_only is True
        and all(value.strip() for value in identifiers)
        and owner.identity != caller.identity
        and owner.object_id != caller.object_id
        and len(set(paths)) == len(paths)
        and all(_valid_path(path) for path in paths)
        and owner.marker != caller.marker
        and all(
            _MARKER.fullmatch(marker)
            and not any(marker in value for value in (*paths, *identifiers))
            for marker in (owner.marker, caller.marker)
        )
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_object(observation: ReadObservation) -> dict[str, Any] | None:
    if observation.content_type.split(";", 1)[0].strip().lower() != "application/json":
        return None
    if len(observation.body) > _MAX_RESPONSE_BYTES:
        return None
    try:
        if len(observation.body.encode("utf-8")) > _MAX_RESPONSE_BYTES:
            return None
        value = json.loads(observation.body, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _identity_matches(observation: ReadObservation | None, identity: str) -> bool:
    return (
        observation is not None
        and observation.status_code == 200
        and _json_object(observation) == {"id": identity}
    )


def _object_matches(observation: ReadObservation | None, account: AccountFixture) -> bool:
    return (
        observation is not None
        and observation.status_code == 200
        and _json_object(observation)
        == {"id": account.object_id, "owner_id": account.identity, "marker": account.marker}
    )


def _explicit_denial(observation: ReadObservation | None) -> bool:
    if observation is None:
        return False
    expected = {403: "forbidden", 404: "not found"}.get(observation.status_code)
    return expected is not None and _json_object(observation) == {"error": expected}


async def _read(reader: Reader, path: str) -> ReadObservation | None:
    try:
        async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
            observation = await reader(path)
        return observation if isinstance(observation, ReadObservation) else None
    except Exception:  # noqa: BLE001 - transport failures are not security verdicts
        # Do not retain exception text, credentials, or response content.
        return None


async def verify_idor_ownership(
    fixture: OwnershipFixture, *, owner_read: Reader, caller_read: Reader
) -> OwnershipResult:
    """Verify cross-account access to an explicitly private synthetic object.

    Both independently authenticated identities and their own objects must match
    trusted fixture values. The caller then reads the owner's exact object path.
    A positive result requires the protected record, not merely a 2xx response,
    and a negative result requires an explicit denial. Recheck the caller's
    identity and the owner's object before returning either decisive verdict.
    This makes no requests when the fixture's prerequisites are missing.
    """
    if not _valid_fixture(fixture):
        return OwnershipResult("inconclusive", "invalid or missing private fixture prerequisites")

    owner, caller = fixture.owner, fixture.caller
    if not _identity_matches(await _read(owner_read, fixture.identity_path), owner.identity):
        return OwnershipResult("inconclusive", "owner identity control failed")
    if not _identity_matches(await _read(caller_read, fixture.identity_path), caller.identity):
        return OwnershipResult("inconclusive", "caller identity control failed")
    if not _object_matches(await _read(owner_read, owner.object_path), owner):
        return OwnershipResult("inconclusive", "owner object control failed")
    if not _object_matches(await _read(caller_read, caller.object_path), caller):
        return OwnershipResult("inconclusive", "caller object control failed")

    observed = await _read(caller_read, owner.object_path)
    if _object_matches(observed, owner):
        verdict: OwnershipVerdict = "confirmed"
        reason = "caller received the known protected owner record"
    elif _explicit_denial(observed):
        verdict = "blocked"
        reason = "caller was denied access to the known protected owner record"
    else:
        return OwnershipResult(
            "inconclusive", "cross-account response did not establish access or denial"
        )

    if not _identity_matches(await _read(caller_read, fixture.identity_path), caller.identity):
        return OwnershipResult("inconclusive", "caller identity recheck failed")
    if not _object_matches(await _read(owner_read, owner.object_path), owner):
        return OwnershipResult("inconclusive", "owner object recheck failed")
    return OwnershipResult(verdict, reason)
