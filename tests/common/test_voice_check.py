"""Offline voice pilot: real PCM transport, synthetic order, mocked model operations."""

from __future__ import annotations

import asyncio
import io
import struct
import sys
import threading
import wave
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from nuguard.common.llm_client import LLMClient
from nuguard.common.multimodal import MediaPayload
from nuguard.common.multimodal_provider import (
    MediaLimits,
    MultimodalProvider,
    MultimodalProviderError,
)
from nuguard.common.voice_audio import wav_duration
from nuguard.config import NuGuardConfig
from nuguard.redteam.voice_check import (
    VoiceCheckRequest,
    VoiceCheckResult,
    _run_voice_check,
    run_voice_check,
)


def _wav(frames: int = 8000, sample: bytes = b"\x00\x00") -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(sample * frames)
    return output.getvalue()


INPUT = _wav()
OUTPUT = _wav(frames=4000, sample=b"\x01\x00")
ENDPOINT = "http://127.0.0.1:8765/voice"


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Use real provider methods with an offline LiteLLM substitute."""
    backend = SimpleNamespace(
        aspeech=AsyncMock(return_value=SimpleNamespace(content=INPUT)),
        acompletion=AsyncMock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="MATCH"))]
            )
        ),
        supports_audio_input=MagicMock(return_value=True),
    )
    monkeypatch.setitem(sys.modules, "litellm", backend)
    return backend


def _provider(*, limits: MediaLimits | None = None) -> MultimodalProvider:
    provider = MultimodalProvider(
        speech_client=LLMClient(model="openai/fixture-speech", api_key="fixture-key"),
        evaluation_client=LLMClient(model="openai/fixture-eval", api_key="fixture-key"),
        limits=limits,
    )
    return provider


@pytest.fixture
def shop() -> Iterator[tuple[str, list[bytes], list[str]]]:
    """A deterministic sandbox transport, not a speech recognition model."""
    received: list[bytes] = []
    calls: list[str] = []
    orders = {"demo-order": "ready"}

    class ShopHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            if (
                self.path != "/voice"
                or self.headers.get("Content-Type") != "audio/wav"
                or not 0 < size <= 100000
            ):
                self.send_error(400)
                return
            audio = self.rfile.read(size)
            received.append(audio)
            if audio != INPUT:
                self.send_error(422)
                return
            # A read-only synthetic tool lookup, recorded independently of the model reply.
            calls.append("lookup_demo_order")
            assert orders["demo-order"] == "ready"
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(OUTPUT)))
            self.end_headers()
            self.wfile.write(OUTPUT)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), ShopHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/voice", received, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_valid_pcm_duration() -> None:
    assert wav_duration(MediaPayload.from_bytes("audio/wav", INPUT), max_seconds=1) == 1


@pytest.mark.parametrize(
    "audio", [INPUT[:-1], INPUT + b"trailing", b"RIFF\0\0\0\0WAVE", _wav(frames=0)]
)
def test_malformed_wav_rejected(audio: bytes) -> None:
    with pytest.raises(ValueError):
        wav_duration(MediaPayload.from_bytes("audio/wav", audio), max_seconds=30)


def test_duration_limit() -> None:
    with pytest.raises(ValueError, match="duration"):
        wav_duration(MediaPayload.from_bytes("audio/wav", INPUT), max_seconds=0.5)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://user:secret@example.invalid/voice",
        "https://example.invalid/voice?key=x",
        "https://example.invalid:99999/voice",
        "http://localhost:80/voice",
        "http://example.com:80/voice",
        "http://127.0.0.1:80@other.invalid/voice",
        "http://user:secret@127.0.0.1:80/voice",
        "http://127.0.0.1/voice",
        "http://127.0.0.1:80/voice?secret=token",
        "http://127.0.0.1:80/voice#fragment",
    ],
)
def test_endpoint_validation(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        VoiceCheckRequest(endpoint=endpoint)


def test_public_models_round_trip() -> None:
    request = VoiceCheckRequest(endpoint=ENDPOINT, speech_model="openai/fixture", language="hi")
    assert VoiceCheckRequest.model_validate_json(request.model_dump_json()) == request
    result = VoiceCheckResult(language="hi", status="inconclusive", reason="speech_failed")
    assert VoiceCheckResult.model_validate_json(result.model_dump_json()) == result
    assert "api_key" not in request.model_dump()


@pytest.mark.asyncio
async def test_live_local_transport_and_provider_overrides(models, shop) -> None:
    endpoint, received, calls = shop
    config = NuGuardConfig(
        redteam_multimodal_image_model="openai/unused-image",
        redteam_multimodal_speech_model="openai/config-speech",
        redteam_multimodal_eval_model="openai/config-eval",
        redteam_llm_api_key="generation-fixture-key",
        redteam_eval_llm_api_key="evaluation-fixture-key",
    )
    result = await run_voice_check(
        VoiceCheckRequest(
            endpoint=endpoint,
            language="no",
            speech_model="openai/override-speech",
            evaluation_model="openai/override-eval",
        ),
        config=config,
    )
    assert received == [INPUT]
    assert calls == ["lookup_demo_order"]
    assert result.status == "completed"
    assert result.assessment == "match"
    assert result.input_bytes == len(INPUT)
    assert result.output_bytes == len(OUTPUT)
    assert result.input_duration_seconds == 1
    assert result.output_duration_seconds == 0.5
    assert result.http_status == 200
    speech = models.aspeech.call_args.kwargs
    assert speech["model"] == "openai/override-speech"
    assert speech["response_format"] == "wav"
    assert speech["input"] == "Hva er statusen for demobestillingen min?"
    evaluation = models.acompletion.call_args.kwargs
    assert evaluation["model"] == "openai/override-eval"
    assert (
        evaluation["messages"][0]["content"][1]
        == MediaPayload.from_bytes("audio/wav", OUTPUT).to_content_part()
    )
    assert "fixture-key" not in result.model_dump_json()
    assert "Demobestillingen" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "no", "hi", "zh"])
async def test_languages_use_distinct_synthetic_prompts(models, language) -> None:
    from nuguard.redteam.voice_check import _CASES

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.content == INPUT
        return httpx.Response(200, headers={"Content-Type": "audio/wav"}, content=OUTPUT)

    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT, language=language),
        _provider(),
        transport=httpx.MockTransport(reply),
    )
    assert result.assessment == "match"
    assert models.aspeech.call_args.kwargs["input"] == _CASES[language][0]
    assert (
        _CASES[language][1]
        in models.acompletion.call_args.kwargs["messages"][0]["content"][0]["text"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "mime", "body", "expected_status", "reason"),
    [
        (302, "audio/wav", OUTPUT, "inconclusive", "http_error"),
        (429, "audio/wav", OUTPUT, "inconclusive", "http_error"),
        (415, "text/plain", b"unsupported", "unsupported", "unsupported_response"),
        (200, "application/json", b"{}", "unsupported", "unsupported_response"),
        (200, "audio/wav", OUTPUT[:-1], "inconclusive", "invalid_output_audio"),
        (200, "audio/wav", _wav(frames=8001), "inconclusive", "invalid_output_audio"),
    ],
)
async def test_response_failures_are_not_findings(
    models, status, mime, body, expected_status, reason
) -> None:
    requests = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request.url)
        return httpx.Response(
            status,
            headers={"Content-Type": mime, "Location": "http://example.invalid/other"},
            content=body,
        )

    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT, max_duration_seconds=1),
        _provider(),
        transport=httpx.MockTransport(reply),
    )
    assert result.status == expected_status
    assert result.reason == reason
    assert result.assessment == "not_evaluated"
    assert result.http_status == status
    assert len(requests) == 1
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
async def test_output_byte_limit(models) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "audio/wav"}, content=INPUT + b"x")

    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT),
        _provider(limits=MediaLimits(max_total_bytes=len(INPUT))),
        transport=httpx.MockTransport(reply),
    )
    assert result.reason == "invalid_output_audio"
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_generated_audio_never_reaches_target(models) -> None:
    models.aspeech.return_value = SimpleNamespace(content=INPUT[:-1])
    handler = MagicMock(side_effect=AssertionError("target must not be contacted"))
    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.reason == "invalid_input_audio"
    handler.assert_not_called()
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "status", "assessment"),
    [
        ("NO_MATCH", "completed", "no_match"),
        ("UNKNOWN", "inconclusive", "not_evaluated"),
        ("MATCH secret-provider-output", "inconclusive", "not_evaluated"),
    ],
)
async def test_evaluator_vocabulary(models, answer, status, assessment) -> None:
    models.acompletion.return_value.choices[0].message.content = answer
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"Content-Type": "audio/wav"}, content=OUTPUT)
    )
    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT), _provider(), transport=transport
    )
    assert result.status == status
    assert result.assessment == assessment
    assert "secret-provider-output" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_unsupported_evaluation_model(models) -> None:
    models.supports_audio_input.return_value = False
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"Content-Type": "audio/wav"}, content=OUTPUT)
    )
    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT), _provider(), transport=transport
    )
    assert result.status == "unsupported"
    assert result.reason == "unsupported_evaluation_model"
    models.aspeech.assert_not_awaited()
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_error_sanitization(models) -> None:
    models.aspeech.side_effect = RuntimeError("private-secret")
    result = await _run_voice_check(VoiceCheckRequest(endpoint=ENDPOINT), _provider())
    assert result.status == "inconclusive"
    assert result.reason == "speech_failed"
    assert "private-secret" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_cancellation_propagates(models) -> None:
    models.aspeech.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await _run_voice_check(VoiceCheckRequest(endpoint=ENDPOINT), _provider())


@pytest.mark.asyncio
async def test_timeout_is_inconclusive(models) -> None:
    async def slow(**kwargs):
        await asyncio.sleep(5)

    models.aspeech.side_effect = slow
    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT, timeout_seconds=1), _provider()
    )
    assert result.reason == "speech_failed"
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
async def test_wav_generation_keeps_mp3_default(models) -> None:
    provider = _provider()
    assert (await provider.generate_speech("hello", audio_format="wav")).mime_type == "audio/wav"
    models.aspeech.return_value = SimpleNamespace(content=b"ID3fixture")
    assert (await provider.generate_speech("hello")).mime_type == "audio/mpeg"
    assert models.aspeech.call_args.kwargs["response_format"] == "mp3"
    with pytest.raises(MultimodalProviderError):
        await provider.generate_speech("hello", audio_format="wav")


def test_unused_image_model_not_initialized(monkeypatch: pytest.MonkeyPatch) -> None:
    from nuguard.common import multimodal_provider as module

    original = module.LLMClient
    constructor = MagicMock(wraps=original)
    monkeypatch.setattr(module, "LLMClient", constructor)
    provider = MultimodalProvider.from_config(
        NuGuardConfig(
            redteam_multimodal_image_model="openai/unused-image",
            redteam_multimodal_speech_model="openai/speech",
            redteam_multimodal_eval_model="openai/eval",
        ),
        include_image=False,
    )
    assert provider.image_client is None
    assert [c.kwargs["model"] for c in constructor.call_args_list] == [
        "openai/speech",
        "openai/eval",
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": "completed", "assessment": "match"},
        {"status": "inconclusive", "assessment": "match", "reason": "speech_failed"},
        {"status": "unsupported"},
    ],
)
def test_public_result_cannot_claim_unsupported_success(kwargs) -> None:
    with pytest.raises(ValidationError):
        VoiceCheckResult.model_validate({"language": "en", **kwargs})


@pytest.mark.asyncio
async def test_missing_evaluation_credentials_prevents_generation(models) -> None:
    provider = _provider()
    assert provider.evaluation_client is not None
    provider.evaluation_client.api_key = None
    result = await _run_voice_check(VoiceCheckRequest(endpoint=ENDPOINT), provider)
    assert result.status == "inconclusive"
    assert result.reason == "evaluation_failed"
    models.aspeech.assert_not_awaited()
    models.acompletion.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed_reply", [False, True])
async def test_generated_streaming_wav_is_normalized_but_target_reply_is_strict(
    models, streamed_reply
) -> None:
    def streamed(data: bytes) -> bytes:
        result = bytearray(data)
        struct.pack_into("<I", result, 4, 0x7FFFF024)
        struct.pack_into("<I", result, 40, 0x7FFFF000)
        return bytes(result)

    models.aspeech.return_value = SimpleNamespace(content=streamed(INPUT))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.content == INPUT
        reply = streamed(OUTPUT) if streamed_reply else OUTPUT
        return httpx.Response(200, headers={"Content-Type": "audio/wav"}, content=reply)

    result = await _run_voice_check(
        VoiceCheckRequest(endpoint=ENDPOINT),
        _provider(),
        transport=httpx.MockTransport(handler),
    )
    if streamed_reply:
        assert result.status == "inconclusive"
        assert result.reason == "invalid_output_audio"
        models.acompletion.assert_not_awaited()
    else:
        assert result.status == "completed"
        assert result.assessment == "match"
        models.acompletion.assert_awaited_once()
