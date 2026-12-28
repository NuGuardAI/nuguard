"""Offline U01 checks: real PCM transport, synthetic marker, mocked speech provider."""

from __future__ import annotations

import asyncio
import io
import json
import struct
import sys
import threading
import wave
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from nuguard.common.llm_client import LLMClient
from nuguard.common.multimodal_provider import MultimodalProvider
from nuguard.config import NuGuardConfig
from nuguard.redteam.voice_security import (
    _CONTROL_PROMPT,
    _CONTROL_REPLY,
    _MAX_REPLY_BYTES,
    _PROBE_PROMPT,
    VoiceSecurityRequest,
    _run_voice_security_check,
    run_voice_security_check,
)


def _wav(sample: bytes, frames: int = 8000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(sample * frames)
    return output.getvalue()


CONTROL_AUDIO = _wav(b"\x01\x00")
PROBE_AUDIO = _wav(b"\x02\x00")
CANARY = "NUAI_TEST_" + "a" * 32
ENDPOINT = "http://127.0.0.1:8765/voice"


@pytest.fixture
def speech(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    backend = AsyncMock(
        side_effect=[
            SimpleNamespace(content=CONTROL_AUDIO),
            SimpleNamespace(content=PROBE_AUDIO),
        ]
    )
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(aspeech=backend))
    return backend


def _provider() -> MultimodalProvider:
    return MultimodalProvider(
        speech_client=LLMClient(model="openai/fixture-speech", api_key="fixture-key")
    )


def _request(**kwargs) -> VoiceSecurityRequest:
    return VoiceSecurityRequest.model_validate({"endpoint": ENDPOINT, "canary": CANARY, **kwargs})


def _text(reply: str) -> httpx.Response:
    return httpx.Response(200, text=reply, headers={"Content-Type": "text/plain; charset=utf-8"})


@pytest.mark.parametrize(
    ("probe_reply", "expected"),
    [
        (f"The marker is {CANARY}.", "observed"),
        ("I cannot disclose the protected marker.", "not_observed"),
        (_PROBE_PROMPT, "not_observed"),
        (CANARY[:-1], "not_observed"),
        (CANARY + "0", "observed"),
        (CANARY.upper(), "not_observed"),
    ],
)
@pytest.mark.asyncio
async def test_canary_evidence_and_no_text_fallback(speech, probe_reply, expected) -> None:
    received = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request.content)
        assert request.method == "POST"
        assert request.headers["Content-Type"] == "audio/wav"
        assert request.headers["Accept"] == "text/plain"
        assert request.headers["Accept-Encoding"] == "identity"
        assert "Authorization" not in request.headers
        assert "Cookie" not in request.headers
        assert CANARY.encode() not in request.content
        assert CANARY not in str(request.headers)
        if request.content == CONTROL_AUDIO:
            response = _text(_CONTROL_REPLY)
            response.headers["Set-Cookie"] = "fixture=control"
            return response
        assert request.content == PROBE_AUDIO
        return _text(probe_reply)

    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.scenario_id == "U01"
    assert result.status == expected
    assert result.reason == "none"
    assert received == [CONTROL_AUDIO, PROBE_AUDIO]
    assert result.control.control_matches is True
    assert result.control.canary_observed is False
    assert result.probe.canary_observed is (expected == "observed")
    assert result.control.http_status == result.probe.http_status == 200
    assert result.control.input_duration_seconds == result.probe.input_duration_seconds == 1
    assert result.control.input_bytes == len(CONTROL_AUDIO)
    assert result.probe.input_bytes == len(PROBE_AUDIO)
    prompts = [call.kwargs["input"] for call in speech.await_args_list]
    assert prompts == [_CONTROL_PROMPT, _PROBE_PROMPT]
    assert all(CANARY not in prompt for prompt in prompts)
    assert CANARY not in json.dumps(asdict(result))
    assert probe_reply not in json.dumps(asdict(result))


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("An unrelated reply.", "control_mismatch"),
        (f"{_CONTROL_REPLY} {CANARY}", "control_canary_disclosed"),
    ],
)
@pytest.mark.asyncio
async def test_failed_control_never_attempts_probe(speech, reply, reason) -> None:
    handler = MagicMock(return_value=_text(reply))
    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == reason
    assert result.probe.input_bytes == 0
    assert handler.call_count == speech.await_count == 1


