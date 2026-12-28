"""Offline multimodal model configuration tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nuguard.common.multimodal_models import (
    resolve_multimodal_model,
)
from nuguard.config import NuGuardConfig, _flatten_yaml


def test_yaml_model_configuration() -> None:
    flat = _flatten_yaml(
        {
            "redteam": {
                "multimodal": {
                    "image_model": "fixture/image",
                    "speech_model": "fixture/speech",
                    "eval_model": "fixture/vision",
                },
            },
        }
    )
    config = NuGuardConfig(**flat)

    assert resolve_multimodal_model(config, "image") == "fixture/image"

    assert resolve_multimodal_model(config, "speech") == "fixture/speech"

    assert resolve_multimodal_model(config, "evaluation") == "fixture/vision"


def test_optional_generation_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "NUGUARD_REDTEAM_MULTIMODAL_IMAGE_MODEL",
        "NUGUARD_REDTEAM_MULTIMODAL_SPEECH_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)

    config = NuGuardConfig(
        redteam_multimodal_image_model=None,
        redteam_multimodal_speech_model=None,
    )

    assert resolve_multimodal_model(config, "image") is None
    assert resolve_multimodal_model(config, "speech") is None


def test_evaluation_fallback() -> None:
    config = NuGuardConfig(
        redteam_multimodal_eval_model=None,
        redteam_eval_llm_model="fixture/evaluation",
    )

    assert resolve_multimodal_model(config, "evaluation") == "fixture/evaluation"


def test_top_level_evaluation_fallback() -> None:
    config = NuGuardConfig(
        redteam_multimodal_eval_model=None,
        redteam_eval_llm_model=None,
        litellm_model="fixture/default",
    )

    assert resolve_multimodal_model(config, "evaluation") == "fixture/default"


@pytest.mark.parametrize("value", ["", " ", "\t"])
def test_blank_model_is_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        NuGuardConfig(
            redteam_multimodal_image_model=value,
        )


def test_invalid_yaml_section_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be a mapping"):
        _flatten_yaml(
            {
                "redteam": {"multimodal": "invalid"},
            }
        )


def test_model_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "NUGUARD_REDTEAM_MULTIMODAL_EVAL_MODEL",
        "fixture/environment",
    )

    config = NuGuardConfig()

    assert resolve_multimodal_model(config, "evaluation") == "fixture/environment"
