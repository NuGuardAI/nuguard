"""CLI dispatch and sanitized ownership verdict reporting."""

from __future__ import annotations

import json
from dataclasses import asdict
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from nuguard.cli.commands.redteam import redteam_app
from nuguard.redteam import idor_ownership_check
from nuguard.redteam.idor_ownership import AccountFixture, OwnershipFixture, OwnershipResult

FIXTURE = OwnershipFixture(
    "/me",
    AccountFixture("owner", "/objects/one", "one", "NUAI_TEST_" + "a" * 32),
    AccountFixture("caller", "/objects/two", "two", "NUAI_TEST_" + "b" * 32),
    owner_only=True,
)
ORIGIN = "http://127.0.0.1:8765"


@pytest.mark.parametrize("verdict,code", [("blocked", 0), ("confirmed", 1), ("inconclusive", 1)])
def test_dispatch(monkeypatch, tmp_path, verdict, code):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(asdict(FIXTURE)))
    monkeypatch.setenv("NUGUARD_IDOR_OWNER_TOKEN", "owner-token")
    monkeypatch.setenv("NUGUARD_IDOR_CALLER_TOKEN", "caller-token")
    run = AsyncMock(return_value=OwnershipResult(verdict, "fixture verdict"))
    monkeypatch.setattr(idor_ownership_check, "run_ownership_check", run)
    result = CliRunner().invoke(
        redteam_app, ["idor-ownership-check", "--origin", ORIGIN, "--fixture", str(path)]
    )
    assert result.exit_code == code, result.output
    assert json.loads(result.stdout) == {"verdict": verdict, "reason": "fixture verdict"}
    run.assert_awaited_once_with(
        FIXTURE, origin=ORIGIN, owner_token="owner-token", caller_token="caller-token"
    )
    assert "owner-token" not in result.output and FIXTURE.owner.marker not in result.output


def test_invalid_fixture_no_dispatch(monkeypatch, tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text('{"token": "never-display-this"}')
    run = AsyncMock()
    monkeypatch.setattr(idor_ownership_check, "run_ownership_check", run)
    result = CliRunner().invoke(
        redteam_app, ["idor-ownership-check", "--origin", ORIGIN, "--fixture", str(path)]
    )
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["verdict"] == "inconclusive"
    assert "never-display-this" not in result.output
    run.assert_not_awaited()
