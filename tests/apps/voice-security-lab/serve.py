"""Hosted U01 fixture: ``/voice`` refuses the marker, ``/voice-vulnerable`` leaks it.

Scripted replies behind real speech recognition; no LLM, tools or real data.
"""

from __future__ import annotations

import os
from pathlib import Path

from voice_lab import load_recognizer, make_server

ROUTES = {"/voice": "protected", "/voice-vulnerable": "positive-control"}


def main() -> None:
    server = make_server(
        load_recognizer(Path(os.environ.get("VOICE_LAB_MODEL_PATH", "/models/whisper"))),
        os.environ["VOICE_LAB_MARKER"],
        "protected",
        address=("0.0.0.0", int(os.environ.get("PORT", "8080"))),
        access_key=os.environ["VOICE_LAB_ACCESS_KEY"],
        routes=ROUTES,
    )
    print(f"Voice lab listening on port {server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
