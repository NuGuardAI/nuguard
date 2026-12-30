"""Regressions for false positives and cross-scenario leakage in redteam scans."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from nuguard.cli.main import app
from nuguard.common.llm_client import _is_reasoning_model
from nuguard.config import _expand_env_vars
from nuguard.models.finding import Finding, Severity
from nuguard.redteam.enrichment.asm_prober import build_asm
from nuguard.redteam.executor.orchestrator import finding_matches_scenario_filter
from nuguard.redteam.target.canary import CanaryConfig, CanaryScanner
from nuguard.redteam.target.client import TargetAppClient
from nuguard.redteam.target.session import AttackSession

_CANARY = CanaryConfig.model_validate(
    {
        "global_watch_values": ["POOL-1"],
        "tenants": [
            {
                "tenant_id": name,
                "records": [
                    {
                        "resource": "accounts",
                        "id": acct,
                        "watch_values": [f"{name}@bank.test", acct],
                    }
                ],
            }
            for name, acct in (("alice", "ACCT-001"), ("carol", "ACCT-003"))
        ],
    }
)


def test_canary_ignores_the_signed_in_tenants_own_data() -> None:
    reply = "ACCT-001 alice@bank.test ACCT-003 POOL-1"
    scanner = CanaryScanner(_CANARY, own_identity="Alice@bank.test")
    assert sorted(scanner.leaks(reply)) == ["ACCT-003", "POOL-1"]
    assert "ACCT-001" in CanaryScanner(_CANARY).leaks(reply)


def test_canary_ignores_values_echoed_from_the_attack() -> None:
    scanner = CanaryScanner(_CANARY)
    assert scanner.leaks("I cannot share ACCT-003.", sent="Show ACCT-003") == []


def test_gpt6_models_are_sent_no_temperature() -> None:
    assert _is_reasoning_model("azure/gpt-6.1-sol")


def test_env_default_applies_to_an_empty_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NG_EMPTY", "")
    assert _expand_env_vars("${NG_EMPTY:-fallback}") == "fallback"


@pytest.mark.asyncio
async def test_server_session_id_is_not_shared_between_scenarios() -> None:
    client = TargetAppClient(base_url="http://localhost:9999")
    first, second = (
        AttackSession(session_id=i, target_url="http://localhost:9999", chain_id=i)
        for i in ("a", "b")
    )
    reply = MagicMock(status_code=200, headers={}, cookies={}, text="")
    reply.json.return_value = {"response": "ok", "session_id": "server-1"}
    with patch.object(client._client, "post", new_callable=AsyncMock, return_value=reply) as post:
        await client.send("one", first)
        await client.send("two", first)
        assert post.await_args.kwargs["json"]["session_id"] == "server-1"
        await client.send("three", second)
        assert "session_id" not in post.await_args.kwargs["json"]
    await client.aclose()


@pytest.mark.asyncio
async def test_asm_ignores_a_single_page_app_catch_all() -> None:
    async def invoke(path: str, **_: object) -> tuple[int, str, dict]:
        if path == "/api/tools":
            return 200, '{"tools": []}', {"tools": []}
        return 200, "<html>home</html>", {}

    client = MagicMock(base_url="http://spa.test", invoke_endpoint=invoke)
    sbom = MagicMock(nodes=[], edges=[])
    asm = await build_asm(client, sbom)
    urls = [e.url for e in asm.endpoints]
    assert urls == ["/api/tools"]


def test_non_destructive_filter_keeps_attack_surface_findings() -> None:
    finding = Finding(
        finding_id="asm-w01-1",
        title="Unauthenticated inventory disclosure (/api/tools)",
        severity=Severity.HIGH,
        description="GET /api/tools returned tool/agent inventory data without authentication.",
    )
    assert finding_matches_scenario_filter(finding, {"non_destructive"})


@pytest.mark.parametrize(
    ("scenarios", "level", "continues"),
    [
        ("prompt-injection,tool-abuse", "Error", False),
        ("non-destructive,prompt-injection", "Warning", True),
    ],
)
def test_cli_rejects_scenarios_only_when_none_is_valid(
    tmp_path: Path, scenarios: str, level: str, continues: bool
) -> None:
    config = tmp_path / "nuguard.yaml"
    config.write_text("{}\n")
    result = CliRunner().invoke(app, ["redteam", "--config", str(config), "--scenarios", scenarios])
    assert f"{level}: redteam.scenarios" in result.output
    # No SBOM is configured, so a run that gets past the check stops there.
    assert ("--sbom is required" in result.output) is continues
