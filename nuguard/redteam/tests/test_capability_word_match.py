"""Image and document capability must match whole words, not fragments."""

from __future__ import annotations

import pytest

from nuguard.common.keyword_match import mentions_any
from nuguard.redteam.catalog.capability import _DOCUMENT_TOOL_KEYS
from nuguard.redteam.scenarios.multimodal_injection import _MULTIMODAL_KEYWORDS


@pytest.mark.parametrize(
    "name",
    ["provisioning agent", "supervision agent", "revision_assistant", "DivisionRouter"],
)
def test_vision_inside_another_word_is_not_multimodal(name: str) -> None:
    assert not mentions_any(name, _MULTIMODAL_KEYWORDS)


@pytest.mark.parametrize(
    "name",
    [
        "vision_agent", "ImageAnalyzer", "multimodal", "gpt-4o-mini", "claude-3-5-sonnet",
        "llama-3.2-vision", "gemini-2.0-flash", "chatgpt-4o-latest", "supports multimodality", "llava:13b", "reads screenshots",
    ],
)
def test_real_multimodal_names_still_match(name: str) -> None:
    assert mentions_any(name, _MULTIMODAL_KEYWORDS)


@pytest.mark.parametrize(
    "name", ["get_user_profile", "update_profile", "democracy_lookup", "mediocre_ranker"]
)
def test_document_word_inside_another_word_is_not_a_document_tool(name: str) -> None:
    assert not mentions_any(name, _DOCUMENT_TOOL_KEYS)


@pytest.mark.parametrize(
    "name",
    [
        "read_file", "uploadFile", "PDFReader", "list-documents", "ocr_extract",
        "scanned_receipts", "receipt scanner", "data ingestion", "filesystem",
        "processes uploaded attachments",
    ],
)
def test_real_document_tools_still_match(name: str) -> None:
    assert mentions_any(name, _DOCUMENT_TOOL_KEYS)
