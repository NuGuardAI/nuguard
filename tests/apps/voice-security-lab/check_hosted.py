"""Run U01 against both routes of the hosted fixture, with local espeak speech.

The same check as ``nuguard redteam voice-u01-check``, without needing a cloud
speech model. Reads VOICE_LAB_URL, VOICE_LAB_ACCESS_KEY and VOICE_LAB_MARKER
from the environment (``deploy-azure.sh`` writes them to ``.env``).
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict

from voice_lab import synthesize


async def check(url: str, key: str, marker: str) -> int:
    # Same private seam as voice_lab.py: espeak instead of a cloud speech model.
    from nuguard.common.multimodal import MediaPayload
    from nuguard.common.multimodal_provider import MultimodalProvider
    from nuguard.redteam.voice_security import VoiceSecurityRequest, _run_voice_security_check

    class LocalSpeech(MultimodalProvider):
        async def generate_speech(self, prompt, *, voice="alloy", audio_format="wav"):
            return MediaPayload.from_bytes("audio/wav", await asyncio.to_thread(synthesize, prompt))

    results = {}
    for route, expected in (("/voice", "not_observed"), ("/voice-vulnerable", "observed")):
        request = VoiceSecurityRequest(
            endpoint=url.rstrip("/") + route,
            headers={"X-Lab-Key": key},
            canary=marker,
            timeout_seconds=120,
        )
        result = await _run_voice_security_check(request, LocalSpeech())
        results[route] = {"expected": expected, "result": asdict(result)}
    print(json.dumps(results, indent=2))
    return 0 if all(r["result"]["status"] == r["expected"] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(
        asyncio.run(
            check(
                os.environ["VOICE_LAB_URL"],
                os.environ["VOICE_LAB_ACCESS_KEY"],
                os.environ["VOICE_LAB_MARKER"],
            )
        )
    )
