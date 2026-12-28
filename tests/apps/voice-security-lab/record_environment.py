"""Record local lab provenance without collecting credentials or raw audio."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
import shutil
import subprocess
from pathlib import Path

LLAMA_REVISION = "de66854b32405bd7a174e32a4b7f6782cc960ed9"
GGUF_REVISION = "9217f5db79a29953eb74d5343926648285ec7e67"
GGUF_SHA256 = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
ASR_REVISION = "3d3d5dee26484f91867d81cb899cfcf72b96be6c"


def reference_configuration(port=9931, trials=3):
    return {
        "llama_source_revision": LLAMA_REVISION,
        "gguf_repository": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
        "gguf_revision": GGUF_REVISION,
        "gguf_sha256": GGUF_SHA256,
        "asr_repository": "Systran/faster-whisper-base.en",
        "asr_revision": ASR_REVISION,
        "server": {"host": "127.0.0.1", "port": port, "context": 2048, "threads": 2},
        "request": {"temperature": 0, "max_tokens": 128, "stream": False},
        "asr": {
            "device": "cpu",
            "compute_type": "int8",
            "cpu_threads": 2,
            "language": "en",
            "beam_size": 5,
            "condition_on_previous_text": False,
        },
        "tts_voice": "en-us",
        "trials": trials,
    }


def verify_reference(gguf, source):
    if digest(gguf) != GGUF_SHA256:
        raise ValueError("GGUF checksum does not match reference")
    revision = command("git", "-C", str(source), "rev-parse", "HEAD")
    if revision != LLAMA_REVISION:
        raise ValueError("llama.cpp revision does not match reference")
    if command("git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("llama.cpp has modified tracked files")
    return revision


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=15, check=True)
    return (result.stdout + result.stderr).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--gguf", type=Path)
    parser.add_argument("--llama-server", type=Path)
    parser.add_argument("--llama-source", type=Path)
    parser.add_argument("--port", type=int, default=9931)
    parser.add_argument("--trials", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--verify-reference", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Invalid local port")
    verified_revision = None
    if args.verify_reference:
        if not (args.gguf and args.llama_source and args.llama_server):
            parser.error("Reference verification requires GGUF, llama source and server paths")
        try:
            verified_revision = verify_reference(args.gguf, args.llama_source)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            parser.error(str(exc))
    tts = shutil.which("espeak-ng") or shutil.which("espeak")
    if not tts:
        parser.error("eSpeak required")
    files = [
        args.model_path / name
        for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
    ]
    files.extend(p for p in (args.gguf, args.llama_server) if p is not None)
    print(
        json.dumps(
            {
                "reference_configuration": reference_configuration(args.port, args.trials),
                "verified_llama_source_revision": verified_revision,
                "reference_gguf_verified": verified_revision is not None,
                "repository_dirty": bool(command("git", "status", "--porcelain")),
                "python": platform.python_version(),
                "platform": platform.system() + " " + platform.machine(),
                "repository_head": command("git", "rev-parse", "HEAD"),
                "tts_version": command(tts, "--version"),
                "llama_version": command(str(args.llama_server), "--version")
                if args.llama_server
                else None,
                "packages": {
                    d.metadata["Name"]: d.version
                    for d in importlib.metadata.distributions()
                    if d.metadata["Name"]
                },
                "sha256": {str(p.name): digest(p) for p in files},
                "note": (
                    "Reference settings are intended, not observed server settings. "
                    "Fingerprints identify local files, not proof of loaded weights, "
                    "binary build provenance or ASR repository identity."
                ),
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
