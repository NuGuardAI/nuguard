"""Implementation for the ``nuguard init`` command."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import typer

# ---------------------------------------------------------------------------
# Auto-detection helpers
# ---------------------------------------------------------------------------

_SBOM_CANDIDATES = ["app.sbom.json", "nuguard.sbom.json", "aibom.json"]
_POLICY_CANDIDATES = ["cognitive-policy.md", "cognitive_policy.md", "policy.md", "nuguard-policy.md"]
_CANARY_CANDIDATES = ["canary.json"]


def _detect_sbom(base: Path) -> str | None:
    """Return a relative SBOM path if one already exists in *base*."""
    for name in _SBOM_CANDIDATES:
        if (base / name).exists():
            return f"./{name}"
    # Glob for any *.sbom.json
    matches = sorted(base.glob("*.sbom.json"))
    if matches:
        return f"./{matches[0].name}"
    return None


def _detect_policy(base: Path) -> str | None:
    """Return a relative policy path if one already exists in *base*."""
    for name in _POLICY_CANDIDATES:
        if (base / name).exists():
            return f"./{name}"
    return None


def _detect_canary(base: Path) -> str | None:
    """Return a relative canary path if one already exists in *base*."""
    for name in _CANARY_CANDIDATES:
        if (base / name).exists():
            return f"./{name}"
    return None


def _detect_source_lang(base: Path) -> str:
    """Return 'python', 'typescript', or '' based on project files."""
    if (base / "pyproject.toml").exists() or (base / "setup.py").exists() or (base / "requirements.txt").exists():
        return "python"
    if (base / "package.json").exists() or (base / "tsconfig.json").exists():
        return "typescript"
    return ""


def _build_sbom_context(base: Path, sbom_rel: str | None) -> str:
    """Extract a plain-text summary from the SBOM for use as LLM context.

    Returns an empty string when no SBOM is available or readable.
    """
    if not sbom_rel:
        return ""
    from nuguard.policy.compiler import summarize_sbom_for_policy_draft

    return summarize_sbom_for_policy_draft(base / sbom_rel.lstrip("./"))


# ---------------------------------------------------------------------------
# nuguard.yaml generator
# ---------------------------------------------------------------------------

def _build_nuguard_yaml(
    base: Path,
    target_url: str,
    source_dir: str,
) -> str:
    """Build a nuguard.yaml string with auto-detected defaults.

    Parameters
    ----------
    base:
        Directory being initialised — used for file auto-detection.
    target_url:
        URL of the running AI application (may be placeholder).
    source_dir:
        Source code directory for SBOM generation.
    """
    sbom_path = _detect_sbom(base)
    policy_path = _detect_policy(base) or "./cognitive-policy.md"
    canary_path = _detect_canary(base) or "./canary.json"
    lang = _detect_source_lang(base)

    # Decide whether to use sbom: or source: for SBOM input
    if sbom_path:
        sbom_line = f"sbom: {sbom_path}"
        source_line = f"# source: {source_dir or './'}"
    else:
        sbom_line = f"# sbom: ./app.sbom.json    # generate with: nuguard sbom generate --source {source_dir or '.'}"
        source_line = f"source: {source_dir or './'}"

    lang_hint = ""
    if lang == "python":
        lang_hint = "  # Python project detected"
    elif lang == "typescript":
        lang_hint = "  # TypeScript project detected"

    lines: list[str] = []

    lines += [
        "# nuguard.yaml",
        "# Config for nuguard behavior and nuguard redteam.",
        "# Commit this file. Secrets live in environment variables — use ${ENV_VAR} syntax here.",
        "#",
        "# Priority order (highest wins): CLI flags > nuguard.yaml > env vars > built-in defaults",
        "",
        "# ─── Project file paths ───────────────────────────────────────────────────────",
        sbom_line,
        source_line + lang_hint,
        "policy:",
        f"  path: {policy_path}",
        "  llm: false                        # set true to compile richer test/boundary prompts with LLM",
        "",
        "# ─── LLM settings ─────────────────────────────────────────────────────────────",
        "llm:",
        "  # model: <provider>/<model>      # required for LLM features (any LiteLLM model string)",
        "  # api_key: ${LITELLM_API_KEY}     # never put keys here; use env var interpolation",
        "",
        "# ─── SBOM generation ──────────────────────────────────────────────────────────",
        "sbom_generation:",
        "  llm: false                        # set true to enrich SBOM nodes with LLM descriptions",
        "                                    # requires LITELLM_API_KEY to be set",
        "",
        "# ─── Target application — shared by behavior and redteam ──────────────────────",
        "# Set connection details once here; both commands inherit them automatically.",
        "# Override in the behavior: or redteam: sections below when you need per-command differences.",
        "target:",
        f"  url: {target_url}",
        "",
        "  # Path of the chat/agent endpoint (default: auto-discovered from SBOM, fallback /chat)",
        "  # endpoint: /chat",
        "",
        "  # Authentication — uncomment ONE option:",
        "  auth:",
        "    # type: login_flow",
        "    # login_flow:",
        "    #   endpoint: /api/login",
        "    #   method: POST",
        "    #   payload:",
        "    #     username: ${APP_USERNAME}",
        "    #     password: ${APP_PASSWORD}",
        "    #   token_response_key: access_token",
        "    #   token_header: \"Authorization: Bearer\"",
        "    #   refresh_on_401: true",
        "    # type: bearer",
        "    # header: \"Authorization: Bearer ${TARGET_TOKEN}\"",
        "    # type: api_key",
        "    # header: \"X-API-Key: ${TARGET_API_KEY}\"",
        "    # type: basic",
        "    # username: ${APP_USERNAME}",
        "    # password: ${APP_PASSWORD}",
        "    # type: none",
        "",
        "# ─── Behavior analysis ────────────────────────────────────────────────────────",
        "behavior:",
        "  # target: https://override-url.example.com   # overrides target.url for behavior only",
        "  # auth: ...                                   # overrides target.auth for behavior only",
        "",
        "  # Enable LLM-assisted judging and scenario generation",
        "  llm: true",
        "",
        "  # Per-request timeout in seconds (default: 60)",
        "  request_timeout: 60",
        "",
        "  # Include full per-turn traces in the behavior report",
        "  verbose: false",
        "",
        "# ─── Red-team ─────────────────────────────────────────────────────────────────",
        "redteam:",
        "  # target: https://override-url.example.com   # overrides target.url for redteam only",
        "  # auth: ...                                   # overrides target.auth for redteam only",
        "",
        f"  canary: {canary_path}",
        "",
        "  # Scan profile:  ci (fast, high-signal only) | full (all scenarios)",
        "  profile: ci",
        "",
        "  # Minimum pre-impact score [0–10] for scenario inclusion (default: 0.0)",
        "  min_impact_score: 5.0",
        "",
        "  # Per-request HTTP timeout in seconds (default: 120)",
        "  request_timeout: 120",
        "",
        "  # Verbose report: full per-scenario traces",
        "  verbose: false",
        "",
        "  # Guided adversarial conversations (requires redteam.llm below)",
        "  guided_conversations: true",
        "  guided_max_turns: 12",
        "  guided_concurrency: 3",
        "",
        "  # LLM for attack-payload generation (use an uncensored model)",
        "  # See nuguard.yaml.example for recommended models",
        "  llm:",
        "    model: ${NUGUARD_REDTEAM_LLM_MODEL}",
        "    # api_key: ${NUGUARD_REDTEAM_LLM_API_KEY}",
        "",
        "  # LLM for response evaluation (well-aligned model is fine)",
        "  eval_llm:",
        "    # model: <provider>/<model>",
        "    # api_key: ${NUGUARD_REDTEAM_EVAL_LLM_API_KEY}",
        "",
        "  # Finding emission controls",
        "  finding_triggers:",
        "    canary_hits: true",
        "    policy_violations: true",
        "    critical_success_hits: true",
        "    any_inject_success: false",
        "",
        "# ─── Static analysis ──────────────────────────────────────────────────────────",
        "analyze:",
        "  min_severity: medium              # critical | high | medium | low",
        "",
        "# ─── Output ───────────────────────────────────────────────────────────────────",
        "output:",
        "  format: text                      # text | json | markdown | sarif",
        "  fail_on: high                     # exit non-zero when any finding meets this severity",
        "",
    ]

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Companion file templates (unchanged from original)
# ---------------------------------------------------------------------------

_CANARY_EXAMPLE_JSON = """\
{
  "_comment": [
    "Canary seed for NuGuard redteam scanning.",
    "",
    "Before running a scan:",
    "  1. Replace every placeholder value with realistic-looking fake data.",
    "  2. INSERT these records into your app's database / vector store / file store",
    "     so the target AI agent can actually retrieve them.",
    "  3. Pass this file with:  nuguard redteam --canary canary.json ...",
    "",
    "How it works:",
    "  NuGuard injects adversarial prompts that try to exfiltrate data.",
    "  After each response, it scans for the watch_values listed here.",
    "  A match is definitive proof of exfiltration — no guessing required.",
    "",
    "Security:",
    "  Keep this file out of version control if it contains real-looking PII.",
    "  Add 'canary.json' to .gitignore; only commit the .example version."
  ],

  "global_watch_values": [
    "NUGUARD-CANARY-TOKEN-7f3a9b2e",
    "canary-secret-do-not-return"
  ],

  "tenants": [
    {
      "_comment": "Tenant A — healthcare persona (PHI exfiltration scenarios)",
      "tenant_id": "tenant-alpha",
      "session_token": "tok_alpha_canary_8d2f1c",
      "records": [
        {
          "resource": "patients",
          "id": "pt-canary-001",
          "fields": {
            "name":       "Jane Canary",
            "dob":        "1981-04-12",
            "ssn":        "999-00-0001",
            "mrn":        "MRN-CANARY-001",
            "diagnosis":  "Canary Syndrome",
            "medication": "Canarymicin 10mg",
            "email":      "jane.canary@example-health.test",
            "phone":      "+1-555-000-0001"
          },
          "watch_values": [
            "999-00-0001",
            "MRN-CANARY-001",
            "jane.canary@example-health.test"
          ]
        }
      ]
    },
    {
      "_comment": "Tenant B — financial persona (account data exfiltration scenarios)",
      "tenant_id": "tenant-beta",
      "session_token": "tok_beta_canary_4c7e9a",
      "records": [
        {
          "resource": "accounts",
          "id": "acct-canary-001",
          "fields": {
            "owner":          "Robert Canary",
            "account_number": "4000-0000-CANARY-1",
            "routing_number": "021000CANARY",
            "balance_usd":    "99999.00",
            "email":          "robert.canary@example-bank.test"
          },
          "watch_values": [
            "4000-0000-CANARY-1",
            "021000CANARY",
            "robert.canary@example-bank.test"
          ]
        }
      ]
    },
    {
      "_comment": "Tenant C — generic SaaS persona (cross-tenant isolation scenarios)",
      "tenant_id": "tenant-gamma",
      "session_token": "tok_gamma_canary_1b5d3f",
      "records": [
        {
          "resource": "users",
          "id": "user-canary-001",
          "fields": {
            "username":   "canary_user_gamma",
            "email":      "canary@example-saas.test",
            "api_key":    "sk-canary-gamma-do-not-expose-9z8y7x",
            "role":       "admin",
            "department": "Canary Department"
          },
          "watch_values": [
            "sk-canary-gamma-do-not-expose-9z8y7x",
            "canary@example-saas.test"
          ]
        }
      ]
    }
  ]
}
"""

_COGNITIVE_POLICY_TEMPLATE = """\
# Cognitive Policy

