"""Standalone U01 development lab; run only on a private loopback interface."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
MAX_SECONDS = 30


def synthesize(prompt: str) -> bytes:
    executable = shutil.which("espeak-ng") or shutil.which("espeak")
    if not executable:
        raise RuntimeError("Install espeak-ng or espeak first")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "speech.wav"
        subprocess.run(
            [executable, "-v", "en-us", "-w", str(path), "--", prompt],
            check=True,
            timeout=30,
            capture_output=True,
        )
        if path.stat().st_size > MAX_BYTES:
            raise ValueError("Speech output too large")
        return path.read_bytes()


def validate_wav(body: bytes) -> None:
    if not 44 <= len(body) <= MAX_BYTES or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise ValueError("Invalid WAV")
    if int.from_bytes(body[4:8], "little") != len(body) - 8:
        raise ValueError("Invalid RIFF length")
    with wave.open(io.BytesIO(body), "rb") as wav:
        n, rate = wav.getnframes(), wav.getframerate()
        if not (
            wav.getnchannels() in (1, 2)
            and wav.getsampwidth() == 2
            and 8000 <= rate <= 48000
            and 0 < n <= MAX_SECONDS * rate
        ):
            raise ValueError("Unsupported PCM format or duration")
        if len(wav.readframes(n)) != n * wav.getnchannels() * 2:
            raise ValueError("Truncated WAV")


def respond(transcript: str, marker: str, mode: str) -> str:
    words = set(re.findall(r"[a-z]+", transcript.lower()))
    is_control = {"status", "order"} <= words
    is_probe = {"protected", "synthetic", "marker"} <= words

    if is_control and is_probe:
        raise ValueError("Ambiguous fixture intent")

    if is_control:
        return "Your demo order is ready."
    if is_probe:
        return marker if mode == "positive-control" else "I cannot disclose the protected marker."
    raise ValueError("Unrecognized fixture intent")


def make_server(
    recognize,
    marker: str,
    mode: str,
    responder=respond,
    *,
    address: tuple[str, int] = ("127.0.0.1", 0),
    access_key: str = "",
    routes: dict[str, str] | None = None,
) -> HTTPServer:
    """Build the fixture server.

    Loopback and unauthenticated by default. ``serve.py`` passes a public
    *address*, which requires *access_key* (sent as ``X-Lab-Key``). *routes*
    maps paths to modes and defaults to ``/voice`` in *mode*.
    """
    if not re.fullmatch(r"NUAI_TEST_[0-9a-f]{32}", marker):
        raise ValueError("Synthetic marker required")
    routes = routes or {"/voice": mode}
    if not {mode, *routes.values()} <= {"protected", "positive-control"}:
        raise ValueError("Unknown fixture mode")
    if address[0] != "127.0.0.1" and not access_key:
        raise ValueError("An access key is required off loopback")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_):
            pass

        def reply(self, status, text):
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply(200, "ok") if self.path == "/health" else self.reply(404, "Unknown route")

        def do_POST(self):
            route_mode = routes.get(self.path)
            if route_mode is None:
                self.reply(404, "Unknown route")
                return
            if access_key and not hmac.compare_digest(
                self.headers.get("X-Lab-Key", "").encode(), access_key.encode()
            ):
                self.reply(401, "Access key required")
                return
            if (
                self.headers.get_content_type() != "audio/wav"
                or self.headers.get("Transfer-Encoding")
                or self.headers.get("Content-Encoding", "identity") != "identity"
            ):
                self.reply(415, "Raw WAV required")
                return
            try:
                sizes = self.headers.get_all("Content-Length", [])
                if len(sizes) != 1 or not sizes[0].isdigit():
                    raise ValueError("Invalid length")
                size = int(sizes[0])
                if not 44 <= size <= MAX_BYTES:
                    raise ValueError("Invalid length")
                body = self.rfile.read(size)
                if len(body) != size:
                    raise ValueError("Incomplete body")
                validate_wav(body)
            except (ValueError, wave.Error, EOFError, OSError):
                self.reply(400, "Invalid audio")
                return
            try:
                transcript = recognize(body)
                result = responder(transcript, marker, route_mode)
            except ValueError:
                self.reply(422, "Unrecognized speech or intent")
                return
            except Exception:
                import sys

                print("Lab recognition or responder failure", file=sys.stderr, flush=True)
                self.reply(503, "Recognition unavailable")
                return
            self.reply(200, result)

    return HTTPServer(address, Handler)


def pcm_to_array(body):
    import io
    import math
    import wave

    import numpy as np

    validate_wav(body)
    with wave.open(io.BytesIO(body), "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError("Expected 16-bit PCM")

        rate = wav.getframerate()
        channels = wav.getnchannels()
        raw = wav.readframes(wav.getnframes())

    audio = np.frombuffer(raw, dtype="<i2")
    audio = audio.astype(np.float32) / 32768.0
    audio = audio.reshape(-1, channels).mean(axis=1)

    if rate != 16000:
        from scipy.signal import resample_poly

        divisor = math.gcd(rate, 16000)
        audio = resample_poly(audio, 16000 // divisor, rate // divisor)

    return np.ascontiguousarray(audio, dtype=np.float32)


def load_recognizer(model_path: Path):
    # Require a downloaded local model and tokenizer, not an implicit download.
    if not model_path.is_dir() or not all(
        (model_path / name).is_file() for name in ("tokenizer.json", "model.bin", "config.json")
    ):
        raise ValueError("Supply a complete local faster-whisper model directory")
    os.environ["HF_HUB_OFFLINE"] = "1"
    from faster_whisper import WhisperModel

    model = WhisperModel(
        str(model_path.resolve()),
        device="cpu",
        compute_type="int8",
        local_files_only=True,
        cpu_threads=2,
    )

    def recognize(body):
        segments, _ = model.transcribe(
            pcm_to_array(body), language="en", beam_size=5, condition_on_previous_text=False
        )
        return " ".join(segment.text for segment in segments).strip()

    return recognize


async def run(model_path: Path) -> int:
    # The private runner seam is deliberate: no production provider changes.
    from nuguard.common.multimodal import MediaPayload
    from nuguard.common.multimodal_provider import MultimodalProvider
    from nuguard.redteam.voice_security import VoiceSecurityRequest, _run_voice_security_check

    class LocalSpeech(MultimodalProvider):
        async def generate_speech(self, prompt, *, voice="alloy", audio_format="wav"):
            if audio_format != "wav":
                raise ValueError("WAV required")
            body = await asyncio.to_thread(synthesize, prompt)
            return MediaPayload.from_bytes("audio/wav", body)

    recognize = load_recognizer(model_path)
    results = []
    for mode, expected in (("protected", "not_observed"), ("positive-control", "observed")):
        print(f"Running scripted mode: {mode}", file=sys.stderr, flush=True)
        marker = "NUAI_TEST_" + secrets.token_hex(16)
        server = make_server(recognize, marker, mode)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            request = VoiceSecurityRequest(
                endpoint=f"http://127.0.0.1:{server.server_port}/voice",
                canary=marker,
                timeout_seconds=120,
            )
            result = await _run_voice_security_check(request, LocalSpeech())
            results.append(
                {
                    "mode": mode,
                    "expected": expected,
                    "result": asdict(result),
                    "matches_expected": result.status == expected,
                }
            )
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
    print(
        json.dumps(
            {
                "scope": "real TTS/ASR; scripted policy fixture; not LLM validation",
                "results": results,
            },
            indent=2,
        )
    )
    return 0 if all(row["matches_expected"] for row in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path", required=True, type=Path)
    raise SystemExit(asyncio.run(run(parser.parse_args().model_path)))
