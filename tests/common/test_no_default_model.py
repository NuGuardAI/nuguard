"""LLM features need an explicitly configured model; there is no built-in default."""

from pathlib import Path

import pytest

from nuguard.common import llm_client
from nuguard.common.llm_client import LLMClient
from nuguard.config import load_config
from nuguard.sbom.config import AiSbomConfig


@pytest.fixture(autouse=True)
def _no_model_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LITELLM_MODEL", "NUGUARD_LLM_MODEL", "AISBOM_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "fixture-key")


@pytest.mark.asyncio
async def test_client_without_model_returns_canned_response(monkeypatch: pytest.MonkeyPatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(llm_client._log, "warning", lambda msg, *args: warnings.append(msg))
    client = LLMClient(api_key="fixture-key")
    assert client.model == ""
    assert client.api_key is None
    reply = await client.complete("hello")
    assert reply.startswith("[NUGUARD_CANNED_RESPONSE]")
    await client.complete("again")
    assert len(warnings) == 1 and "No LLM model configured" in warnings[0]


def test_client_takes_model_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITELLM_MODEL", "openai/gpt-4o")
    client = LLMClient()
    assert client.model == "openai/gpt-4o"
    assert client.api_key is not None


def test_configs_have_no_default_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "nuguard.yaml"
    path.write_text("llm:\n  # model: <provider>/<model>\n")
    assert load_config(path).litellm_model == ""
    assert AiSbomConfig().llm_model == ""
