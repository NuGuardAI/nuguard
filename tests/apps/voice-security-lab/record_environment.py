"""Record local lab provenance without collecting credentials or raw audio."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
import shutil
import subprocess
from pathlib import Path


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
    args = parser.parse_args()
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
                "note": "Fingerprints identify local files, not proof of which weights a running server loaded.",
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
