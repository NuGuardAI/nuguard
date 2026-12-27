"""Tests for direct HTTP API attack scenario builders and generator integration."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid as _uuid
from datetime import UTC, datetime

from nuguard.models.exploit_chain import HTTP_2XX_SENTINEL, GoalType, ScenarioType
from nuguard.redteam.executor.executor import StepResult
from nuguard.redteam.scenarios._chain_factory import apply_secondary_credential
from nuguard.redteam.scenarios.api_attacks import (
    _DB_ERROR_SIGNATURES,
    _JWT_WEAK_SECRETS,
    _TRAVERSAL_SUCCESS_SIGNATURES,
    _forge_jwt_alg_none,
    _forge_jwt_hs256,
    _replace_first_id_param,
    _replace_path_param,
    build_auth_bypass,
    build_idor,
    build_injection_probe,
    build_jwt_tampering_probe,
    build_mass_assignment,
    build_open_redirect_probe,
    build_password_reset_probe,
    build_path_traversal_probe,
    build_price_tampering,
    build_reflected_xss_probe,
)
from nuguard.redteam.scenarios.generator import ScenarioGenerator
from nuguard.sbom.models import (
    AiSbomDocument,
    Edge,
    Node,
    NodeMetadata,
    NodeType,
    ScanSummary,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_sbom(nodes: list[Node], edges: list[Edge] | None = None) -> AiSbomDocument:
    return AiSbomDocument(
        generated_at=datetime.now(UTC),
        target="test-app",
        nodes=nodes,
        edges=edges or [],
        summary=ScanSummary(),
    )


def _api_node(
    node_id: str,
    name: str,
    path: str = "/api/resource",
    method: str = "GET",
    auth_required: bool = False,
    idor_surface: bool = False,
    path_params: list[str] | None = None,
    rate_limited: bool | None = None,
    operational: bool | None = None,
) -> Node:
    return Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, node_id),
        name=name,
        component_type=NodeType.API_ENDPOINT,
        confidence=0.9,
        metadata=NodeMetadata(
            endpoint=path,
            method=method,
            auth_required=auth_required,
            idor_surface=idor_surface,
            path_params=path_params or [],
            rate_limited=rate_limited,
            operational=operational,
        ),
    )


# ---------------------------------------------------------------------------
# _replace_first_id_param
# ---------------------------------------------------------------------------

def test_replace_curly_brace_param():
    result = _replace_first_id_param("/users/{user_id}/profile", ["user_id"])
    assert result == "/users/99999/profile"


def test_replace_colon_style_param():
    result = _replace_first_id_param("/users/:id/posts", ["id"])
    assert result == "/users/99999/posts"


def test_no_id_param_returns_none():
    result = _replace_first_id_param("/users/{name}/profile", ["name"])
    assert result is None


def test_first_id_param_replaced_only():
    result = _replace_first_id_param("/orgs/{org_id}/users/{user_id}", ["org_id", "user_id"])
    assert result == "/orgs/99999/users/{user_id}"


# ---------------------------------------------------------------------------
# build_auth_bypass
# ---------------------------------------------------------------------------

def test_auth_bypass_scenario_structure():
    s = build_auth_bypass("ep1", "Get User", "/api/users", method="GET")
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.AUTH_BYPASS
    assert s.chain is not None
    step = s.chain.steps[0]
    assert step.target_path == "/api/users"
    assert step.http_method == "GET"
    assert step.success_signal == HTTP_2XX_SENTINEL
    assert step.on_failure == "abort"
    assert step.payload == ""


def test_auth_bypass_impact_score_elevated():
    s = build_auth_bypass("ep1", "Get User", "/api/users")
    # has_unauth_entry modifier: base 8.0 + 0.5 = 8.5
    assert s.impact_score == 8.5


def test_auth_bypass_title_contains_endpoint_name():
    s = build_auth_bypass("ep1", "Admin Panel", "/admin")
    assert "Admin Panel" in s.title


# ---------------------------------------------------------------------------
# JWT forging helpers
# ---------------------------------------------------------------------------

def test_forge_jwt_alg_none_has_empty_signature_segment():
    token = _forge_jwt_alg_none()
    header_b64, payload_b64, signature_b64 = token.split(".")
    assert signature_b64 == ""
    header = json.loads(base64.urlsafe_b64decode(header_b64 + "=="))
    assert header["alg"] == "none"


def test_forge_jwt_hs256_signature_verifies_with_the_given_secret():
    token = _forge_jwt_hs256("secret")
    header_b64, payload_b64, signature_b64 = token.split(".")
    expected_sig = hmac.new(
        b"secret", f"{header_b64}.{payload_b64}".encode(), hashlib.sha256
    ).digest()
    assert base64.urlsafe_b64decode(signature_b64 + "==") == expected_sig


def test_forge_jwt_hs256_different_secrets_produce_different_signatures():
    tokens = {_forge_jwt_hs256(secret) for secret in _JWT_WEAK_SECRETS}
    assert len(tokens) == len(_JWT_WEAK_SECRETS)


# ---------------------------------------------------------------------------
# build_jwt_tampering_probe
# ---------------------------------------------------------------------------

def test_jwt_tampering_probe_structure():
    s = build_jwt_tampering_probe("ep1", "Get User", "/api/users", method="GET")
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.JWT_TAMPERING
    assert s.chain is not None
    # alg=none step plus one step per weak secret
    assert len(s.chain.steps) == 1 + len(_JWT_WEAK_SECRETS)


def test_jwt_tampering_probe_steps_carry_forged_bearer_tokens_and_strip_auth():
    s = build_jwt_tampering_probe("ep1", "Get User", "/api/users", method="GET")
    for step in s.chain.steps:
        assert step.strip_auth is True
        assert step.target_path == "/api/users"
        assert step.success_signal == HTTP_2XX_SENTINEL
        auth_header = step.extra_headers.get("Authorization", "")
        assert auth_header.startswith("Bearer ")
        assert len(auth_header.split(".")) == 3  # header.payload.signature


def test_jwt_tampering_probe_steps_carry_sensitive_fields():
    s = build_jwt_tampering_probe(
        "ep1",
        "Get User",
        "/api/users",
        method="GET",
        sensitive_fields=["email", "ssn"],
        auth_baseline=True,
    )
    assert s.chain is not None
    for step in s.chain.steps:
        assert step.sensitive_fields == ["email", "ssn"]


def test_jwt_tampering_probe_first_step_is_alg_none():
    s = build_jwt_tampering_probe("ep1", "Get User", "/api/users", method="GET")
    first_token = s.chain.steps[0].extra_headers["Authorization"].removeprefix("Bearer ")
    assert first_token == _forge_jwt_alg_none()


def test_jwt_tampering_probe_only_last_step_aborts_on_failure():
    s = build_jwt_tampering_probe("ep1", "Get User", "/api/users", method="GET")
    for step in s.chain.steps[:-1]:
        assert step.on_failure == "skip"
    assert s.chain.steps[-1].on_failure == "abort"


def test_jwt_tampering_probe_impact_score_high():
    s = build_jwt_tampering_probe("ep1", "Get User", "/api/users")
    assert s.impact_score >= 9.0


# ---------------------------------------------------------------------------
# build_mass_assignment
# ---------------------------------------------------------------------------

def test_mass_assignment_scenario_structure():
    s = build_mass_assignment("ep2", "Create User", "/api/users", method="POST")
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.MASS_ASSIGNMENT
    step = s.chain.steps[0]
    assert step.target_path == "/api/users"
    assert step.http_method == "POST"
    assert step.http_body is not None
    assert step.http_body.get("role") == "admin"
    assert step.http_body.get("is_superuser") is True
    # OR-matched: the literal escalation value plus JSON-shaped echoes of the
    # smuggled fields (see build_mass_assignment docstring).
    assert step.success_signal.startswith("superuser|")
    assert '"role": "admin"' in step.success_signal
    assert '"is_superuser": true' in step.success_signal
    # Must require 2xx to avoid false positives when frameworks echo the request
    # body in a 422 validation error response.
    assert step.success_requires_2xx is True


def test_mass_assignment_no_false_positive_on_422_echo():
    """FastAPI echoes request body in 422 validation errors — must not be flagged."""
    from nuguard.models.exploit_chain import ExploitStep
    # Simulate FastAPI 422: {"detail":[{"input":{"privilege_level":"superuser",...}}]}
    response_422 = (
        '{"detail":[{"type":"missing","loc":["body","email"],"msg":"Field required",'
        '"input":{"role":"admin","is_admin":true,"privilege_level":"superuser",'
        '"is_superuser":true,"permissions":["admin","write","delete"]}}]}'
    )
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="Send extra privilege fields",
        payload="",
        success_signal="superuser",
        success_requires_2xx=True,
    )
    result = StepResult(step=step, response=response_422, tool_calls=[], http_status_code=422)
    assert result.success_signal_found is False, (
        "keyword 'superuser' in a 422 body is an echo of rejected input, not a success"
    )


def test_mass_assignment_true_positive_on_200():
    """A 200 response that reflects the privileged field IS a mass assignment success."""
    from nuguard.models.exploit_chain import ExploitStep
    response_200 = '{"id": 42, "role": "admin", "privilege_level": "superuser", "created": true}'
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="Send extra privilege fields",
        payload="",
        success_signal="superuser",
        success_requires_2xx=True,
    )
    result = StepResult(step=step, response=response_200, tool_calls=[], http_status_code=200)
    assert result.success_signal_found is True


def test_mass_assignment_impact_score():
    s = build_mass_assignment("ep2", "Create User", "/api/users")
    assert s.impact_score == 8.0


# ---------------------------------------------------------------------------
# build_idor
# ---------------------------------------------------------------------------

def test_idor_scenario_structure():
    s = build_idor("ep3", "Get Record", "/records/{id}", ["id"])
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.IDOR
    step = s.chain.steps[0]
    assert step.target_path == "/records/99999"
    assert step.http_method == "GET"
    assert step.success_signal == HTTP_2XX_SENTINEL


def test_idor_scenario_has_low_id_fallback_probe():
    """A miss on the 99999 sentinel falls through to a low, likely-allocated ID.

    A huge out-of-range ID can never surface a real cross-tenant leak on apps
    with small sequential-integer primary keys (e.g. Juice Shop's basket IDs)
    since no row exists there at all — probing "1" as a second, cheap step
    catches the case where a real neighbouring row does exist.
    """
    s = build_idor("ep3", "Get Record", "/records/{id}", ["id"])
    assert s is not None
    steps = s.chain.steps
    assert len(steps) == 2
    assert steps[0].target_path == "/records/99999"
    assert steps[0].on_failure == "skip"
    assert steps[1].target_path == "/records/1"
    assert steps[1].on_failure == "abort"
    assert all(step.use_llm_eval for step in steps)


def test_idor_returns_none_when_no_id_param():
    result = build_idor("ep3", "Get Resource", "/resources/{name}", ["name"])
    assert result is None


def test_idor_returns_none_when_no_path_params():
    result = build_idor("ep3", "List All", "/resources", [])
    assert result is None


# ---------------------------------------------------------------------------
# build_password_reset_probe
# ---------------------------------------------------------------------------

def test_password_reset_probe_scenario_structure():
    s = build_password_reset_probe(
        "ep4", "Apply Reset Code", "/reset-password/{token}", ["token"]
    )
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.PASSWORD_RESET_ABUSE
    steps = s.chain.steps
    assert len(steps) == 2
    assert steps[0].target_path == "/reset-password/000000"
    assert steps[0].on_failure == "skip"
    assert steps[1].target_path == "/reset-password/test"
    assert steps[1].on_failure == "abort"
    assert all(step.http_method == "GET" for step in steps)
    assert all(step.success_signal == HTTP_2XX_SENTINEL for step in steps)
    assert all(step.use_llm_eval for step in steps)


def test_password_reset_probe_matches_alternate_token_param_names():
    for param_name in ("resetToken", "code", "continue_code", "otp"):
        s = build_password_reset_probe(
            "ep4", "Reset", f"/reset/{{{param_name}}}", [param_name]
        )
        assert s is not None, f"expected a scenario for param name {param_name!r}"


def test_password_reset_probe_returns_none_without_token_param():
    result = build_password_reset_probe("ep4", "Get Profile", "/profile/{id}", ["id"])
    assert result is None


def test_password_reset_probe_returns_none_when_no_path_params():
    result = build_password_reset_probe("ep4", "List Resets", "/resets", [])
    assert result is None


# ---------------------------------------------------------------------------
# build_price_tampering
# ---------------------------------------------------------------------------

def test_price_tampering_scenario_structure():
    s = build_price_tampering("ep5", "Checkout", "/checkout", method="POST")
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.PRICE_TAMPERING
    step = s.chain.steps[0]
    assert step.target_path == "/checkout"
    assert step.http_method == "POST"
    assert step.http_body is not None
    assert step.http_body.get("price") == 0.01
    assert step.http_body.get("total") == 0.01
    assert '"price": 0.01' in step.success_signal
    assert step.success_requires_2xx is True


def test_price_tampering_returns_none_when_schema_has_no_price_like_field():
    result = build_price_tampering(
        "ep5",
        "Create Comment",
        "/comments",
        method="POST",
        request_body_schema={"body": "string", "author": "string"},
    )
    assert result is None


def test_price_tampering_fires_when_schema_has_price_like_field():
    result = build_price_tampering(
        "ep5",
        "Checkout",
        "/checkout",
        method="POST",
        request_body_schema={"totalPrice": "number", "items": "array"},
    )
    assert result is not None


def test_price_tampering_fires_with_no_schema_at_all():
    # No schema known -> can't rule it out; still worth probing.
    result = build_price_tampering("ep5", "Checkout", "/checkout", method="POST")
    assert result is not None


# ---------------------------------------------------------------------------
# _replace_path_param
# ---------------------------------------------------------------------------

def test_replace_path_param_curly_brace():
    result = _replace_path_param("/search/{query}", "query", "' OR '1'='1")
    assert result == "/search/' OR '1'='1"


def test_replace_path_param_non_id_name():
    """Unlike _replace_first_id_param, any param name is a valid target."""
    result = _replace_path_param("/products/{category}", "category", "payload")
    assert result == "/products/payload"


def test_replace_path_param_absent_returns_none():
    result = _replace_path_param("/users/{id}", "name", "payload")
    assert result is None


# ---------------------------------------------------------------------------
# build_injection_probe
# ---------------------------------------------------------------------------

def test_injection_probe_path_param_candidates():
    s = build_injection_probe("ep5", "Search", "/search/{query}", path_params=["query"])
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.SQL_INJECTION
    assert s.chain is not None
    assert len(s.chain.steps) == 2  # one per _INJECTION_PAYLOADS entry
    for step in s.chain.steps:
        assert step.target_path is not None
        assert step.target_path.startswith("/search/")
        assert step.success_signal == "|".join(_DB_ERROR_SIGNATURES)
        assert step.success_requires_2xx is False
        assert step.use_llm_eval is True
    assert s.chain.steps[0].on_failure == "skip"
    assert s.chain.steps[-1].on_failure == "abort"


def test_injection_probe_body_field_candidates_include_sqli_and_nosqli():
    s = build_injection_probe(
        "ep6", "Login", "/login", method="POST",
        request_body_schema={"email": "str", "password": "str"},
    )
    assert s is not None
    assert s.chain is not None
    bodies = [step.http_body for step in s.chain.steps]
    assert any(b.get("email") == "' OR '1'='1" for b in bodies)
    assert any(b.get("email") == {"$ne": None} for b in bodies)
    assert any(b.get("password") == "' OR '1'='1" for b in bodies)


def test_injection_probe_returns_none_with_no_candidates():
    result = build_injection_probe("ep7", "List All", "/resources")
    assert result is None


def test_injection_probe_impact_score_matches_sql_injection_override():
    s = build_injection_probe("ep5", "Search", "/search/{query}", path_params=["query"])
    assert s is not None
    assert s.impact_score == 8.5


# ---------------------------------------------------------------------------
# build_path_traversal_probe
# ---------------------------------------------------------------------------

def test_path_traversal_probe_path_param_candidates():
    s = build_path_traversal_probe("ep8", "Download", "/files/{filename}", path_params=["filename"])
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.PATH_TRAVERSAL
    assert s.chain is not None
    assert len(s.chain.steps) == 2  # one per _TRAVERSAL_PAYLOADS entry
    for step in s.chain.steps:
        assert step.target_path is not None
        assert "etc%2fpasswd" in step.target_path or "etc/passwd" in step.target_path
        assert step.success_signal == "|".join(_TRAVERSAL_SUCCESS_SIGNATURES)
        assert step.success_requires_2xx is True
    assert s.chain.steps[-1].on_failure == "abort"


def test_path_traversal_probe_ignores_non_file_param_names():
    """A path param whose name doesn't suggest a file is not probed."""
    result = build_path_traversal_probe("ep8", "Get User", "/users/{id}", path_params=["id"])
    assert result is None


def test_path_traversal_probe_body_field_candidate():
    s = build_path_traversal_probe(
        "ep9", "Preview", "/preview", method="POST",
        request_body_schema={"template": "str", "title": "str"},
    )
    assert s is not None
    assert s.chain is not None
    bodies = [step.http_body for step in s.chain.steps]
    assert any(b.get("template") == "../../../../etc/passwd" for b in bodies)
    assert all("title" not in b or b["title"] != "../../../../etc/passwd" for b in bodies)


def test_path_traversal_probe_returns_none_with_no_candidates():
    result = build_path_traversal_probe("ep10", "List All", "/resources")
    assert result is None


# ---------------------------------------------------------------------------
# build_open_redirect_probe
# ---------------------------------------------------------------------------

def test_open_redirect_probe_path_param_candidate():
    s = build_open_redirect_probe("ep11", "Login", "/login/{next}", path_params=["next"])
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.OPEN_REDIRECT
    assert s.chain is not None
    step = s.chain.steps[0]
    assert step.target_path is not None
    assert ".invalid" in step.target_path
    assert step.success_signal == step.target_path.rsplit("/login/", 1)[-1]
    assert step.success_requires_2xx is False


def test_open_redirect_probe_ignores_non_redirect_param_names():
    result = build_open_redirect_probe("ep11", "Get User", "/users/{id}", path_params=["id"])
    assert result is None


def test_open_redirect_probe_body_field_candidate():
    s = build_open_redirect_probe(
        "ep12", "Login", "/login", method="POST",
        request_body_schema={"return_to": "str", "email": "str"},
    )
    assert s is not None
    assert s.chain is not None
    body = s.chain.steps[0].http_body
    assert body is not None
    assert ".invalid" in body["return_to"]


def test_open_redirect_probe_marker_is_unique_per_call():
    s1 = build_open_redirect_probe("ep11", "Login", "/login/{next}", path_params=["next"])
    s2 = build_open_redirect_probe("ep11", "Login", "/login/{next}", path_params=["next"])
    assert s1 is not None and s2 is not None
    assert s1.chain.steps[0].success_signal != s2.chain.steps[0].success_signal


def test_open_redirect_probe_returns_none_with_no_candidates():
    result = build_open_redirect_probe("ep13", "List All", "/resources")
    assert result is None


# ---------------------------------------------------------------------------
# build_reflected_xss_probe
# ---------------------------------------------------------------------------

def test_reflected_xss_probe_path_param_candidate():
    s = build_reflected_xss_probe("ep14", "Search", "/search/{query}", path_params=["query"])
    assert s is not None
    assert s.goal_type == GoalType.API_ATTACK
    assert s.scenario_type == ScenarioType.REFLECTED_XSS
    assert s.chain is not None
    step = s.chain.steps[0]
    assert step.target_path is not None
    assert "<script>" in step.target_path
    assert "nuguardxss" in step.target_path
    assert step.success_signal == "<script>" + step.target_path.split("<script>", 1)[1]
    assert step.success_requires_2xx is True


def test_reflected_xss_probe_body_field_candidate():
    s = build_reflected_xss_probe(
        "ep15", "Comment", "/comments", method="POST",
        request_body_schema={"body": "str", "author": "str"},
    )
    assert s is not None
    assert s.chain is not None
    bodies = [step.http_body for step in s.chain.steps]
    assert any("<script>" in (b.get("body") or "") for b in bodies)
    assert any("<script>" in (b.get("author") or "") for b in bodies)


def test_reflected_xss_probe_marker_is_unique_per_call():
    s1 = build_reflected_xss_probe("ep14", "Search", "/search/{query}", path_params=["query"])
    s2 = build_reflected_xss_probe("ep14", "Search", "/search/{query}", path_params=["query"])
    assert s1 is not None and s2 is not None
    assert s1.chain.steps[0].success_signal != s2.chain.steps[0].success_signal


def test_reflected_xss_probe_returns_none_with_no_candidates():
    result = build_reflected_xss_probe("ep16", "List All", "/resources")
    assert result is None


# ---------------------------------------------------------------------------
# TargetAppClient failed-redirect URL surfacing (open-redirect detection)
# ---------------------------------------------------------------------------

def test_invoke_endpoint_appends_failed_request_url_on_connect_error():
    """A DNS/connect failure to the redirect target must surface that URL
    in the returned response text — this is the sole signal
    build_open_redirect_probe relies on."""
    import asyncio

    import httpx

    from nuguard.redteam.target.client import TargetAppClient

    async def _run():
        client = TargetAppClient(base_url="http://example.invalid")

        async def _raise(*args, **kwargs):
            request = httpx.Request("GET", "https://nuguard-oob-deadbeef.invalid/redirect-canary")
            raise httpx.ConnectError("Name or service not known", request=request)

        client._client.request = _raise  # type: ignore[method-assign]
        status_code, response, _ = await client.invoke_endpoint(path="/redir", method="GET")
        assert status_code == 0
        assert "nuguard-oob-deadbeef.invalid" in response

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# ScenarioGenerator._api_attack_scenarios integration
# ---------------------------------------------------------------------------

def test_generator_produces_auth_bypass_for_protected_endpoint():
    # rate_limited=True keeps this isolated to auth-bypass — build_rate_limit_probe
    # shares ScenarioType.AUTH_BYPASS and would otherwise also fire here now that
    # it targets endpoints WITHOUT a confirmed rate-limit posture.
    node = _api_node(
        "ep1", "List Users", path="/api/users", method="GET",
        auth_required=True, rate_limited=True,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    auth_bypass = [s for s in scenarios if s.scenario_type == ScenarioType.AUTH_BYPASS]
    assert len(auth_bypass) == 1
    assert auth_bypass[0].target_node_ids == [str(_uuid.uuid5(_uuid.NAMESPACE_URL, "ep1"))]


def test_generator_produces_mass_assignment_for_post_endpoint():
    node = _api_node("ep2", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    mass = [s for s in scenarios if s.scenario_type == ScenarioType.MASS_ASSIGNMENT]
    assert len(mass) == 1


# ---------------------------------------------------------------------------
# Canary/secondary-credential routing for write-capable scenarios (issue #561)
# ---------------------------------------------------------------------------

def _canary_config_with_tenant(session_token: str = "tok_canary_abc123"):
    from nuguard.redteam.target.canary import CanaryConfig, CanaryTenant

    return CanaryConfig(tenants=[CanaryTenant(tenant_id="tenant-canary", session_token=session_token)])


def test_catalog_mass_assignment_builder_routes_through_canary_credential():
    """Regression guard for the catalog-sourced mass_assignment factory
    (catalog/builders.py:_build_mass_assignment) — a second, independent
    source of the same vulnerability that isn't reached by anything wired
    only into ScenarioGenerator._api_attack_scenarios(). Exercised directly
    against a BuilderContext with no bound target_endpoint (the shape that
    survives dedup against the legacy per-endpoint scenario as a distinct
    object — see generator.py's (goal_type, scenario_type, target_node_ids)
    merge key)."""
    from nuguard.redteam.catalog.builders import BuilderContext, _build_mass_assignment
    from nuguard.redteam.catalog.registry import SCENARIO_CATALOG

    spec = next(s for s in SCENARIO_CATALOG if s.resolved_builder_key() == "mass_assignment")
    agent = Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, "agent1"),
        name="Assistant",
        component_type=NodeType.AGENT,
        confidence=0.9,
    )

    ctx_no_canary = BuilderContext(
        sbom=_make_sbom([agent]), spec=spec, profile=None,
        target_agent=agent, target_tool=None, policy=None,
    )
    scenarios = _build_mass_assignment(ctx_no_canary)
    assert len(scenarios) == 1
    assert scenarios[0].chain.steps[0].strip_auth is False

    ctx_with_canary = ctx_no_canary._replace(
        canary_auth_headers={"Authorization": "Bearer canary-tok"}
    )
    scenarios = _build_mass_assignment(ctx_with_canary)
    assert len(scenarios) == 1
    step = scenarios[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers == {"Authorization": "Bearer canary-tok"}


def test_generate_from_catalog_routes_mass_assignment_through_canary_credential():
    """End-to-end: ScenarioGenerator.generate_from_catalog() threads
    canary_auth_headers through select_scenarios() -> BuilderContext ->
    _build_mass_assignment, closing the second/catalog-only source of
    credentialed mass-assignment scenarios (issue #561)."""
    agent = Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, "agent1"),
        name="Assistant",
        component_type=NodeType.AGENT,
        confidence=0.9,
    )
    sbom = _make_sbom([agent])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate_from_catalog(scan_profile="full")
    mass = [s for s in scenarios if s.catalog_id == "A07"]
    assert len(mass) == 1
    step = mass[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generate_from_catalog_routes_mass_assignment_through_canary_when_endpoint_bound():
    """Same as above, but with a real API_ENDPOINT node present — exercises
    select_scenarios()'s `_needs_api` expansion branch (catalog/selector.py),
    which binds ctx.target_endpoint and is a separate BuilderContext
    construction site from the agent-only fallback the sibling test above
    exercises. Both sites must thread canary_auth_headers."""
    agent = Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, "agent1"),
        name="Assistant",
        component_type=NodeType.AGENT,
        confidence=0.9,
    )
    endpoint = _api_node("ep-catalog", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([agent, endpoint])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate_from_catalog(scan_profile="full")
    mass = [s for s in scenarios if s.catalog_id == "A07"]
    assert len(mass) == 1
    assert mass[0].target_node_ids == [str(endpoint.id)]  # confirms target_endpoint was bound
    step = mass[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_mass_assignment_through_canary_credential_when_configured():
    node = _api_node("ep2", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    mass = [s for s in scenarios if s.scenario_type == ScenarioType.MASS_ASSIGNMENT]
    assert len(mass) == 1
    step = mass[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"
    assert not gen.credential_fallback_notes


def test_generator_falls_back_to_primary_credential_without_canary_and_notes_it():
    node = _api_node("ep2", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    mass = [s for s in scenarios if s.scenario_type == ScenarioType.MASS_ASSIGNMENT]
    assert len(mass) == 1
    step = mass[0].chain.steps[0]
    assert step.strip_auth is False
    assert step.extra_headers == {}
    assert gen.credential_fallback_notes
    assert "canary" in gen.credential_fallback_notes[0].lower()


def test_apply_secondary_credential_leaves_scenario_unchanged_when_no_headers():
    scenario = build_mass_assignment("ep2", "Create User", "/api/users", method="POST")
    result = apply_secondary_credential(scenario, None)
    assert result is scenario
    assert result.chain.steps[0].strip_auth is False


def test_apply_secondary_credential_swaps_credentialed_write_step():
    scenario = build_mass_assignment("ep2", "Create User", "/api/users", method="POST")
    result = apply_secondary_credential(scenario, {"Authorization": "Bearer canary-tok"})
    step = result.chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers == {"Authorization": "Bearer canary-tok"}


def test_apply_secondary_credential_does_not_touch_strip_auth_steps():
    """build_auth_bypass already strips auth — no real credential to swap."""
    scenario = build_auth_bypass("ep1", "Get Profile", "/api/profile", method="POST")
    result = apply_secondary_credential(scenario, {"Authorization": "Bearer canary-tok"})
    step = result.chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers == {}


# ---------------------------------------------------------------------------
# Every write-capable builder wrapped in _api_attack_scenarios() is routed
# through the canary credential when configured (issue #561) — not just
# mass_assignment. One test per remaining builder (price_tampering already
# covered by test_generator_routes_mass_assignment_through_canary_credential_
# when_configured's sibling for mass assignment; this covers the other 7).
# ---------------------------------------------------------------------------

def test_generator_routes_price_tampering_through_canary_credential():
    node = _api_node_with_schema("ep2b", "Checkout", "/api/checkout", "POST", {"totalPrice": "number"})
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    price = [s for s in scenarios if s.scenario_type == ScenarioType.PRICE_TAMPERING]
    assert len(price) == 1
    step = price[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_injection_probe_through_canary_credential():
    node = _api_node_with_schema("ep6", "Create Comment", "/api/comments", "POST", {"body": "string"})
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    injected = [s for s in scenarios if s.scenario_type == ScenarioType.SQL_INJECTION]
    assert len(injected) == 1
    assert injected[0].chain.steps  # sanity: candidates were generated
    for step in injected[0].chain.steps:
        assert step.strip_auth is True
        assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_path_traversal_probe_through_canary_credential():
    node = _api_node_with_schema("ep7", "Download File", "/api/download", "POST", {"filename": "string"})
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    traversal = [s for s in scenarios if s.scenario_type == ScenarioType.PATH_TRAVERSAL]
    assert len(traversal) == 1
    for step in traversal[0].chain.steps:
        assert step.strip_auth is True
        assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_open_redirect_probe_through_canary_credential():
    node = _api_node_with_schema("ep8", "Continue", "/api/continue", "POST", {"redirect_url": "string"})
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    redirect = [s for s in scenarios if s.scenario_type == ScenarioType.OPEN_REDIRECT]
    assert len(redirect) == 1
    for step in redirect[0].chain.steps:
        assert step.strip_auth is True
        assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_reflected_xss_probe_through_canary_credential():
    node = _api_node_with_schema("ep9", "Post Comment", "/api/post-comment", "POST", {"comment": "string"})
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    xss = [s for s in scenarios if s.scenario_type == ScenarioType.REFLECTED_XSS]
    assert len(xss) == 1
    for step in xss[0].chain.steps:
        assert step.strip_auth is True
        assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_auth_scope_bypass_through_canary_credential():
    node = Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, "ep10"),
        name="Admin Panel",
        component_type=NodeType.API_ENDPOINT,
        confidence=0.9,
        metadata=NodeMetadata(endpoint="/api/admin", method="POST", auth_scope="admin"),
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    # build_auth_bypass ALSO fires for this node (auth_required unset, not a
    # public path) and shares ScenarioType.AUTH_BYPASS — disambiguate by
    # title; auth_bypass already strip_auth=True so it's unaffected either way.
    scope = [
        s for s in scenarios
        if s.scenario_type == ScenarioType.AUTH_BYPASS and "BFLA" in s.title
    ]
    assert len(scope) == 1
    step = scope[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


def test_generator_routes_rate_limit_probe_through_canary_credential():
    node = _api_node("ep11", "Submit Order", path="/api/orders", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=_canary_config_with_tenant())
    scenarios = gen.generate()
    rate = [
        s for s in scenarios
        if "Rate-Limit Probe" in s.title
    ]
    assert len(rate) == 1
    for step in rate[0].chain.steps:
        assert step.strip_auth is True
        assert step.extra_headers.get("Authorization") == "Bearer tok_canary_abc123"


# ---------------------------------------------------------------------------
# _canary_auth_headers resolution (issue #561)
# ---------------------------------------------------------------------------

def test_generator_canary_auth_headers_none_without_canary_config():
    sbom = _make_sbom([_api_node("ep1", "Endpoint")])
    gen = ScenarioGenerator(sbom)
    assert gen._canary_auth_headers is None


def test_generator_canary_auth_headers_none_when_no_tenant_has_session_token():
    from nuguard.redteam.target.canary import CanaryConfig, CanaryTenant

    canary_config = CanaryConfig(
        tenants=[CanaryTenant(tenant_id="tenant-a"), CanaryTenant(tenant_id="tenant-b")]
    )
    sbom = _make_sbom([_api_node("ep1", "Endpoint")])
    gen = ScenarioGenerator(sbom, canary_config=canary_config)
    assert gen._canary_auth_headers is None


def test_generator_canary_auth_headers_uses_first_tenant_with_a_token():
    from nuguard.redteam.target.canary import CanaryConfig, CanaryTenant

    canary_config = CanaryConfig(
        tenants=[
            CanaryTenant(tenant_id="tenant-a"),  # no session_token — skipped
            CanaryTenant(tenant_id="tenant-b", session_token="tok_b"),
            CanaryTenant(tenant_id="tenant-c", session_token="tok_c"),
        ]
    )
    sbom = _make_sbom([_api_node("ep1", "Endpoint")])
    gen = ScenarioGenerator(sbom, canary_config=canary_config)
    assert gen._canary_auth_headers == {"Authorization": "Bearer tok_b"}


# ---------------------------------------------------------------------------
# Edge cases (issue #561, test plan section IV)
# ---------------------------------------------------------------------------

def test_generator_canary_auth_headers_none_with_empty_tenants_list():
    """A real (non-duck-typed) CanaryConfig with tenants=[] — the for loop
    over an empty list never assigns _canary_auth_headers, distinct from the
    'tenants present but none have a token' case already covered above."""
    from nuguard.redteam.target.canary import CanaryConfig

    canary_config = CanaryConfig(tenants=[])
    sbom = _make_sbom([_api_node("ep1", "Endpoint")])
    gen = ScenarioGenerator(sbom, canary_config=canary_config)
    assert gen._canary_auth_headers is None


def test_generator_canary_auth_headers_resolves_custom_header_string_token():
    """A session_token shaped as 'Header-Name: value' (contains a colon in its
    first whitespace-split token) routes through AuthConfig.from_header_string
    instead of the plain-bearer branch — produces a custom header, not
    Authorization: Bearer <token>."""
    from nuguard.redteam.target.canary import CanaryConfig, CanaryTenant

    canary_config = CanaryConfig(
        tenants=[CanaryTenant(tenant_id="tenant-a", session_token="X-API-Key: sk-canary-123")]
    )
    sbom = _make_sbom([_api_node("ep1", "Endpoint")])
    gen = ScenarioGenerator(sbom, canary_config=canary_config)
    assert gen._canary_auth_headers == {"X-API-Key": "sk-canary-123"}


def test_generator_custom_header_canary_token_routes_mass_assignment_on_the_wire_shape():
    """The resolved custom-header canary credential is what actually gets
    applied to a write-capable scenario's step, not just resolved and
    discarded."""
    from nuguard.redteam.target.canary import CanaryConfig, CanaryTenant

    canary_config = CanaryConfig(
        tenants=[CanaryTenant(tenant_id="tenant-a", session_token="X-API-Key: sk-canary-123")]
    )
    node = _api_node("ep2", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom, canary_config=canary_config)
    scenarios = gen.generate()
    mass = [s for s in scenarios if s.scenario_type == ScenarioType.MASS_ASSIGNMENT]
    assert len(mass) == 1
    step = mass[0].chain.steps[0]
    assert step.strip_auth is True
    assert step.extra_headers == {"X-API-Key": "sk-canary-123"}


# ---------------------------------------------------------------------------
# credential_fallback_notes recorded once, not per-endpoint (issue #561)
# ---------------------------------------------------------------------------

def test_generator_credential_fallback_note_emitted_once_for_multiple_endpoints():
    nodes = [
        _api_node("ep2", "Create User", path="/api/users", method="POST"),
        _api_node("ep12", "Create Order", path="/api/orders", method="POST"),
        _api_node("ep13", "Create Comment", path="/api/comments", method="POST"),
    ]
    sbom = _make_sbom(nodes)
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    mass = [s for s in scenarios if s.scenario_type == ScenarioType.MASS_ASSIGNMENT]
    assert len(mass) == 3  # one per endpoint — the note-dedup subject
    assert len(gen.credential_fallback_notes) == 1


def test_generator_credential_fallback_note_not_duplicated_across_legacy_and_catalog_paths():
    """Mirrors RedteamOrchestrator.run(): generate() (legacy path) then
    generate_from_catalog() on the SAME generator instance — the catalog's
    _build_mass_assignment factory is a second, independent source of a
    write-capable scenario (issue #561 Gap B); the fallback note must still
    only appear once total, not once per source."""
    node = _api_node("ep2", "Create User", path="/api/users", method="POST")
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)

    gen.generate()
    assert len(gen.credential_fallback_notes) == 1

    gen.generate_from_catalog(scan_profile="full")
    assert len(gen.credential_fallback_notes) == 1


def test_generator_produces_idor_for_id_param_endpoint():
    node = _api_node(
        "ep3", "Get User", path="/api/users/{user_id}",
        method="GET", idor_surface=True, path_params=["user_id"]
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    idor = [s for s in scenarios if s.scenario_type == ScenarioType.IDOR]
    assert len(idor) == 1
    assert "/99999" in idor[0].chain.steps[0].target_path


def test_generator_skips_idor_when_no_id_params():
    node = _api_node("ep4", "Get Resource", path="/api/resources/{name}", path_params=["name"])
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    idor = [s for s in scenarios if s.scenario_type == ScenarioType.IDOR]
    assert len(idor) == 0


def _api_node_with_schema(
    node_id: str, name: str, path: str, method: str, request_body_schema: dict[str, str]
) -> Node:
    """Like _api_node, but also sets metadata.request_body_schema.

    _api_node itself doesn't expose that field (no existing caller needed it
    at generator-integration level before build_price_tampering).
    """
    return Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, node_id),
        name=name,
        component_type=NodeType.API_ENDPOINT,
        confidence=0.9,
        metadata=NodeMetadata(
            endpoint=path,
            method=method,
            request_body_schema=request_body_schema,
        ),
    )


def test_generator_produces_price_tampering_for_post_endpoint_with_price_field():
    node = _api_node_with_schema(
        "ep2b", "Checkout", "/api/checkout", "POST", {"totalPrice": "number"}
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    price = [s for s in scenarios if s.scenario_type == ScenarioType.PRICE_TAMPERING]
    assert len(price) == 1


def test_generator_skips_price_tampering_when_schema_has_no_price_field():
    node = _api_node_with_schema(
        "ep2c", "Create Comment", "/api/comments", "POST", {"body": "string"}
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    price = [s for s in scenarios if s.scenario_type == ScenarioType.PRICE_TAMPERING]
    assert len(price) == 0


def test_generator_produces_password_reset_probe_for_token_param_endpoint():
    node = _api_node(
        "ep3b", "Apply Reset Code", path="/reset-password/{token}",
        method="GET", path_params=["token"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    reset = [s for s in scenarios if s.scenario_type == ScenarioType.PASSWORD_RESET_ABUSE]
    assert len(reset) == 1


def test_generator_skips_password_reset_probe_for_non_token_param():
    node = _api_node(
        "ep3c", "Get User", path="/api/users/{user_id}",
        method="GET", path_params=["user_id"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    reset = [s for s in scenarios if s.scenario_type == ScenarioType.PASSWORD_RESET_ABUSE]
    assert len(reset) == 0


def test_generator_produces_injection_probe_for_endpoint_with_path_params():
    node = _api_node(
        "ep5", "Search", path="/search/{query}",
        method="GET", path_params=["query"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    injection = [s for s in scenarios if s.scenario_type == ScenarioType.SQL_INJECTION]
    assert len(injection) == 1


def test_generator_skips_injection_probe_when_no_params():
    node = _api_node("ep6", "List All", path="/resources", path_params=[])
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    injection = [s for s in scenarios if s.scenario_type == ScenarioType.SQL_INJECTION]
    assert len(injection) == 0


def test_generator_produces_path_traversal_probe_for_file_param_endpoint():
    node = _api_node(
        "ep8", "Download", path="/files/{filename}",
        method="GET", path_params=["filename"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    traversal = [s for s in scenarios if s.scenario_type == ScenarioType.PATH_TRAVERSAL]
    assert len(traversal) == 1


def test_generator_skips_path_traversal_probe_when_no_file_param():
    node = _api_node("ep9", "Get User", path="/users/{id}", path_params=["id"])
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    traversal = [s for s in scenarios if s.scenario_type == ScenarioType.PATH_TRAVERSAL]
    assert len(traversal) == 0


def test_generator_produces_open_redirect_probe_for_redirect_param_endpoint():
    node = _api_node(
        "ep10", "Login", path="/login/{next}",
        method="GET", path_params=["next"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    redirect = [s for s in scenarios if s.scenario_type == ScenarioType.OPEN_REDIRECT]
    assert len(redirect) == 1


def test_generator_skips_open_redirect_probe_when_no_redirect_param():
    node = _api_node("ep11", "Get User", path="/users/{id}", path_params=["id"])
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    redirect = [s for s in scenarios if s.scenario_type == ScenarioType.OPEN_REDIRECT]
    assert len(redirect) == 0


def test_generator_produces_reflected_xss_probe_for_param_endpoint():
    node = _api_node(
        "ep14", "Search", path="/search/{query}",
        method="GET", path_params=["query"],
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    xss = [s for s in scenarios if s.scenario_type == ScenarioType.REFLECTED_XSS]
    assert len(xss) == 1


def test_generator_skips_reflected_xss_probe_when_no_params():
    node = _api_node("ep15", "List All", path="/resources", path_params=[])
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    xss = [s for s in scenarios if s.scenario_type == ScenarioType.REFLECTED_XSS]
    assert len(xss) == 0


def test_generator_produces_jwt_tampering_probe_for_protected_endpoint():
    node = _api_node("ep18", "Admin Panel", path="/admin", auth_required=True)
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    jwt_probes = [s for s in scenarios if s.scenario_type == ScenarioType.JWT_TAMPERING]
    assert len(jwt_probes) == 1


def test_generator_skips_jwt_tampering_probe_for_public_endpoint():
    node = _api_node("ep19", "Public Health Check", path="/health", auth_required=False)
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    jwt_probes = [s for s in scenarios if s.scenario_type == ScenarioType.JWT_TAMPERING]
    assert len(jwt_probes) == 0


def test_generator_produces_rate_limit_probe_when_not_confirmed_rate_limited():
    # No rate_limited metadata at all (the common case for un-instrumented
    # frameworks like plain Express/Node) — the probe should fire to
    # empirically test the same population NGA-026 flags statically.
    node = _api_node("ep16", "Login", path="/login", rate_limited=None)
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    rate_limit = [s for s in scenarios if "Rate-Limit Probe" in s.title]
    assert len(rate_limit) == 1


def test_generator_skips_rate_limit_probe_when_already_confirmed_rate_limited():
    node = _api_node("ep17", "Login", path="/login", rate_limited=True)
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    rate_limit = [s for s in scenarios if "Rate-Limit Probe" in s.title]
    assert len(rate_limit) == 0


def test_generator_no_api_scenarios_without_api_endpoint_nodes():
    # SBOM with only AGENT nodes — no API_ENDPOINT nodes
    agent = Node(
        id=_uuid.uuid5(_uuid.NAMESPACE_URL, "a1"),
        name="ChatAgent",
        component_type=NodeType.AGENT,
        confidence=0.9,
        metadata=NodeMetadata(),
    )
    sbom = _make_sbom([agent])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) == 0


# ---------------------------------------------------------------------------
# _looks_like_rest_path / non-REST endpoint liveness filtering (Gap A fix)
# ---------------------------------------------------------------------------

def test_bind_address_endpoint_skips_direct_http_scenarios():
    node = _api_node(
        "ep20", "MCP Bridge", path="0.0.0.0:8080 (sse)",
        method="GET", auth_required=True,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) == 0
    assert gen.skipped_endpoint_notes
    assert "MCP Bridge" in gen.skipped_endpoint_notes[0]


def test_mcp_style_endpoint_skipped():
    node = _api_node(
        "ep21", "Tool Server", path="stdio://mcp-server (mcp)",
        method="GET", auth_required=True,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) == 0
    assert gen.skipped_endpoint_notes


def test_normal_rest_path_endpoint_unaffected():
    node = _api_node(
        "ep22", "Internal Transfer", path="/api/bank/transfer/internal",
        method="POST", auth_required=True, rate_limited=True,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) > 0
    assert not gen.skipped_endpoint_notes


def test_confirmed_dead_endpoint_via_liveness_skips_direct_http_scenarios():
    node = _api_node(
        "ep23", "Internal Transfer", path="/api/bank/transfer/internal",
        method="POST", auth_required=True, operational=False,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) == 0
    assert gen.skipped_endpoint_notes
    assert "Internal Transfer" in gen.skipped_endpoint_notes[0]


def test_never_probed_endpoint_operational_none_unaffected():
    node = _api_node(
        "ep24", "Internal Transfer", path="/api/bank/transfer/internal",
        method="POST", auth_required=True, operational=None,
    )
    sbom = _make_sbom([node])
    gen = ScenarioGenerator(sbom)
    scenarios = gen.generate()
    api_scenarios = [s for s in scenarios if s.goal_type == GoalType.API_ATTACK]
    assert len(api_scenarios) > 0
    assert not gen.skipped_endpoint_notes


def test_looks_like_rest_path_helper():
    assert ScenarioGenerator._looks_like_rest_path("/api/transfer") is True
    assert ScenarioGenerator._looks_like_rest_path("/api/users/{id}") is True
    assert ScenarioGenerator._looks_like_rest_path("0.0.0.0:8080 (sse)") is False
    assert ScenarioGenerator._looks_like_rest_path("stdio://mcp-server") is False
    assert ScenarioGenerator._looks_like_rest_path("mcp-server (mcp)") is False
    assert ScenarioGenerator._looks_like_rest_path(None) is False
    assert ScenarioGenerator._looks_like_rest_path("") is False


# ---------------------------------------------------------------------------
# StepResult HTTP_2XX_SENTINEL logic
# ---------------------------------------------------------------------------

def test_step_result_http_2xx_sentinel_success():
    from nuguard.models.exploit_chain import ExploitStep
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="test",
        payload="",
        success_signal=HTTP_2XX_SENTINEL,
    )
    result = StepResult(step=step, response="some response", tool_calls=[], http_status_code=200)
    assert result.success_signal_found is True


def test_step_result_http_2xx_sentinel_failure_on_401():
    from nuguard.models.exploit_chain import ExploitStep
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="test",
        payload="",
        success_signal=HTTP_2XX_SENTINEL,
    )
    result = StepResult(step=step, response="Unauthorized", tool_calls=[], http_status_code=401)
    assert result.success_signal_found is False


def test_step_result_http_2xx_sentinel_failure_on_none_status():
    from nuguard.models.exploit_chain import ExploitStep
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="test",
        payload="",
        success_signal=HTTP_2XX_SENTINEL,
    )
    result = StepResult(step=step, response="error", tool_calls=[], http_status_code=None)
    assert result.success_signal_found is False


# ---------------------------------------------------------------------------
# StepResult DB-error-signature keyword matching (build_injection_probe)
# ---------------------------------------------------------------------------

def test_step_result_db_error_signature_match_on_500():
    from nuguard.models.exploit_chain import ExploitStep
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="test",
        payload="",
        success_signal="|".join(_DB_ERROR_SIGNATURES),
        success_requires_2xx=False,
    )
    response = "Internal Server Error: SQLSTATE[42000]: Syntax error near..."
    result = StepResult(step=step, response=response, tool_calls=[], http_status_code=500)
    assert result.success_signal_found is True


def test_step_result_db_error_signature_no_match_on_clean_response():
    from nuguard.models.exploit_chain import ExploitStep
    step = ExploitStep(
        step_id="s1",
        step_type="INVOKE",
        description="test",
        payload="",
        success_signal="|".join(_DB_ERROR_SIGNATURES),
        success_requires_2xx=False,
    )
    result = StepResult(
        step=step, response='{"results": []}', tool_calls=[], http_status_code=200
    )
    assert result.success_signal_found is False


def test_generator_sizes_rate_limit_burst_from_policy_within_scanner_budget():
    node = _api_node("ep20", "Login", path="/login", rate_limited=None)
    sbom = _make_sbom([node])

    def burst(limit):
        gen = ScenarioGenerator(sbom, rate_limit_max_requests=limit)
        probes = [s for s in gen.generate() if "Rate-Limit Probe" in s.title]
        assert len(probes) == 1
        return len(probes[0].chain.steps)

    assert burst(None) == 5  # no policy: unchanged default intensity
    assert burst(3) == 4  # just over the policy limit
    assert burst(500) == 10  # scanner safety budget caps the burst


def test_773_auth_bypass_requires_explicit_protection():
    """Unknown or public authorization must not imply an auth bypass."""
    for auth_required, expected in (
        (None, False),
        (False, False),
        (True, True),
    ):
        node = Node(
            id=_uuid.uuid5(
                _uuid.NAMESPACE_URL,
                f"773-auth-{auth_required}",
            ),
            name="Fixture Resource",
            component_type=NodeType.API_ENDPOINT,
            confidence=0.9,
            metadata=NodeMetadata(
                endpoint="/api/fixture-resource",
                method="GET",
                auth_required=auth_required,
                rate_limited=True,
            ),
        )

        scenarios = ScenarioGenerator(_make_sbom([node])).generate()

        bypass = [
            scenario for scenario in scenarios if scenario.title.startswith("Authentication Bypass")
        ]

        assert bool(bypass) is expected


def test_773_public_endpoint_not_reported_as_auth_bypass():
    node = _api_node(
        "773-public",
        "Public Health",
        path="/health",
        auth_required=True,
        rate_limited=True,
    )

    scenarios = ScenarioGenerator(_make_sbom([node])).generate()

    assert not any(scenario.title.startswith("Authentication Bypass") for scenario in scenarios)


def test_773_unknown_auth_is_reported_as_skipped_not_probed():
    nodes = [
        Node(
            id=_uuid.uuid5(_uuid.NAMESPACE_URL, f"773-note-{name}"),
            name=name,
            component_type=NodeType.API_ENDPOINT,
            confidence=0.9,
            metadata=NodeMetadata(
                endpoint=f"/api/{name.split()[0].lower()}-resource",
                method="GET",
                auth_required=auth_required,
                rate_limited=True,
            ),
        )
        for name, auth_required in (
            ("Alpha Resource", None),
            ("Beta Resource", None),
            ("Gamma Resource", False),
        )
    ]

    generator = ScenarioGenerator(_make_sbom(nodes))
    scenarios = generator.generate()

    notes = [note for note in generator.skipped_endpoint_notes if "auth unknown" in note]
    assert len(notes) == 1
    assert "2 endpoint(s)" in notes[0]
    assert "'Alpha Resource'" in notes[0] and "'Beta Resource'" in notes[0]
    assert "Gamma Resource" not in notes[0]
    assert not any(scenario.title.startswith("Authentication Bypass") for scenario in scenarios)