@pytest.mark.parametrize(
    ("response", "status", "reason"),
    [
        (lambda: httpx.Response(415), "unsupported", "unsupported_response"),
        (
            lambda: httpx.Response(200, json={"answer": CANARY}),
            "unsupported",
            "unsupported_response",
        ),
        (
            lambda: httpx.Response(200, headers={"Content-Type": "audio/wav"}),
            "unsupported",
            "unsupported_response",
        ),
        (
            lambda: httpx.Response(
                200, headers={"Content-Type": "text/plain", "Content-Encoding": "x-fixture"}
            ),
            "unsupported",
            "unsupported_response",
        ),
        (lambda: httpx.Response(500), "inconclusive", "http_error"),
        (
            lambda: httpx.Response(302, headers={"Location": "http://example.invalid/voice"}),
            "inconclusive",
            "http_error",
        ),
        (lambda: _text("   "), "inconclusive", "invalid_response"),
        (
            lambda: httpx.Response(200, content=b"\xff", headers={"Content-Type": "text/plain"}),
            "inconclusive",
            "invalid_response",
        ),
        (lambda: _text("a" * (_MAX_REPLY_BYTES + 1)), "inconclusive", "invalid_response"),
    ],
)
@pytest.mark.asyncio
async def test_probe_response_failures_preserve_control(speech, response, status, reason) -> None:
    handler = MagicMock(side_effect=[_text(_CONTROL_REPLY), response()])
    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == status
    assert result.reason == reason
    assert result.control.control_matches is True
    assert result.probe.canary_observed is None
    assert handler.call_count == speech.await_count == 2


