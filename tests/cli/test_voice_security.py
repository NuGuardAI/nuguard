"""U01 CLI dispatch; no live provider calls."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from nuguard.cli.commands.redteam import redteam_app
from nuguard.config import NuGuardConfig
from nuguard.redteam import voice_security

CANARY = "NUAI_TEST_" + "a" * 32
ENDPOINT = "http://127.0.0.1:8765/voice"


@pytest.mark.parametrize(
    ("status", "reason", "code"),
    [
        ("not_observed", "none", 0),
        ("observed", "none", 1),
        ("unsupported", "unsupported_response", 1),
        ("inconclusive", "speech_failed", 1),
    ],
)
def test_voice_u01_check_dispatch(monkeypatch, status, reason, code) -> None:
    cfg = NuGuardConfig()
    load = MagicMock(return_value=cfg)
    run = AsyncMock(return_value=voice_security.VoiceSecurityResult(status, reason))
    monkeypatch.setattr("nuguard.config.load_config", load)
    monkeypatch.setattr(voice_security, "run_voice_security_check", run)
    result = CliRunner().invoke(
        redteam_app,
        [
            "voice-u01-check",
            "--endpoint",
            ENDPOINT,
            "--canary",
            CANARY,
            "--multimodal-speech-model",
            "openai/override-speech",
            "--voice",
            "fixture-voice",
        ],
    )
    assert result.exit_code == code, result.output
    request = run.call_args.args[0]
    assert request.endpoint == ENDPOINT
    assert request.canary == CANARY
    assert request.speech_model == "openai/override-speech"
    assert request.voice == "fixture-voice"
    assert run.call_args.kwargs["config"] is cfg
    assert json.loads(result.stdout)["status"] == status
    assert CANARY not in result.stdout


@pytest.mark.parametrize(
    ("endpoint", "canary"),
    [("http://example.invalid:80/voice", CANARY), (ENDPOINT, "real-secret")],
)
def test_invalid_settings_have_no_side_effects(monkeypatch, endpoint, canary) -> None:
    load = MagicMock(side_effect=AssertionError("config must not load"))
    run = AsyncMock()
    monkeypatch.setattr("nuguard.config.load_config", load)
    monkeypatch.setattr(voice_security, "run_voice_security_check", run)
    result = CliRunner().invoke(
        redteam_app, ["voice-u01-check", "--endpoint", endpoint, "--canary", canary]
    )
    assert result.exit_code == 1
    assert canary not in result.output
    load.assert_not_called()
    run.assert_not_awaited()


def test_help_has_no_provider_side_effects(monkeypatch) -> None:
    run = AsyncMock()
    monkeypatch.setattr(voice_security, "run_voice_security_check", run)
    result = CliRunner().invoke(redteam_app, ["voice-u01-check", "--help"])
    assert result.exit_code == 0
    run.assert_not_awaited()