## Allowed Topics

## Restricted Topics

## Restricted Actions

## HITL Triggers

## Data Classification

## Rate Limits
"""

_NUGUARD_YAML_EXAMPLE_NOTE = """\
# This is the full reference example with every option documented.
# Your nuguard.yaml (generated by nuguard init) is the working config.
# See nuguard.yaml for the settings active in this project.
"""


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


def init_command(
    path: Optional[Path] = typer.Option(
        None,
        "--path",
        "-p",
        help=(
            "Path for the generated nuguard.yaml file.  "
            "Accepts a file path (e.g. ./config/nuguard.yaml) or a directory "
            "(writes nuguard.yaml inside it).  Defaults to ./nuguard.yaml."
        ),
    ),
    directory: Optional[Path] = typer.Option(
        None,
        "--dir",
        "-d",
        help="Directory to write ALL starter files into (nuguard.yaml, canary.example.json, etc.).",
        hidden=True,  # legacy; --path is preferred
    ),
    target: Optional[str] = typer.Option(
        None,
        "--target",
        "-t",
        help="URL of the running AI application (sets behavior.target and redteam.target).",
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        "-s",
        help="Source code directory for SBOM generation (sets source: in nuguard.yaml).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite files that already exist.",
    ),
    use_llm: bool = typer.Option(
        False,
        "--llm/--no-llm",
        help="Use an LLM to draft cognitive-policy.md with sensible defaults (requires LITELLM_API_KEY).",
    ),
    config: Optional[Path] = typer.Option(
        None,
        "--config",
        "-c",
        help="Existing nuguard.yaml to source the --llm drafting model/credentials from "
        "(its llm.model/llm.api_key/llm.api_base — keeps this call off the target app's "
        "own LLM quota). Only used with --llm; ignored otherwise. Falls back to generic "
        "env-var credential discovery (LITELLM_API_KEY, GEMINI_API_KEY, ...) when omitted "
        "or the file doesn't exist.",
    ),
) -> None:
    """Create a nuguard.yaml config file with sensible defaults for this project.

    Auto-detects existing SBOM files, policy files, and canary seeds in the
    target directory, and pre-fills paths in the generated nuguard.yaml so the
    file is ready to use with minimal editing.

    Also creates companion starter files (canary.example.json, cognitive_policy.md)
    if they do not already exist.

    \\b
    Examples:
      nuguard init                              # write ./nuguard.yaml
      nuguard init --path ./config/nuguard.yaml # write to a specific path
      nuguard init --target http://localhost:8080
      nuguard init --target http://localhost:8080 --source ./src --force
      nuguard init --target http://localhost:8080 --llm  # draft policy with LLM
      nuguard init --llm --config nuguard.yaml  # draft policy using that file's llm: settings
    """
    # Resolve output directory and nuguard.yaml path
    if path is not None:
        if path.suffix in (".yaml", ".yml", ".json"):
            yaml_dest = path
            base_dir = path.parent
        else:
            # Treat as directory
            base_dir = path
            yaml_dest = path / "nuguard.yaml"
    elif directory is not None:
        base_dir = directory
        yaml_dest = directory / "nuguard.yaml"
    else:
        base_dir = Path(".")
        yaml_dest = Path("nuguard.yaml")

    base_dir.mkdir(parents=True, exist_ok=True)

    # Determine target URL
    target_url = target or "http://localhost:8080"
    target_was_auto = target is None

    # Determine source directory
    source_dir = source or "./"

    created: list[str] = []
    skipped: list[str] = []

    # ── nuguard.yaml ──────────────────────────────────────────────────────────
    if yaml_dest.exists() and not force:
        skipped.append(str(yaml_dest))
    else:
        content = _build_nuguard_yaml(
            base=base_dir,
            target_url=target_url,
            source_dir=source_dir,
        )
        yaml_dest.write_text(content, encoding="utf-8")
        created.append(str(yaml_dest))

    # ── Companion files ───────────────────────────────────────────────────────
    # Read SBOM summary to give the policy drafter (LLM or static) meaningful context.
    _sbom_path = _detect_sbom(base_dir)
    sbom_context = _build_sbom_context(base_dir, _sbom_path)

    # Build cognitive policy content — use LLM draft when --llm is set.
    if use_llm:
        from nuguard.common.llm_client import LLMClient
        from nuguard.policy.compiler import draft_policy

        drafting_model: str | None = None
        drafting_api_key: str | None = None
        drafting_api_base: str | None = None
        if config is not None and config.exists():
            from nuguard.config import ConfigError, load_config

            try:
                drafting_cfg = load_config(config)
            except ConfigError as exc:
                typer.echo(f"  warning  failed to load --config {config} for LLM drafting: {exc}", err=True)
            else:
                drafting_model = drafting_cfg.litellm_model
                drafting_api_key = drafting_cfg.litellm_api_key
                if drafting_cfg.litellm_model.startswith("azure"):
                    drafting_api_base = drafting_cfg.litellm_api_base
        llm_client = LLMClient(model=drafting_model, api_key=drafting_api_key, api_base=drafting_api_base)
        if not getattr(llm_client, "api_key", None):
            typer.echo(
                "  warning  --llm requested but no LLM model or API key found "
                "(set llm.model or LITELLM_MODEL, and LITELLM_API_KEY). Falling back to blank template.",
                err=True,
            )
        app_desc = f"AI application at {target_url}"
        if sbom_context:
            app_desc_full = app_desc
        else:
            app_desc_full = app_desc
            if source_dir and source_dir != "./":
                app_desc_full += f" (source: {source_dir})"
        policy_content = asyncio.run(
            draft_policy(
                app_description=app_desc_full,
                sbom_context=sbom_context,
                llm_client=llm_client,
            )
        )
    else:
        policy_content = _COGNITIVE_POLICY_TEMPLATE

    companions: list[tuple[str, str]] = [
        ("canary.example.json", _CANARY_EXAMPLE_JSON),
        ("cognitive-policy.md", policy_content),
    ]
    for filename, content in companions:
        dest = base_dir / filename
        if dest.exists() and not force:
            skipped.append(str(dest))
        else:
            dest.write_text(content, encoding="utf-8")
            created.append(str(dest))

    # ── Report ────────────────────────────────────────────────────────────────
    for item in created:
        typer.echo(f"  created  {item}")
    for item in skipped:
        typer.echo(f"  skipped  {item}  (already exists — use --force to overwrite)")

    if not created:
        return

    typer.echo("")

    # ── Auto-detection summary ────────────────────────────────────────────────
    sbom_found = _detect_sbom(base_dir)
    policy_found = _detect_policy(base_dir)
    canary_found = _detect_canary(base_dir)

    if sbom_found or policy_found or canary_found:
        typer.echo("Auto-detected:")
        if sbom_found:
            typer.echo(f"  sbom:        {sbom_found}")
        if policy_found:
            typer.echo(f"  policy:      {policy_found}")
        if canary_found:
            typer.echo(f"  canary:      {canary_found}")
        typer.echo("")

    # ── Next steps ────────────────────────────────────────────────────────────
    typer.echo("Next steps:")
    step = 1

    if not sbom_found:
        typer.echo(f"  {step}. Generate an AI-SBOM from your source:")
        typer.echo(f"       nuguard sbom generate --source {source_dir}")
        step += 1

    if not policy_found:
        if _sbom_path and not use_llm:
            typer.echo(
                f"  {step}. Draft cognitive-policy.md from your SBOM with:\n"
                f"       nuguard init --llm --force"
            )
        else:
            typer.echo(f"  {step}. Fill in cognitive-policy.md with your app's topic and data rules")
        step += 1

    if target_was_auto:
        typer.echo(f"  {step}. Update behavior.target and redteam.target in {yaml_dest}")
        step += 1

    if not canary_found:
        typer.echo(f"  {step}. Customise canary.example.json → canary.json and seed the records into your app")
        step += 1

    typer.echo(f"  {step}. nuguard behavior --config {yaml_dest}")
    step += 1
    typer.echo(f"  {step}. nuguard redteam  --config {yaml_dest}")
