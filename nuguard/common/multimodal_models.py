"""Model selection for multimodal validation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from nuguard.config import NuGuardConfig


MediaModelRole = Literal["image", "speech", "evaluation"]


def resolve_multimodal_model(
    config: NuGuardConfig,
    role: MediaModelRole,
) -> str | None:
    """Resolve an explicitly configured model by capability.

    Generation models have no text-model fallback because text
    completion does not imply image or speech generation support.
    """
    if role == "image":
        return config.redteam_multimodal_image_model

    if role == "speech":
        return config.redteam_multimodal_speech_model

    if role == "evaluation":
        return (
            config.redteam_multimodal_eval_model
            or config.redteam_eval_llm_model
            or config.litellm_model
            or None
        )

    raise ValueError("Unsupported multimodal model role")
