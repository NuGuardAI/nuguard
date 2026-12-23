"""Bounded normalization of completed generated PCM speech."""

import io
import struct
import wave

import pytest

from nuguard.common.multimodal import MAX_MEDIA_BYTES, MediaPayload
from nuguard.common.voice_audio import prepare_generated_wav, wav_duration


def _pcm(*, channels: int = 1, width: int = 2) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(8000)
        wav.writeframes(b"\x01" * (8000 * channels * width))
    return output.getvalue()


def _stream(data: bytes, lengths: tuple[int, int] = (0x7FFFF024, 0x7FFFF000)) -> bytes:
    result = bytearray(data)
    struct.pack_into("<I", result, 4, lengths[0])
    struct.pack_into("<I", result, 40, lengths[1])
    return bytes(result)


def _media(data: bytes) -> MediaPayload:
    return MediaPayload.from_bytes("audio/wav", data)


@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("lengths", [(0x7FFFF024, 0x7FFFF000), (0xFFFFFFFF, 0xFFFFFFFF)])
def test_normalizes_only_header(channels: int, lengths: tuple[int, int]) -> None:
    complete = _pcm(channels=channels)
    streamed = _media(_stream(complete, lengths))
    with pytest.raises(ValueError, match="container length"):
        wav_duration(streamed, max_seconds=1)
    body, duration = prepare_generated_wav(streamed, max_seconds=1)
    assert body == complete
    assert duration == 1
    assert streamed.decode() != body
    assert prepare_generated_wav(_media(body), max_seconds=1) == (body, 1)


@pytest.mark.parametrize(
    "data",
    [
        _stream(_pcm())[:-1],
        _stream(_pcm())[:44],
        _stream(_pcm(width=1)),
        _stream(_pcm(), (0xFFFFFFFF, 16000)),
        _stream(_pcm(), (0, 0)),
        _stream(_pcm(), (0x7FFFF024, 0xFFFFFFFF)),
        _stream(_pcm())[:20] + b"\x03\x00" + _stream(_pcm())[22:],
        _stream(_pcm())[:32] + b"\x01\x00" + _stream(_pcm())[34:],
        _stream(_pcm())[:36] + b"JUNK" + _stream(_pcm())[40:],
        _pcm()[:-2],
        _pcm() + b"\x00\x00",
    ],
)
def test_rejects_invalid_or_unsupported_layout(data: bytes) -> None:
    with pytest.raises(ValueError):
        prepare_generated_wav(_media(data), max_seconds=30)


def test_duration_and_size_limits() -> None:
    with pytest.raises(ValueError, match="duration"):
        prepare_generated_wav(_media(_stream(_pcm())), max_seconds=0.5)
    with pytest.raises(ValueError, match="size"):
        _media(_stream(_pcm()) + b"\x00" * MAX_MEDIA_BYTES)
