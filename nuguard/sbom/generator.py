"""Thin wrapper around AiSbomExtractor for the nuguard CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nuguard.common.url_sanitization import sanitize_repository_url

from .config import AiSbomConfig
from .extractor import AiSbomExtractor
from .models import AiSbomDocument


class SbomGenerator:
    """Generates an AI-SBOM by scanning source directories."""

    def __init__(self, config: AiSbomConfig | None = None) -> None:
        self.config = config or AiSbomConfig()
        self._extractor = AiSbomExtractor()

    def from_path(self, source: Path, output: Path | None = None) -> AiSbomDocument:
        """Scan *source* and return an AiSbomDocument."""
        doc = self._extractor.extract_from_path(source, self.config)
        if output is not None:
            from .serializer import AiSbomSerializer
            output.write_text(AiSbomSerializer.to_json(doc), encoding="utf-8")
        return doc

    def from_repo(
        self,
        url: str,
        ref: str | None = None,
        output: Path | None = None,
        *,
        token: str | None = None,
    ) -> AiSbomDocument:
        """Clone *url* at *ref* and return an AiSbomDocument.

        ``ref=None`` (the default) clones the repository's default branch,
        matching ``AiSbomExtractor.extract_from_repo``'s semantics. If *url*
        targets a GitHub subfolder (``.../tree/<ref>/<subpath>`` or the bare
        shorthand ``.../org/repo/<subpath>``), the subfolder is resolved
        automatically — see ``AiSbomExtractor.extract_from_repo``, which
        performs this detection itself.
        """
        source_ref = sanitize_repository_url(url)
        # *token* authenticates the clone without being put in the URL (see
        # nuguard.sbom.extractor.git_auth). Passed only when set.
        auth: dict[str, Any] = {"token": token} if token else {}
        doc = self._extractor.extract_from_repo(
            url, ref, self.config, source_ref=source_ref, **auth
        )
        if output is not None:
            from .serializer import AiSbomSerializer
            output.write_text(AiSbomSerializer.to_json(doc), encoding="utf-8")
        return doc
