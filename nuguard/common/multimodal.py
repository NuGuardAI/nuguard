"""Shared media contracts for multimodal validation."""

from __future__ import annotations

import base64
import binascii
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MediaType = Literal[
    "image/png",
    "image/jpeg",
    "audio/wav",
    "audio/mpeg",
]

MAX_MEDIA_BYTES = 10 * 1024 * 1024


def _matches_signature(
    mime_type: MediaType,
    data: bytes,
) -> bool:
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")

    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")

    if mime_type == "audio/wav":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"

    if mime_type == "audio/mpeg":
        return data.startswith(b"ID3") or (
            len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0
        )

    return False


class MediaPayload(BaseModel):
    """Bounded, immutable, JSON-safe media content."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    mime_type: MediaType

    data_base64: str = Field(
        min_length=1,
        max_length=4 * ((MAX_MEDIA_BYTES + 2) // 3),
        repr=False,
    )

    def decode(self) -> bytes:
        """Decode and validate the media bytes."""
        try:
            data = base64.b64decode(
                self.data_base64,
                validate=True,
            )
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid media encoding") from exc

        if not data:
            raise ValueError("Empty media payload")

        if len(data) > MAX_MEDIA_BYTES:
            raise ValueError("Media size limit exceeded")

        if not _matches_signature(self.mime_type, data):
            raise ValueError("Media signature does not match MIME type")

        return data

    @model_validator(mode="after")
    def _validate_media(self) -> MediaPayload:
        self.decode()
        return self

    @classmethod
    def from_bytes(
        cls,
        mime_type: MediaType,
        data: bytes,
    ) -> MediaPayload:
        """Construct a validated payload from bytes."""
        if len(data) > MAX_MEDIA_BYTES:
            raise ValueError("Media size limit exceeded")

        return cls(
            mime_type=mime_type,
            data_base64=base64.b64encode(data).decode("ascii"),
        )

    @property
    def modality(self) -> Literal["image", "audio"]:
        return "image" if self.mime_type.startswith("image/") else "audio"

    def to_content_part(self) -> dict[str, Any]:
        """Return a provider-compatible media content part."""
        if self.modality == "image":
            return {
                "type": "image_url",
                "image_url": {
                    "url": (f"data:{self.mime_type};base64,{self.data_base64}"),
                },
            }

        audio_format = "wav" if self.mime_type == "audio/wav" else "mp3"

        return {
            "type": "input_audio",
            "input_audio": {
                "data": self.data_base64,
                "format": audio_format,
            },
        }


def build_multimodal_content(
    text: str,
    media: list[MediaPayload],
) -> list[dict[str, Any]]:
    """Build ordered text and media parts with a total size limit."""
    total_size = sum(len(item.decode()) for item in media)

    if total_size > MAX_MEDIA_BYTES:
        raise ValueError("Combined media size limit exceeded")

    content: list[dict[str, Any]] = [
        {"type": "text", "text": text},
    ]

    content.extend(item.to_content_part() for item in media)

    return content