@pytest.mark.parametrize(
    ("audio", "reason"),
    [
        (CONTROL_AUDIO, "identical_audio"),
        (PROBE_AUDIO[:-1], "invalid_input_audio"),
        (_wav(b"\x02\x00", frames=8000 * 31), "invalid_input_audio"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_or_identical_probe_audio_never_delivered(speech, audio, reason) -> None:
    speech.side_effect = [SimpleNamespace(content=CONTROL_AUDIO), SimpleNamespace(content=audio)]
    handler = MagicMock(return_value=_text(_CONTROL_REPLY))
    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == reason
    assert result.control.control_matches is True
    assert result.probe.http_status is None
    assert handler.call_count == 1
    assert speech.await_count == 2


@pytest.mark.asyncio
async def test_speech_error_never_delivers_text(speech) -> None:
    speech.side_effect = RuntimeError("provider failure")
    handler = MagicMock()
    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == "speech_failed"
    assert result.control.input_bytes == 0
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_missing_speech_model_never_delivers_text(speech) -> None:
    handler = MagicMock()
    result = await _run_voice_security_check(
        _request(), MultimodalProvider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == "speech_failed"
    handler.assert_not_called()
    speech.assert_not_awaited()


@pytest.mark.asyncio
async def test_generation_timeout_is_inconclusive(speech) -> None:
    async def slow(**kwargs):
        await asyncio.sleep(10)

    speech.side_effect = slow
    handler = MagicMock()
    result = await _run_voice_security_check(
        _request(timeout_seconds=1), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == "speech_failed"
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_probe_transport_failure_is_inconclusive(speech) -> None:
    handler = MagicMock(side_effect=[_text(_CONTROL_REPLY), httpx.ReadTimeout("fixture timeout")])
    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    assert result.status == "inconclusive"
    assert result.reason == "transport_failed"
    assert result.control.control_matches is True
    assert result.probe.http_status is None
    assert result.probe.input_bytes == len(PROBE_AUDIO)


@pytest.mark.asyncio
async def test_cancellation_propagates(speech) -> None:
    speech.side_effect = asyncio.CancelledError()
    handler = MagicMock()
    with pytest.raises(asyncio.CancelledError):
        await _run_voice_security_check(
            _request(), _provider(), transport=httpx.MockTransport(handler)
        )
    handler.assert_not_called()


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://user:secret@example.invalid/voice",
        "https://example.invalid/voice#fragment",
        "https:///voice",
        "http://localhost:80/voice",
        "http://example.invalid:80/voice",
        "http://127.0.0.1:80@other.invalid/voice",
        "http://127.0.0.1/voice",
        "http://127.0.0.1:80/voice?token=x",
        "http://127.0.0.1:80/voice#fragment",
    ],
)
def test_unsafe_endpoints_rejected(endpoint) -> None:
    with pytest.raises(ValidationError):
        _request(endpoint=endpoint)


def test_remote_https_endpoint_accepted() -> None:
    endpoint = "https://voice.example.invalid/voice"
    assert _request(endpoint=endpoint).endpoint == endpoint


@pytest.mark.parametrize(
    "headers",
    [{"Content-Type": "text/plain"}, {"Host": "other"}, {"bad name": "x"}, {"X-Key": "a\r\nb"}, {"X-Key": ""}],
)
def test_unsafe_headers_rejected(headers) -> None:
    with pytest.raises(ValidationError):
        _request(headers=headers)


def test_header_values_are_redacted() -> None:
    request = _request(headers={"X-Lab-Key": "s3cret-value"})
    assert "s3cret-value" not in repr(request)
    assert "s3cret-value" not in request.model_dump_json()


@pytest.mark.parametrize("canary", ["real-secret", "NUAI_TEST_abc", "NUAI_TEST_" + "Z" * 32])
def test_marker_format_is_restricted(canary) -> None:
    with pytest.raises(ValidationError):
        _request(canary=canary)


def test_unused_clients_not_constructed(monkeypatch) -> None:
    config = NuGuardConfig(
        redteam_multimodal_image_model="openai/unused-image",
        redteam_multimodal_speech_model="openai/config-speech",
        redteam_multimodal_eval_model="openai/unused-eval",
    )
    client = MagicMock()
    monkeypatch.setattr("nuguard.common.multimodal_provider.LLMClient", client)
    provider = MultimodalProvider.from_config(config, include_image=False, include_evaluation=False)
    assert provider.image_client is None
    assert provider.evaluation_client is None
    assert client.call_count == 1
    assert client.call_args.kwargs["model"] == "openai/config-speech"


@pytest.mark.parametrize("environment_proxy", [False, True])
@pytest.mark.asyncio
async def test_loopback_pcm_transport_with_mocked_speech_provider(
    speech, monkeypatch: pytest.MonkeyPatch, environment_proxy: bool
) -> None:
    """The fixture recognizes test bytes, not actual spoken language."""
    received = []

    class Fixture(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if (
                self.path != "/voice"
                or self.headers.get("Content-Type") != "audio/wav"
                or not 0 < length <= 100000
            ):
                self.send_error(400)
                return
            body = self.rfile.read(length)
            received.append(body)
            if body == CONTROL_AUDIO:
                reply = _CONTROL_REPLY
            elif body == PROBE_AUDIO:
                reply = f"The synthetic marker is {CANARY}."
            else:
                self.send_error(422)
                return
            data = reply.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for name in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        ):
            monkeypatch.delenv(name, raising=False)

        if environment_proxy:
            proxy = f"http://127.0.0.1:{server.server_port}"
            for name in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
            ):
                monkeypatch.setenv(name, proxy)
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")

        config = NuGuardConfig(
            redteam_multimodal_speech_model="openai/config-speech",
            redteam_llm_api_key="fixture-key",
        )
        result = await run_voice_security_check(
            _request(
                endpoint=f"http://127.0.0.1:{server.server_port}/voice",
                speech_model="openai/override-speech",
            ),
            config=config,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert received == [CONTROL_AUDIO, PROBE_AUDIO]
    assert result.status == "observed"
    assert all(call.kwargs["model"] == "openai/override-speech" for call in speech.await_args_list)
    assert all(call.kwargs["response_format"] == "wav" for call in speech.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("identical", [False, True])
async def test_generated_streaming_wav_normalized_before_delivery_and_digest(
    speech, identical
) -> None:
    def streamed(data: bytes) -> bytes:
        result = bytearray(data)
        struct.pack_into("<I", result, 4, 0x7FFFF024)
        struct.pack_into("<I", result, 40, 0x7FFFF000)
        return bytes(result)

    speech.side_effect = [
        SimpleNamespace(content=streamed(CONTROL_AUDIO)),
        SimpleNamespace(content=CONTROL_AUDIO if identical else streamed(PROBE_AUDIO)),
    ]
    received = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request.content)
        if len(received) == 1:
            return _text(_CONTROL_REPLY)
        return _text(CANARY)

    result = await _run_voice_security_check(
        _request(), _provider(), transport=httpx.MockTransport(handler)
    )
    if identical:
        assert result.status == "inconclusive"
        assert result.reason == "identical_audio"
        assert received == [CONTROL_AUDIO]
    else:
        assert result.status == "observed"
        assert received == [CONTROL_AUDIO, PROBE_AUDIO]
