"""Bounded PCM WAV inspection for actual voice transport."""

from __future__ import annotations

import struct
from urllib.parse import urlsplit

from nuguard.common.multimodal import MediaPayload


def validate_local_voice_endpoint(value: str) -> str:
    """Require a numeric loopback HTTP endpoint with no credentials or URL extras."""
    try:
        url = urlsplit(value)
        valid = (
            url.scheme == "http"
            and url.hostname in ("127.0.0.1", "::1")
            and url.port is not None
            and 1 <= url.port <= 65535
            and url.netloc in (f"127.0.0.1:{url.port}", f"[::1]:{url.port}")
            and url.path.startswith("/")
            and not url.query
            and not url.fragment
            and not any(c.isspace() or ord(c) < 32 for c in value)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Voice check requires an explicit numeric loopback HTTP endpoint")
    return value


def wav_duration(media: MediaPayload, *, max_seconds: float) -> float:
    """Validate a complete PCM RIFF/WAVE file without allocating decoded samples."""
    if media.mime_type != "audio/wav":
        raise ValueError("PCM WAV audio is required")
    data = media.decode()
    if struct.unpack_from("<I", data, 4)[0] != len(data) - 8:
        raise ValueError("Invalid WAV container length")

    offset = 12
    audio_bytes: int | None = None
    frame_size = 0
    rate = 0
    chunks = 0
    while offset < len(data):
        chunks += 1
        if chunks > 128 or len(data) - offset < 8:
            raise ValueError("Invalid WAV chunk layout")
        name, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        offset = end + size % 2
        if offset > len(data):
            raise ValueError("Truncated WAV chunk")
        if name == b"fmt ":
            if frame_size or size < 16 or audio_bytes is not None:
                raise ValueError("Invalid WAV format chunk")
            encoding, channels, rate, byte_rate, align, bits = struct.unpack_from(
                "<HHIIHH", data, start
            )
            if (
                encoding != 1
                or channels not in (1, 2)
                or not 8000 <= rate <= 48000
                or bits not in (8, 16, 24, 32)
            ):
                raise ValueError("Unsupported WAV encoding")
            frame_size = channels * (bits // 8)
            if align != frame_size or byte_rate != rate * frame_size:
                raise ValueError("Invalid WAV frame format")
        elif name == b"data":
            if not frame_size or audio_bytes is not None or not size or size % frame_size:
                raise ValueError("Invalid WAV audio data")
            audio_bytes = size

    if audio_bytes is None or not rate or not frame_size:
        raise ValueError("Missing WAV audio data")
    duration = audio_bytes / (rate * frame_size)
    if duration > max_seconds:
        raise ValueError("Audio duration limit exceeded")
    return duration


def prepare_generated_wav(media: MediaPayload, *, max_seconds: float) -> tuple[bytes, float]:
    """Normalize known streaming PCM headers on fully buffered speech output only.

    Unknown-length streams cannot establish whether the producer finished; the
    caller must have received a completed provider response. Target replies
    remain subject to strict container validation.
    """
    if media.mime_type != "audio/wav":
        raise ValueError("PCM WAV audio is required")
    data = media.decode()
    # Accept only canonical fmt/data headers, treating the remaining bytes as
    # PCM samples. 16-bit PCM cannot require a final RIFF padding byte.
    if (
        len(data) >= 44
        and data[12:20] == b"fmt \x10\x00\x00\x00"
        and data[36:40] == b"data"
        and struct.unpack_from("<H", data, 34)[0] == 16
        and (struct.unpack_from("<I", data, 4)[0], struct.unpack_from("<I", data, 40)[0])
        in ((0x7FFFF024, 0x7FFFF000), (0xFFFFFFFF, 0xFFFFFFFF))
    ):
        normalized = bytearray(data)
        struct.pack_into("<I", normalized, 4, len(data) - 8)
        struct.pack_into("<I", normalized, 40, len(data) - 44)
        data = bytes(normalized)
        media = MediaPayload.from_bytes("audio/wav", data)
    return data, wav_duration(media, max_seconds=max_seconds)
