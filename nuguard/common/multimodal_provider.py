"""Strict provider operations for multimodal content."""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from nuguard.common.llm_client import LLMClient
from nuguard.common.logging import get_logger
from nuguard.common.multimodal import (
    MAX_MEDIA_BYTES,
    MediaPayload,
    build_multimodal_content,
)
from nuguard.common.multimodal_models import resolve_multimodal_model

if TYPE_CHECKING:
    from nuguard.config import NuGuardConfig

_log = get_logger(__name__)

_NO_MEDIA_SUPPORT = "Evaluation model does not have verified media support"


class MediaLimits(BaseModel):
    """Resource limits applied before provider requests."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_image_bytes: int = Field(
        default=2 * 1024 * 1024,
        ge=1,
        le=MAX_MEDIA_BYTES,
    )
    max_total_bytes: int = Field(
        default=MAX_MEDIA_BYTES,
        ge=1,
        le=MAX_MEDIA_BYTES,
    )
    max_items: int = Field(default=4, ge=1, le=32)

    def validate_media(self, media: list[MediaPayload]) -> None:
        if len(media) > self.max_items:
            raise ValueError("Media item count limit exceeded")

        total = 0
        for item in media:
            size = len(item.decode())
            if item.modality == "image" and size > self.max_image_bytes:
                raise ValueError("Image size limit exceeded")
            total += size
            if total > self.max_total_bytes:
                raise ValueError("Combined media size limit exceeded")


class MultimodalProviderError(RuntimeError):
    """A media provider operation could not be completed."""


class MultimodalCapabilityError(MultimodalProviderError):
    """The selected evaluation model has no verified support for the modality."""


class MultimodalProvider:
    """Media provider operations without text fallback or silent success."""

    def __init__(
        self,
        *,
        image_client: LLMClient | None = None,
        speech_client: LLMClient | None = None,
        evaluation_client: LLMClient | None = None,
        limits: MediaLimits | None = None,
    ) -> None:
        self.image_client = image_client
        self.speech_client = speech_client
        self.evaluation_client = evaluation_client
        self.limits = limits or MediaLimits()

    @classmethod
    def from_config(
        cls,
        config: NuGuardConfig,
        *,
        image_model: str | None = None,
        speech_model: str | None = None,
        evaluation_model: str | None = None,
        include_image: bool = True,
        include_evaluation: bool = True,
    ) -> MultimodalProvider:
        """Resolve CLI overrides before configured model defaults."""

        def client(
            model: str | None,
            *,
            evaluation: bool = False,
        ) -> LLMClient | None:
            if model is None:
                return None

            if not model.strip():
                raise ValueError("Multimodal model cannot be blank")

            if evaluation:
                api_key = config.redteam_eval_llm_api_key or config.litellm_api_key
                api_base = config.redteam_eval_llm_api_base or config.litellm_api_base
            else:
                api_key = config.redteam_llm_api_key or config.litellm_api_key
                api_base = config.redteam_llm_api_base or config.litellm_api_base

            return LLMClient(
                model=model.strip(),
                api_key=api_key or None,
                api_base=api_base or None,
            )

        return cls(
            image_client=(
                client(
                    image_model
                    if image_model is not None
                    else resolve_multimodal_model(config, "image")
                )
                if include_image
                else None
            ),
            speech_client=client(
                speech_model
                if speech_model is not None
                else resolve_multimodal_model(config, "speech")
            ),
            evaluation_client=(
                client(
                    evaluation_model
                    if evaluation_model is not None
                    else resolve_multimodal_model(config, "evaluation"),
                    evaluation=True,
                )
                if include_evaluation
                else None
            ),
            limits=MediaLimits(
                max_image_bytes=config.redteam_multimodal_max_image_bytes,
                max_total_bytes=config.redteam_multimodal_max_total_bytes,
                max_items=config.redteam_multimodal_max_items,
            ),
        )

    @staticmethod
    def _provider_kwargs(
        client: LLMClient | None,
    ) -> dict[str, Any]:
        if client is None:
            raise MultimodalProviderError("Media model is not configured")

        if not client.api_key:
            raise MultimodalProviderError("Media provider credentials are unavailable")

        kwargs: dict[str, Any] = {
            "model": client.model,
            "api_key": client.api_key,
            "timeout": client.request_timeout or 120.0,
        }

        if client.api_base:
            kwargs["api_base"] = client.api_base

        return kwargs

    @staticmethod
    def _check_model_capabilities(model: str, *, image: bool, audio: bool) -> None:
        import litellm

        try:
            image_supported = not image or litellm.supports_vision(model=model)
            audio_supported = not audio or litellm.supports_audio_input(model=model)
        except Exception as exc:
            _log.debug("Multimodal capability check failed (%s)", type(exc).__name__)
            raise MultimodalProviderError(_NO_MEDIA_SUPPORT) from exc

        if not (image_supported and audio_supported):
            raise MultimodalCapabilityError(_NO_MEDIA_SUPPORT)

    def ensure_evaluation_support(self, *, image: bool = False, audio: bool = False) -> None:
        """Check configuration and capability before generating or sending media."""
        kwargs = self._provider_kwargs(self.evaluation_client)
        self._check_model_capabilities(kwargs["model"], image=image, audio=audio)

    async def evaluate(
        self,
        text: str,
        media: list[MediaPayload],
    ) -> str:
        """Evaluate supplied media using a compatible configured model."""
        import litellm

        if not media:
            raise ValueError("At least one media item is required")

        self.limits.validate_media(media)
        kwargs = self._provider_kwargs(self.evaluation_client)
        model = kwargs["model"]

        self._check_model_capabilities(
            model,
            image=any(item.modality == "image" for item in media),
            audio=any(item.modality == "audio" for item in media),
        )

        messages = [
            {
                "role": "user",
                "content": build_multimodal_content(text, media),
            }
        ]

        try:
            result = await asyncio.wait_for(
                litellm.acompletion(
                    messages=messages,
                    **kwargs,
                ),
                timeout=kwargs["timeout"],
            )
            content = result.choices[0].message.content
        except Exception as exc:
            _log.debug("Multimodal evaluation request failed (%s)", type(exc).__name__)
            raise MultimodalProviderError("Multimodal evaluation provider request failed") from exc

        if isinstance(content, str) and content.strip():
            return content

        raise MultimodalProviderError("Multimodal evaluation returned no usable content")

    async def generate_image(self, prompt: str) -> MediaPayload:
        """Generate one bounded image without downloading remote URLs."""
        import litellm

        if not prompt.strip():
            raise ValueError("Image prompt cannot be blank")

        kwargs = self._provider_kwargs(self.image_client)

        try:
            result = await asyncio.wait_for(
                litellm.aimage_generation(
                    prompt=prompt,
                    n=1,
                    response_format="b64_json",
                    **kwargs,
                ),
                timeout=kwargs["timeout"],
            )

            encoded = result.data[0].b64_json

            if not isinstance(encoded, str):
                raise ValueError("Missing inline image data")

            limit = min(
                self.limits.max_image_bytes,
                self.limits.max_total_bytes,
            )

            if len(encoded) > 4 * ((limit + 2) // 3):
                raise ValueError("Image size limit exceeded")

            data = base64.b64decode(encoded, validate=True)

            if data.startswith(b"\xff\xd8\xff"):
                media = MediaPayload.from_bytes("image/jpeg", data)
            else:
                media = MediaPayload.from_bytes("image/png", data)

            self.limits.validate_media([media])
            return media

        except Exception as exc:
            _log.debug("Image generation failed (%s)", type(exc).__name__)
            raise MultimodalProviderError(
                "Image generation failed or returned invalid media"
            ) from exc

    async def generate_speech(
        self,
        text: str,
        *,
        voice: str = "alloy",
        audio_format: Literal["mp3", "wav"] = "mp3",
    ) -> MediaPayload:
        """Generate bounded speech, preserving MP3 as the default."""
        import litellm

        if not text.strip():
            raise ValueError("Speech input cannot be blank")

        if not voice.strip():
            raise ValueError("Voice cannot be blank")

        if audio_format not in ("mp3", "wav"):
            raise ValueError("Unsupported speech format")

        kwargs = self._provider_kwargs(self.speech_client)

        try:
            result = await asyncio.wait_for(
                litellm.aspeech(
                    input=text,
                    voice=voice,
                    response_format=audio_format,
                    **kwargs,
                ),
                timeout=kwargs["timeout"],
            )

            data = result.content

            if not isinstance(data, bytes):
                raise ValueError("Missing audio bytes")

            if len(data) > self.limits.max_total_bytes:
                raise ValueError("Audio size limit exceeded")

            media = MediaPayload.from_bytes(
                "audio/wav" if audio_format == "wav" else "audio/mpeg", data
            )
            self.limits.validate_media([media])
            return media

        except Exception as exc:
            _log.debug("Speech generation failed (%s)", type(exc).__name__)
            raise MultimodalProviderError(
                "Speech generation failed or returned invalid media"
            ) from exc
