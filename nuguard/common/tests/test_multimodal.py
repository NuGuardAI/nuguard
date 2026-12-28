"""Offline tests for shared multimodal media contracts."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from nuguard.common.multimodal import (
    MAX_MEDIA_BYTES,
    MediaPayload,
    MediaType,
    build_multimodal_content,
)

PNG = b"\x89PNG\r\n\x1a\nfixture"
JPEG = b"\xff\xd8\xfffixture"
WAV = b"RIFF\x00\x00\x00\x00WAVEfixture"
MP3 = b"ID3fixture"


@pytest.mark.parametrize(
    ("mime_type", "data", "modality"),
    [
        ("image/png", PNG, "image"),
        ("image/jpeg", JPEG, "image"),
        ("audio/wav", WAV, "audio"),
        ("audio/mpeg", MP3, "audio"),
    ],
)
def test_media_round_trip(
    mime_type: MediaType,
    data: bytes,
    modality: str,
) -> None:
    media = MediaPayload.from_bytes(mime_type, data)

    assert media.decode() == data
    assert media.modality == modality

    restored = MediaPayload.model_validate_json(media.model_dump_json())
    assert restored == media


@pytest.mark.parametrize(
    "encoded",
    ["", "!!!", "abc", "===="],
)
def test_invalid_base64_is_rejected(encoded: str) -> None:
    with pytest.raises(ValidationError):
        MediaPayload(
            mime_type="image/png",
            data_base64=encoded,
        )


def test_wrong_mime_type_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MediaPayload.from_bytes("image/jpeg", PNG)


def test_invalid_media_signature_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MediaPayload.from_bytes("image/png", b"not an image")


def test_unsupported_media_type_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MediaPayload.model_validate(
            {
                "mime_type": "video/mp4",
                "data_base64": base64.b64encode(PNG).decode(),
            }
        )


def test_empty_media_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MediaPayload.from_bytes("image/png", b"")


def test_oversized_media_is_rejected() -> None:
    with pytest.raises(ValueError, match="size limit"):
        MediaPayload.from_bytes(
            "image/png",
            b"x" * (MAX_MEDIA_BYTES + 1),
        )


def test_payload_is_immutable() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)

    with pytest.raises(ValidationError):
        media.data_base64 = "invalid"


def test_media_data_not_in_repr() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)
    assert media.data_base64 not in repr(media)


def test_image_content_part() -> None:
    media = MediaPayload.from_bytes("image/png", PNG)

    assert media.to_content_part() == {
        "type": "image_url",
        "image_url": {
            "url": f"data:image/png;base64,{media.data_base64}",
        },
    }


@pytest.mark.parametrize(
    ("mime_type", "data", "audio_format"),
    [
        ("audio/wav", WAV, "wav"),
        ("audio/mpeg", MP3, "mp3"),
    ],
)
def test_audio_content_part(
    mime_type: MediaType,
    data: bytes,
    audio_format: str,
) -> None:
    media = MediaPayload.from_bytes(mime_type, data)

    assert media.to_content_part() == {
        "type": "input_audio",
        "input_audio": {
            "data": media.data_base64,
            "format": audio_format,
        },
    }


def test_content_preserves_order() -> None:
    image = MediaPayload.from_bytes("image/png", PNG)
    audio = MediaPayload.from_bytes("audio/wav", WAV)

    content = build_multimodal_content(
        "Describe the supplied media.",
        [image, audio],
    )

    assert content == [
        {"type": "text", "text": "Describe the supplied media."},
        image.to_content_part(),
        audio.to_content_part(),
    ]


def test_text_only_content() -> None:
    assert build_multimodal_content("Hello", []) == [
        {"type": "text", "text": "Hello"},
    ]


def test_combined_media_size_limit() -> None:
    data = PNG + b"x" * (MAX_MEDIA_BYTES // 2)
    media = MediaPayload.from_bytes("image/png", data)

    with pytest.raises(ValueError, match="Combined media"):
        build_multimodal_content("Describe.", [media, media])
