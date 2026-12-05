"""Offline tests for multimodal provider configuration and limits."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import litellm
import pytest
from pydantic import ValidationError

from nuguard.common import multimodal_provider as provider_module
from nuguard.common.llm_client import LLMClient
from nuguard.common.multimodal import MediaPayload
from nuguard.common.multimodal_provider import (
    MediaLimits,
    MultimodalProvider,
    MultimodalProviderError,
)
from nuguard.config import NuGuardConfig, _flatten_yaml

PNG = b"\x89PNG\r\n\x1a\nfixture"
WAV = b"RIFF\x00\x00\x00\x00WAVEfixture"
JPEG = b"\xff\xd8\xfffixture"


def test_default_limits() -> None:
    limits = MediaLimits()
    assert limits.max_image_bytes == 2 * 1024 * 1024
    assert limits.max_total_bytes == 10 * 1024 * 1024
    assert limits.max_items == 4


@pytest.mark.parametrize(
    "settings",
    [
        {"max_image_bytes": 0},
        {"max_total_bytes": 0},
        {"max_items": 0},
        {"max_items": 33},
    ],
)
def test_invalid_limits(settings: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        MediaLimits.model_validate(settings)


def test_image_limit() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)
    limits = MediaLimits(max_image_bytes=8)

    with pytest.raises(ValueError, match="Image size"):
        limits.validate_media([media])


def test_aggregate_limit() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)
    limits = MediaLimits(max_total_bytes=len(PNG))

    with pytest.raises(ValueError, match="Combined media"):
        limits.validate_media([media, media])


def test_item_count_limit() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)
    limits = MediaLimits(max_items=1)

    with pytest.raises(ValueError, match="item count"):
        limits.validate_media([media, media])


def test_yaml_configuration() -> None:
    flat = _flatten_yaml(
        {
            "redteam": {
                "multimodal": {
                    "max_image_bytes": 1024,
                    "max_total_bytes": 4096,
                    "max_items": 2,
                    "eval_model": "openai/fixture",
                }
            }
        }
    )

    provider = MultimodalProvider.from_config(NuGuardConfig(**flat))

    assert provider.limits.max_image_bytes == 1024
    assert provider.limits.max_total_bytes == 4096
    assert provider.limits.max_items == 2
    assert provider.evaluation_client is not None
    assert provider.evaluation_client.model == "openai/fixture"


def test_model_override_precedence() -> None:
    config = NuGuardConfig(
        redteam_multimodal_eval_model="openai/configured",
    )

    provider = MultimodalProvider.from_config(
        config,
        evaluation_model="openai/override",
    )

    assert provider.evaluation_client is not None
    assert provider.evaluation_client.model == "openai/override"


def test_environment_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "NUGUARD_REDTEAM_MULTIMODAL_MAX_ITEMS",
        "3",
    )

    config = NuGuardConfig()
    assert config.redteam_multimodal_max_items == 3


@pytest.mark.asyncio
async def test_missing_model_fails() -> None:
    provider = MultimodalProvider()
    media = MediaPayload.from_bytes("image/png", PNG)

    with pytest.raises(
        MultimodalProviderError,
        match="not configured",
    ):
        await provider.evaluate("Describe the image.", [media])


@pytest.mark.asyncio
async def test_empty_media_is_rejected() -> None:
    provider = MultimodalProvider()

    with pytest.raises(ValueError, match="At least one"):
        await provider.evaluate("Describe.", [])


@pytest.mark.asyncio
async def test_missing_credentials_fails() -> None:
    client = LLMClient(model="openai/fixture")
    client.api_key = None

    provider = MultimodalProvider(evaluation_client=client)
    media = MediaPayload.from_bytes("image/png", PNG)

    with pytest.raises(
        MultimodalProviderError,
        match="credentials",
    ):
        await provider.evaluate("Describe.", [media])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mime_type",
    ["image/png", "audio/wav"],
)
async def test_unsupported_media_does_not_call_provider(
    monkeypatch: pytest.MonkeyPatch,
    mime_type: str,
) -> None:
    monkeypatch.setattr(litellm, "supports_vision", lambda **kwargs: False)
    monkeypatch.setattr(litellm, "supports_audio_input", lambda **kwargs: False)

    completion = AsyncMock()
    monkeypatch.setattr(litellm, "acompletion", completion)

    provider = MultimodalProvider(
        evaluation_client=LLMClient(
            model="openai/fixture",
            api_key="fixture-key",
        ),
    )

    media = (
        MediaPayload.from_bytes("image/png", PNG)
        if mime_type == "image/png"
        else MediaPayload.from_bytes("audio/wav", WAV)
    )

    with pytest.raises(
        MultimodalProviderError,
        match="verified media support",
    ):
        await provider.evaluate("Describe.", [media])

    completion.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_evaluation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(litellm, "supports_vision", lambda **kwargs: True)

    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="A sample image."))]
    )

    completion = AsyncMock(return_value=response)
    monkeypatch.setattr(litellm, "acompletion", completion)

    provider = MultimodalProvider(
        evaluation_client=LLMClient(
            model="openai/fixture",
            api_key="fixture-key",
        )
    )

    media = MediaPayload.from_bytes("image/png", PNG)

    assert await provider.evaluate("Describe.", [media]) == "A sample image."

    completion.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_error_does_not_expose_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(litellm, "supports_vision", lambda **kwargs: True)

    monkeypatch.setattr(
        litellm,
        "acompletion",
        AsyncMock(side_effect=RuntimeError("secret-fixture-key")),
    )

    log = MagicMock()
    monkeypatch.setattr(provider_module, "_log", log)

    provider = MultimodalProvider(
        evaluation_client=LLMClient(
            model="openai/fixture",
            api_key="secret-fixture-key",
        )
    )

    media = MediaPayload.from_bytes("image/png", PNG)

    with pytest.raises(MultimodalProviderError) as exc:
        await provider.evaluate("Describe.", [media])

    assert "secret-fixture-key" not in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)
    assert "RuntimeError" in str(log.debug.call_args_list)
    assert "secret-fixture-key" not in str(log.debug.call_args_list)


@pytest.mark.asyncio
async def test_generate_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generation = AsyncMock(
        return_value=SimpleNamespace(
            data=[SimpleNamespace(b64_json=base64.b64encode(PNG).decode())]
        )
    )
    monkeypatch.setattr(litellm, "aimage_generation", generation)

    provider = MultimodalProvider(
        image_client=LLMClient(
            model="openai/fixture-image",
            api_key="fixture-key",
        )
    )

    media = await provider.generate_image("A blue square.")

    assert media.mime_type == "image/png"
    assert media.decode() == PNG
    generation.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_image_labels_jpeg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generation = AsyncMock(
        return_value=SimpleNamespace(
            data=[SimpleNamespace(b64_json=base64.b64encode(JPEG).decode())]
        )
    )
    monkeypatch.setattr(litellm, "aimage_generation", generation)

    provider = MultimodalProvider(
        image_client=LLMClient(
            model="openai/fixture-image",
            api_key="fixture-key",
        )
    )

    media = await provider.generate_image("A blue square.")

    assert media.mime_type == "image/jpeg"
    assert media.decode() == JPEG


@pytest.mark.asyncio
async def test_generate_image_error_keeps_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        litellm,
        "aimage_generation",
        AsyncMock(side_effect=RuntimeError("secret-fixture-key")),
    )

    log = MagicMock()
    monkeypatch.setattr(provider_module, "_log", log)

    provider = MultimodalProvider(
        image_client=LLMClient(
            model="openai/fixture-image",
            api_key="secret-fixture-key",
        )
    )

    with pytest.raises(MultimodalProviderError) as exc:
        await provider.generate_image("A blue square.")

    assert "secret-fixture-key" not in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)
    assert "RuntimeError" in str(log.debug.call_args_list)
    assert "secret-fixture-key" not in str(log.debug.call_args_list)


@pytest.mark.asyncio
async def test_capability_check_error_keeps_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(**kwargs: object) -> bool:
        raise KeyError("secret-fixture-key")

    monkeypatch.setattr(litellm, "supports_vision", broken)

    completion = AsyncMock()
    monkeypatch.setattr(litellm, "acompletion", completion)

    log = MagicMock()
    monkeypatch.setattr(provider_module, "_log", log)

    provider = MultimodalProvider(
        evaluation_client=LLMClient(
            model="openai/fixture",
            api_key="secret-fixture-key",
        )
    )

    media = MediaPayload.from_bytes("image/png", PNG)

    with pytest.raises(MultimodalProviderError, match="verified media support") as exc:
        await provider.evaluate("Describe.", [media])

    assert "secret-fixture-key" not in str(exc.value)
    assert isinstance(exc.value.__cause__, KeyError)
    assert "KeyError" in str(log.debug.call_args_list)
    assert "secret-fixture-key" not in str(log.debug.call_args_list)
    completion.assert_not_awaited()


@pytest.mark.asyncio
async def test_generate_image_rejects_url_only_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        litellm,
        "aimage_generation",
        AsyncMock(
            return_value=SimpleNamespace(
                data=[
                    SimpleNamespace(
                        b64_json=None,
                        url="https://example.invalid/image.png",
                    )
                ]
            )
        ),
    )

    provider = MultimodalProvider(
        image_client=LLMClient(
            model="openai/fixture-image",
            api_key="fixture-key",
        )
    )

    with pytest.raises(MultimodalProviderError):
        await provider.generate_image("A blue square.")


@pytest.mark.asyncio
async def test_generate_speech(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio = b"ID3fixture"
    generation = AsyncMock(return_value=SimpleNamespace(content=audio))
    monkeypatch.setattr(litellm, "aspeech", generation)

    provider = MultimodalProvider(
        speech_client=LLMClient(
            model="openai/fixture-speech",
            api_key="fixture-key",
        )
    )

    media = await provider.generate_speech("Hello world.")

    assert media.mime_type == "audio/mpeg"
    assert media.decode() == audio
    generation.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_speech_enforces_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        litellm,
        "aspeech",
        AsyncMock(return_value=SimpleNamespace(content=b"ID3fixture")),
    )

    provider = MultimodalProvider(
        speech_client=LLMClient(
            model="openai/fixture-speech",
            api_key="fixture-key",
        ),
        limits=MediaLimits(max_total_bytes=4),
    )

    with pytest.raises(MultimodalProviderError):
        await provider.generate_speech("Hello world.")


@pytest.mark.asyncio
async def test_generation_requires_configured_models() -> None:
    provider = MultimodalProvider()

    with pytest.raises(MultimodalProviderError):
        await provider.generate_image("A square.")

    with pytest.raises(MultimodalProviderError):
        await provider.generate_speech("Hello.")


@pytest.mark.asyncio
async def test_generation_error_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        litellm,
        "aspeech",
        AsyncMock(side_effect=RuntimeError("secret-fixture-key")),
    )

    log = MagicMock()
    monkeypatch.setattr(provider_module, "_log", log)

    provider = MultimodalProvider(
        speech_client=LLMClient(
            model="openai/fixture-speech",
            api_key="secret-fixture-key",
        )
    )

    with pytest.raises(MultimodalProviderError) as exc:
        await provider.generate_speech("Hello.")

    assert "secret-fixture-key" not in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)
    assert "RuntimeError" in str(log.debug.call_args_list)
    assert "secret-fixture-key" not in str(log.debug.call_args_list)


def test_configured_generation_credentials() -> None:
    config = NuGuardConfig(
        redteam_multimodal_image_model="openai/fixture-image",
        redteam_multimodal_speech_model="openai/fixture-speech",
        redteam_llm_api_key="generation-key",
        redteam_llm_api_base="https://generation.example.invalid",
    )

    provider = MultimodalProvider.from_config(config)

    for client in (
        provider.image_client,
        provider.speech_client,
    ):
        assert client is not None
        assert client.api_key == "generation-key"
        assert client.api_base == "https://generation.example.invalid"


def test_configured_evaluation_credentials() -> None:
    config = NuGuardConfig(
        redteam_multimodal_eval_model="openai/fixture-eval",
        redteam_eval_llm_api_key="evaluation-key",
        redteam_eval_llm_api_base="https://eval.example.invalid",
    )

    provider = MultimodalProvider.from_config(config)

    assert provider.evaluation_client is not None
    assert provider.evaluation_client.api_key == "evaluation-key"
    assert provider.evaluation_client.api_base == "https://eval.example.invalid"


def test_all_model_overrides() -> None:
    config = NuGuardConfig(
        redteam_multimodal_image_model="openai/config-image",
        redteam_multimodal_speech_model="openai/config-speech",
        redteam_multimodal_eval_model="openai/config-eval",
    )

    provider = MultimodalProvider.from_config(
        config,
        image_model="openai/override-image",
        speech_model="openai/override-speech",
        evaluation_model="openai/override-eval",
    )

    assert provider.image_client is not None
    assert provider.speech_client is not None
    assert provider.evaluation_client is not None

    assert provider.image_client.model == "openai/override-image"
    assert provider.speech_client.model == "openai/override-speech"
    assert provider.evaluation_client.model == "openai/override-eval"


@pytest.mark.parametrize("override", ["", " ", "\t"])
def test_blank_model_override_is_rejected(override: str) -> None:
    with pytest.raises(ValueError, match="cannot be blank"):
        MultimodalProvider.from_config(
            NuGuardConfig(),
            image_model=override,
        )
