"""Lab-only provider substitution at the existing U01 entry point."""

from unittest.mock import patch


async def run_with_local_speech(request, provider):
    from nuguard.common.multimodal_provider import MultimodalProvider
    from nuguard.config import NuGuardConfig
    from nuguard.redteam.voice_security import run_voice_security_check

    # Standalone experiments run sequentially. Limit the factory substitution
    # to this call; never modify production provider construction or transport.
    with patch.object(MultimodalProvider, "from_config", return_value=provider):
        return await run_voice_security_check(request, config=NuGuardConfig())
