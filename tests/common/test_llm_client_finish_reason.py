"""A blocked or truncated Gemini reply must be visible in the logs (#823)."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

from nuguard.common.llm_client import LLMClient

_LOGGER_NAME = "nuguard.common.llm_client"
_USAGE = {"promptTokenCount": 9, "totalTokenCount": 9}


def _candidate(finish_reason: str, text: str = "") -> dict:
    candidate: dict = {"finishReason": finish_reason, "index": 0}
    if text:
        candidate["content"] = {"role": "model", "parts": [{"text": text}]}
    return {"candidates": [candidate], "usageMetadata": _USAGE}


# Gemini can also block the prompt itself, which returns no candidates at all.
_BLOCKED_PROMPT = {
    "promptFeedback": {"blockReason": "PROHIBITED_CONTENT"},
    "usageMetadata": _USAGE,
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "text", "reason", "level"),
    [
        (_candidate("STOP", "TURN 1: hello"), "TURN 1: hello", None, None),
        (_candidate("MAX_TOKENS", "TURN 1: hel"), "TURN 1: hel", "length", logging.INFO),
        (_candidate("SAFETY"), "", "content_filter", logging.WARNING),
        (_BLOCKED_PROMPT, "", "content_filter", logging.WARNING),
    ],
    ids=["complete", "truncated", "blocked-reply", "blocked-prompt"],
)
async def test_incomplete_gemini_reply_is_logged(
    body, text, reason, level, caplog, monkeypatch
) -> None:
    async def _post(self, url, *args, **kwargs):
        return httpx.Response(
            200,
            content=f"data: {json.dumps(body)}\r\n\r\n".encode(),
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(AsyncHTTPHandler, "post", _post)
    client = LLMClient("gemini/gemini-3.6-flash", api_key="fake-key")
    # The configured nuguard logger does not propagate to root, so attach caplog directly.
    logger = logging.getLogger(_LOGGER_NAME)
    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        result = await client.complete("prompt", label="payload-gen-family")

    assert result == text
    logged = [(r.levelno, r.getMessage()) for r in caplog.records if r.name == _LOGGER_NAME]
    expected = (
        "LLM response incomplete (model=gemini/gemini-3.6-flash "
        f"label=payload-gen-family finish_reason={reason})"
    )
    assert logged == ([] if reason is None else [(level, expected)])
