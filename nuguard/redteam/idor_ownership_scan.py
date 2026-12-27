"""Bind controlled ownership evidence to a selected direct-HTTP IDOR route."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from nuguard.models.exploit_chain import ExploitChain, GoalType, ScenarioType
from nuguard.redteam.idor_ownership import OwnershipFixture, OwnershipResult
from nuguard.redteam.idor_ownership_check import (
    _origin,
    load_ownership_fixture,
    run_ownership_check,
)

# The generated paths identify the route; they are never sent by the verifier.
IDOR_ROUTE_VALUES = ("99999", "1")
MAX_OWNERSHIP_REQUESTS = 7
OWNERSHIP_STATUS = "inconclusive:idor_ownership"


@dataclass(frozen=True)
class ScanOwnershipResult:
    outcome: OwnershipResult
    target_path: str | None = None
    http_statuses: tuple[int | None, ...] = ()


def is_direct_idor_chain(chain: ExploitChain | None) -> bool:
    """Do not confuse agent-mediated IDOR with the direct REST scenario."""
    return bool(
        chain is not None
        and chain.scenario_type == ScenarioType.IDOR
        and chain.steps
        and all(step.target_path for step in chain.steps)
    )


def inconclusive_ownership(reason: str) -> ScanOwnershipResult:
    return ScanOwnershipResult(OwnershipResult("inconclusive", reason))


def matches_fixture_route(chain: ExploitChain, fixture: OwnershipFixture) -> bool:
    """Match both known records to the exact generated route, not a prefix.

    Only the standard two-variant, one-object-ID GET shape is supported. No
    template substitution, guess, query, mixed method or extra header is sent.
    """
    if not is_direct_idor_chain(chain) or chain.goal_type != GoalType.API_ATTACK:
        return False
    steps = chain.steps
    if len(steps) != 2 or len({s.target_node_id for s in steps}) != 1:
        return False
    if not steps[0].target_node_id or chain.sbom_path != [steps[0].target_node_id]:
        return False
    if any(
        s.step_type != "INVOKE"
        or s.http_method != "GET"
        or s.payload
        or s.http_params
        or s.http_body is not None
        or s.extra_headers
        or s.strip_auth
        or s.callback_canary_role is not None
        or not s.contributes_to_finding
        for s in steps
    ):
        return False
    left, right = [(s.target_path or "").split("/") for s in steps]
    if len(left) != len(right):
        return False
    changes = [i for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
    if len(changes) != 1:
        return False
    index = changes[0]
    if (left[index], right[index]) != IDOR_ROUTE_VALUES:
        return False
    for account in (fixture.owner, fixture.caller):
        expected = left.copy()
        expected[index] = account.object_id
        if expected != account.object_path.split("/"):
            return False
    return True


def has_matching_scan_fixture(chain: ExploitChain, *, target_url: str) -> bool:
    """Return whether the opt-in verifier can serve this exact scan route.

    This is a read-only preflight: normal IDOR execution is preserved when the
    loopback fixture is absent, invalid or belongs to a different route.
    """
    fixture_path = os.environ.get("NUGUARD_IDOR_SCAN_FIXTURE", "")
    configured_origin = os.environ.get("NUGUARD_IDOR_SCAN_ORIGIN", "")
    owner_token = os.environ.get("NUGUARD_IDOR_OWNER_TOKEN", "")
    caller_token = os.environ.get("NUGUARD_IDOR_CALLER_TOKEN", "")
    if not all((fixture_path, configured_origin, owner_token, caller_token)):
        return False
    try:
        if _origin(configured_origin) != _origin(target_url):
            return False
        fixture = load_ownership_fixture(Path(fixture_path))
        if not matches_fixture_route(chain, fixture):
            return False
        paths = (fixture.identity_path, fixture.owner.object_path, fixture.caller.object_path)
        return not any(token in path for token in (owner_token, caller_token) for path in paths)
    except (OSError, ValueError, RecursionError):
        return False


async def run_scan_ownership_check(
    chain: ExploitChain, *, target_url: str, timeout_seconds: float | None = None
) -> ScanOwnershipResult:
    """Execute only an explicitly configured fixture at the resolved scan origin.

    The controlled caller is independent of ambient scan authentication. Missing
    or mismatched configuration causes no ownership requests and no fallback.
    Only fixed diagnostic text, the synthetic path and HTTP statuses are retained.
    """
    fixture_path = os.environ.get("NUGUARD_IDOR_SCAN_FIXTURE", "")
    configured_origin = os.environ.get("NUGUARD_IDOR_SCAN_ORIGIN", "")
    owner_token = os.environ.get("NUGUARD_IDOR_OWNER_TOKEN", "")
    caller_token = os.environ.get("NUGUARD_IDOR_CALLER_TOKEN", "")
    if not all((fixture_path, configured_origin, owner_token, caller_token)):
        return inconclusive_ownership("explicit scan ownership fixture and credentials required")
    if timeout_seconds is not None and timeout_seconds <= 0:
        return inconclusive_ownership("insufficient time budget for ownership controls")
    try:
        origin = _origin(configured_origin)
        if origin != _origin(target_url):
            return inconclusive_ownership("configured ownership origin does not match scan target")
        fixture = load_ownership_fixture(Path(fixture_path))
    except (OSError, ValueError, RecursionError):
        return inconclusive_ownership("invalid scan ownership fixture or loopback origin")
    if not matches_fixture_route(chain, fixture):
        return inconclusive_ownership("configured private objects do not match this IDOR route")
    if any(
        token in path
        for token in (owner_token, caller_token)
        for path in (fixture.identity_path, fixture.owner.object_path, fixture.caller.object_path)
    ):
        return inconclusive_ownership("credentials must not appear in fixture paths")

    statuses: list[int | None] = []
    try:
        async with asyncio.timeout(timeout_seconds):
            outcome = await run_ownership_check(
                fixture,
                origin=origin,
                owner_token=owner_token,
                caller_token=caller_token,
                http_statuses=statuses,
            )
    except TimeoutError:
        outcome = OwnershipResult("inconclusive", "ownership verification time budget exhausted")
    except Exception:  # noqa: BLE001 - do not expose transport or credential details
        outcome = OwnershipResult("inconclusive", "ownership verification failed")
    # Do not represent a rejected local configuration as a sent request.
    path = fixture.owner.object_path if statuses else None
    return ScanOwnershipResult(outcome, path, tuple(statuses))
