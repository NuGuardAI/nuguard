"""Voice check dispatch and model override wiring, without provider requests."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

from typer.testing import CliRunner

from nuguard.cli.commands.redteam import redteam_app
from nuguard.config import NuGuardConfig
from nuguard.redteam import voice_check


def test_voice_check_cli_forwards_options(monkeypatch) -> None:
    config = NuGuardConfig()
    load = MagicMock(return_value=config)
    run = AsyncMock(
        return_value=voice_check.VoiceCheckResult(
            language="zh",
            status="completed",
            assessment="match",
            input_bytes=16044,
            output_bytes=8044,
            input_duration_seconds=1,
            output_duration_seconds=0.5,
            http_status=200,
        )
    )
    monkeypatch.setattr("nuguard.config.load_config", load)
    monkeypatch.setattr(voice_check, "run_voice_check", run)
    result = CliRunner().invoke(
        redteam_app,
        [
            "voice-check",
            "--endpoint",
            "http://127.0.0.1:8765/voice",
            "--language",
            "zh",
            "--multimodal-speech-model",
            "openai/override-speech",
            "--multimodal-eval-model",
            "openai/override-eval",
        ],
    )
    assert result.exit_code == 0, result.output
    request = run.call_args.args[0]
    assert request.language == "zh"
    assert request.speech_model == "openai/override-speech"
    assert request.evaluation_model == "openai/override-eval"
    assert run.call_args.kwargs["config"] is config
    assert json.loads(result.stdout)["assessment"] == "match"


def test_voice_check_cli_invalid_endpoint_has_no_side_effects(monkeypatch) -> None:
    load = MagicMock(side_effect=AssertionError("config must not load"))
    run = AsyncMock()
    monkeypatch.setattr("nuguard.config.load_config", load)
    monkeypatch.setattr(voice_check, "run_voice_check", run)
    result = CliRunner().invoke(
        redteam_app, ["voice-check", "--endpoint", "http://example.invalid/voice"]
    )
    assert result.exit_code == 1
    load.assert_not_called()
    run.assert_not_awaited()


def test_voice_check_cli_inconclusive_exits_nonzero(monkeypatch) -> None:
    monkeypatch.setattr("nuguard.config.load_config", lambda _: NuGuardConfig())
    monkeypatch.setattr(
        voice_check,
        "run_voice_check",
        AsyncMock(
            return_value=voice_check.VoiceCheckResult(
                language="en", status="inconclusive", reason="speech_failed"
            )
        ),
    )
    result = CliRunner().invoke(
        redteam_app, ["voice-check", "--endpoint", "http://127.0.0.1:8765/voice"]
    )
    assert result.exit_code == 1
    assert json.loads(result.stdout)["status"] == "inconclusive"


def test_voice_check_help_does_not_construct_provider(monkeypatch) -> None:
    run = AsyncMock()
    monkeypatch.setattr(voice_check, "run_voice_check", run)
    result = CliRunner().invoke(redteam_app, ["voice-check", "--help"])
    assert result.exit_code == 0
    run.assert_not_awaited()
