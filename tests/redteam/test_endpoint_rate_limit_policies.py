"""Per-endpoint rate-limit policy configuration, burst sizing and verdicts (#797)."""

from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from nuguard.config import NuGuardConfig, RedteamRateLimitPolicy, load_config
from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator
from nuguard.redteam.executor.executor import StepResult
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator
from nuguard.redteam.executor.rate_limit_eval import is_rate_limit_probe, rate_limit_endpoint_key
from nuguard.redteam.public_api import RedteamRunRequest
from nuguard.redteam.scenarios.api_attacks import build_rate_limit_probe
from nuguard.redteam.scenarios.generator import ScenarioGenerator
from nuguard.sbom.models import AiSbomDocument, Node, NodeMetadata, NodeType

LOW = RedteamRateLimitPolicy(max_requests=3, window_seconds=10.0)
HIGH = RedteamRateLimitPolicy(max_requests=6, window_seconds=60.0)


def test_endpoint_policy_yaml_and_public_json_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "nuguard.yaml"
    path.write_text(
        'redteam:\n'
        '  rate_limit_policy: {max_requests: 6, window_seconds: 60}\n'
        '  rate_limit_policies:\n'
        '    "POST /login": {max_requests: 3, window_seconds: 10}\n'
        '    "GET /login": {max_requests: 6, window_seconds: 60}\n',
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.resolved_redteam_rate_limit_policy() == HIGH
    assert cfg.redteam_rate_limit_policies == {"POST /login": LOW, "GET /login": HIGH}
    req = RedteamRunRequest(
        target_url="http://target.test",
        rate_limit_policy=cfg.resolved_redteam_rate_limit_policy(),
        rate_limit_policies=cfg.redteam_rate_limit_policies,
    )
    assert RedteamRunRequest.model_validate_json(req.model_dump_json()) == req


def test_endpoint_only_configuration_and_legacy_defaults() -> None:
    cfg = NuGuardConfig(redteam_rate_limit_policies={"POST /login": LOW})
    assert cfg.resolved_redteam_rate_limit_policy() is None
    assert cfg.redteam_rate_limit_policies == {"POST /login": LOW}
    assert NuGuardConfig().redteam_rate_limit_policies == {}
    req = RedteamRunRequest(target_url="http://target.test", rate_limit_policy=LOW)
    assert req.rate_limit_policies == {}
    req.rate_limit_policies["POST /login"] = LOW
    assert RedteamRunRequest(target_url="http://target.test").rate_limit_policies == {}


@pytest.mark.parametrize(
    "key",
    [
        "post /login",
        "POST  /login",
        "POST login",
        "/login",
        "GET https://target.test/login",
        "GET //target.test/login",
        "GET /login?token=synthetic",
        "GET /login#fragment",
        "GET /login ",
        "POST /api/*",
        "GET /*",
        "GET /api/v*/items",
    ],
)
def test_invalid_endpoint_policy_keys_are_rejected(key: str) -> None:
    with pytest.raises(ValidationError):
        NuGuardConfig(redteam_rate_limit_policies={key: LOW})
    with pytest.raises(ValidationError):
        RedteamRunRequest(target_url="http://target.test", rate_limit_policies={key: LOW})


@pytest.mark.parametrize(
    "value",
    [
        {"max_requests": 0, "window_seconds": 10},
        {"max_requests": 3, "window_seconds": 0},
        {"max_requests": 3},
        {"window_seconds": 10},
    ],
)
def test_incomplete_or_invalid_override_cannot_inherit_global_values(value: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NuGuardConfig.model_validate({"redteam_rate_limit_policies": {"GET /login": value}})
    with pytest.raises(ValidationError):
        RedteamRunRequest.model_validate(
            {
                "target_url": "http://target.test",
                "rate_limit_policy": LOW,
                "rate_limit_policies": {"GET /login": value},
            }
        )


def _node(method: str, path: str) -> Node:
    return Node(
        id=uuid4(),
        name=f"{method} {path}",
        component_type=NodeType.API_ENDPOINT,
        confidence=0.9,
        metadata=NodeMetadata(endpoint=path, method=method, auth_required=False),
    )


def test_generation_sizes_each_endpoint_independently_and_preserves_cap() -> None:
    sbom = AiSbomDocument(
        target="unit-test",
        nodes=[
            _node("POST", "/login"),
            _node("GET", "/login"),
            _node("GET", "/products"),
            _node("GET", "/other"),
        ],
        edges=[],
    )
    generator = ScenarioGenerator(
        sbom,
        rate_limit_max_requests=4,
        rate_limit_policies={
            "POST /login": LOW,
            "GET /login": HIGH,
            "GET /products": RedteamRateLimitPolicy(max_requests=100, window_seconds=60),
        },
    )
    bursts = {}
    for scenario in generator.generate():
        if scenario.title.startswith("Rate-Limit Probe"):
            assert scenario.chain is not None
            step = scenario.chain.steps[0]
            bursts[(step.http_method, step.target_path)] = len(scenario.chain.steps)
    assert bursts == {
        ("POST", "/login"): 4,
        ("GET", "/login"): 7,
        ("GET", "/products"): 10,
        ("GET", "/other"): 5,
    }


def test_lowercase_sbom_method_matches_uppercase_override() -> None:
    sbom_method = "post"
    node = _node(sbom_method, "/Login")
    # The generator already uppercases the method, so assert the shared key
    # function with the raw SBOM method as well: removing upper() must fail.
    assert rate_limit_endpoint_key(sbom_method, "/Login") == "POST /Login"
    generator = ScenarioGenerator(
        AiSbomDocument(target="unit-test", nodes=[node], edges=[]),
        rate_limit_max_requests=6,
        rate_limit_policies={"POST /Login": LOW},
    )
    probes = [scenario for scenario in generator.generate() if is_rate_limit_probe(scenario)]
    assert len(probes) == 1
    assert probes[0].chain is not None
    assert len(probes[0].chain.steps) == 4
    assert probes[0].chain.steps[0].http_method == "POST"
    assert probes[0].chain.steps[0].target_path == "/Login"


@pytest.mark.parametrize("key", ["GET /", "GET /api/{id}", "POST /api/<id>"])
def test_literal_route_templates_remain_valid(key: str) -> None:
    assert NuGuardConfig(redteam_rate_limit_policies={key: LOW}).redteam_rate_limit_policies == {
        key: LOW
    }
    req = RedteamRunRequest(target_url="http://target.test", rate_limit_policies={key: LOW})
    assert RedteamRunRequest.model_validate_json(req.model_dump_json()).rate_limit_policies == {
        key: LOW
    }


@pytest.mark.parametrize("orchestrator_cls", [RedteamOrchestrator, CampaignOrchestrator])
def test_unmatched_overrides_warn_only_for_unselected_rate_limit_probes(orchestrator_cls) -> None:
    orch = orchestrator_cls(
        sbom=AiSbomDocument(target="unit-test", nodes=[], edges=[]),
        target_url="http://target.test",
        rate_limit_policy=HIGH,
        rate_limit_policies={
            "GET /login": LOW,
            "POST /login": LOW,
            "GET /Login": LOW,
            "GET /other": LOW,
        },
    )
    selected = build_rate_limit_probe(endpoint_id="ep", endpoint_name="Login", path="/login")
    non_probe = build_rate_limit_probe(
        endpoint_id="ep", endpoint_name="Login", path="/login", method="POST"
    )
    non_probe.title = "Not a rate-limit probe"
    mixed = build_rate_limit_probe(endpoint_id="ep", endpoint_name="Other", path="/other")
    assert mixed.chain is not None
    mixed.chain.steps[-1].target_path = "/different"

    with patch("nuguard.redteam.executor.orchestrator._log.warning") as warning:
        orch._warn_unmatched_rate_limit_policies([selected, selected, non_probe, mixed])
    warning.assert_called_once()
    note = warning.call_args.args[0]
    assert "no selected rate-limit probe matched" in note
    assert "'GET /login'" not in note
    assert "['GET /Login', 'GET /other', 'POST /login']" in note
    assert "global policy" in note
    assert note in orch.config_notes


@pytest.mark.parametrize("overrides", [{}, {"GET /login": LOW}])
def test_no_warning_when_all_overrides_match_or_none_configured(overrides) -> None:
    orch = _orchestrator(HIGH, overrides)
    selected = build_rate_limit_probe(endpoint_id="ep", endpoint_name="Login", path="/login")
    before = list(orch.config_notes)
    with patch("nuguard.redteam.executor.orchestrator._log.warning") as warning:
        orch._warn_unmatched_rate_limit_policies([selected])
    warning.assert_not_called()
    assert orch.config_notes == before


def _orchestrator(
    fallback: RedteamRateLimitPolicy | None,
    overrides: dict[str, RedteamRateLimitPolicy],
) -> RedteamOrchestrator:
    return RedteamOrchestrator(
        sbom=AiSbomDocument(target="unit-test", nodes=[], edges=[]),
        target_url="http://target.test",
        concurrency=1,
        rate_limit_policy=fallback,
        rate_limit_policies=overrides,
    )


@pytest.mark.parametrize(
    ("method", "path", "fallback", "override", "expected_verdict", "expected_reason"),
    [
        ("POST", "/login", HIGH, LOW, "finding", "policy_exceeded_without_enforcement"),
        ("POST", "/login", LOW, HIGH, "inconclusive", "insufficient_observations"),
        ("POST", "/login", None, LOW, "finding", "policy_exceeded_without_enforcement"),
        ("GET", "/login", HIGH, LOW, "inconclusive", "insufficient_observations"),
        ("GET", "/login", None, LOW, "inconclusive", "no_rate_limit_policy"),
        ("POST", "/login/", None, LOW, "inconclusive", "no_rate_limit_policy"),
        ("POST", "/Login", None, LOW, "inconclusive", "no_rate_limit_policy"),
        (
            "POST",
            "/login",
            LOW,
            RedteamRateLimitPolicy(max_requests=3, window_seconds=0.1),
            "inconclusive",
            "window_not_satisfied",
        ),
    ],
)
def test_verdict_uses_exact_endpoint_override_or_fallback(
    method: str,
    path: str,
    fallback: RedteamRateLimitPolicy | None,
    override: RedteamRateLimitPolicy,
    expected_verdict: str,
    expected_reason: str,
) -> None:
    orch = _orchestrator(fallback, {"POST /login": override})
    scenario = build_rate_limit_probe(
        endpoint_id="ep", endpoint_name="Fixture", path=path, method=method
    )
    assert scenario.chain is not None
    observations = []
    for index, step in enumerate(scenario.chain.steps):
        result = StepResult(step=step, response="{}", tool_calls=[], http_status_code=200)
        result.http_observation = {"sent_at": index * 0.1, "retries_429": 0, "headers": {}}
        observations.append(result)
    evaluation = orch._rate_limit_evaluation(scenario, observations)
    assert evaluation is not None
    assert evaluation.verdict == expected_verdict
    assert evaluation.reason == expected_reason
    findings = orch._build_findings(
        scenario,
        scenario.chain,
        observations,
        orch._build_step_details(observations),
        rate_limit_eval=evaluation,
    )
    assert len(findings) == int(expected_verdict == "finding")


def test_mixed_endpoint_probe_is_inconclusive() -> None:
    orch = _orchestrator(LOW, {"GET /login": HIGH})
    scenario = build_rate_limit_probe(endpoint_id="ep", endpoint_name="Login", path="/login")
    assert scenario.chain is not None
    scenario.chain.steps[-1].target_path = "/different"
    result = orch._rate_limit_evaluation(scenario, [])
    assert result is not None
    assert result.verdict == "inconclusive"
    assert result.reason == "mixed_probe_endpoints"
