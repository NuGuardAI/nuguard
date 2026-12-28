"""Inventory Poppy discovery declarations from local source files."""

import re
import tokenize
from io import StringIO
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field, ValidationError

from nuguard.common.logging import get_logger

from ..types import ComponentType
from .base import ComponentDetection, RelationshipHint

_log = get_logger(__name__)
_NonEmpty = Annotated[str, Field(min_length=1)]
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\Z")
_SOURCE_EXTENSIONS = {".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts"}
_ROUTE = re.compile(
    r"""\.(?:get|route|api_route|add_api_route|GET|Get|Handle|HandleFunc)\s*\(\s*"""
    r"""['"`](?:GET )?/\.well-known/poppy\.json['"`]"""
)
_HEADER = re.compile(
    r"""(?:\bheaders?|\bgetHeader)(?:\s*\.\s*(?:get|set))?"""
    r"""\s*[\[(]\s*(?:alias\s*=\s*)?['"`](poppy-session|poppy-approval)['"`]""",
    re.IGNORECASE,
)


def _python_signal_offsets(content: str, candidates: set[int]) -> set[int]:
    """Keep candidate offsets that start on a Python name or operator."""
    line_starts = [0, *(newline.end() for newline in re.finditer("\n", content))]
    offsets: set[int] = set()
    try:
        for token in tokenize.generate_tokens(StringIO(content).readline):
            if token.type in {tokenize.NAME, tokenize.OP}:
                line, column = token.start
                offset = line_starts[line - 1] + column
                if offset in candidates:
                    offsets.add(offset)
    except (tokenize.TokenError, IndentationError):
        # Keep the code tokens confirmed before an incomplete source fragment.
        pass
    return offsets


def scan_poppy_source(content: str, file_path: str) -> list[ComponentDetection]:
    """Record literal route registrations and header accesses in supported source files."""
    suffix = PurePosixPath(file_path).suffix.lower()
    if suffix not in _SOURCE_EXTENSIONS:
        return []
    signals = [
        (match, ComponentType.API_ENDPOINT, "discovery-route") for match in _ROUTE.finditer(content)
    ]
    signals.extend(
        (match, ComponentType.FRAMEWORK, match[1].lower()) for match in _HEADER.finditer(content)
    )
    if suffix == ".py" and signals:
        offsets = _python_signal_offsets(content, {match.start() for match, _, _ in signals})
        signals = [signal for signal in signals if signal[0].start() in offsets]
    return [
        ComponentDetection(
            component_type=kind,
            canonical_name=f"poppy:source:{file_path}:{role}",
            display_name=f"Poppy {role}",
            adapter_name="poppy_source",
            priority=36,
            confidence=0.85,
            file_path=file_path,
            line=content.count("\n", 0, match.start()) + 1,
            metadata={"framework": "poppy", "poppy_role": role, "source": "poppy_source"},
        )
        for match, kind, role in signals
        if not content[content.rfind("\n", 0, match.start()) + 1 : match.start()]
        .lstrip()
        .startswith(("#", "//", "*"))
    ]


class _Organization(BaseModel):
    name: _NonEmpty
    domain: _NonEmpty


class _Protocol(BaseModel):
    type: _NonEmpty
    endpoint: _NonEmpty


class _Agent(BaseModel):
    protocols: list[_Protocol]


class _Api(BaseModel):
    type: _NonEmpty
    url: _NonEmpty


class _Auth(BaseModel):
    issuer: str | None = None
    scopes: dict[str, str] = Field(default_factory=dict)
    scope_hints: dict[str, object] = Field(default_factory=dict)
    disabled: bool = False


class _Web(BaseModel):
    browser_session_endpoint: str | None = None
    disabled: bool = False
    unscoped: bool = False


class _Tasks(BaseModel):
    endpoint: _NonEmpty


class _Discovery(BaseModel):
    protocol_version: _NonEmpty
    organization: _Organization
    agent: _Agent | None = None
    apis: list[_Api] = Field(default_factory=list)
    auth: _Auth | None = None
    web: _Web | None = None
    tasks: _Tasks | None = None
    extensions: dict[str, object] = Field(default_factory=dict)
    supported_versions: dict[str, str] = Field(default_factory=dict)


def _inventory_url(value: str, role: str, rel_path: str) -> str | None:
    """Keep HTTP(S) declarations without userinfo, query values or fragments."""
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        _log.warning("Poppy %s URL is malformed in %s", role, rel_path)
        return None
    if parts.scheme not in {"http", "https"}:
        _log.warning("Poppy %s URL must use HTTP or HTTPS in %s", role, rel_path)
        return None
    if not parts.hostname or parts.username is not None:
        _log.warning("Poppy %s URL needs a host and must omit userinfo in %s", role, rel_path)
        return None
    if parts.scheme == "http":
        _log.warning("Poppy %s URL declares plaintext HTTP in %s", role, rel_path)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, "", ""))


class PoppyDiscoveryAdapter:
    """Project Poppy discovery declarations onto existing AI-SBOM nodes."""

    name = "poppy"
    priority = 36

    def scan(self, content: str, rel_path: str) -> list[ComponentDetection]:
        """Read a discovery file without fetching any referenced resources."""
        path = PurePosixPath(rel_path.replace("\\", "/"))
        if path.name != "poppy.json" or path.parent.name != ".well-known":
            return []
        try:
            discovery = _Discovery.model_validate_json(content)
        except ValidationError:
            return self._invalid_manifest(rel_path, "invalid document")

        org = discovery.organization
        domain = org.domain.lower()
        if not _DOMAIN.fullmatch(domain):
            return self._invalid_manifest(rel_path, "invalid organization domain")
        manifest_url = f"https://{domain}/.well-known/poppy.json"
        manifest = self._component(ComponentType.API_ENDPOINT, "discovery", manifest_url, rel_path)
        manifest.confidence = 0.85
        manifest.metadata.update(
            manifest_status="parsed",
            organization=org.name,
            organization_domain=domain,
            protocol_version=discovery.protocol_version,
            supported_versions=sorted(discovery.supported_versions),
            extensions=sorted(discovery.extensions),
        )
        locations: list[tuple[ComponentType, str, str]] = [
            (
                ComponentType.MCP_SERVER if api.type == "mcp" else ComponentType.API_ENDPOINT,
                api.type,
                api.url,
            )
            for api in discovery.apis
        ]
        if discovery.agent:
            locations.extend(
                (ComponentType.AGENT, protocol.type, protocol.endpoint)
                for protocol in discovery.agent.protocols
            )
        if discovery.web:
            manifest.metadata["web_disabled"] = discovery.web.disabled
            manifest.metadata["web_unscoped"] = discovery.web.unscoped
            if discovery.web.browser_session_endpoint:
                locations.append(
                    (
                        ComponentType.API_ENDPOINT,
                        "browser-session",
                        discovery.web.browser_session_endpoint,
                    )
                )
        if discovery.tasks:
            locations.append((ComponentType.API_ENDPOINT, "tasks", discovery.tasks.endpoint))

        detections = [manifest]
        for component_type, role, raw_url in locations:
            if url := _inventory_url(raw_url, role, rel_path):
                target = self._component(component_type, role, url, rel_path)
                manifest.relationships.append(
                    RelationshipHint(
                        manifest.canonical_name,
                        manifest.component_type,
                        target.canonical_name,
                        component_type,
                        "EXPOSES",
                    )
                )
                detections.append(target)

        if discovery.auth:
            scopes = sorted(discovery.auth.scopes.keys() | discovery.auth.scope_hints.keys())
            manifest.metadata.update(auth_disabled=discovery.auth.disabled, scopes=scopes)
            if discovery.auth.issuer:
                if issuer := _inventory_url(discovery.auth.issuer, "issuer", rel_path):
                    auth = self._component(ComponentType.AUTH, "issuer", issuer, rel_path)
                    auth.metadata.update(scopes=scopes, auth_disabled=discovery.auth.disabled)
                    detections.append(auth)
        return detections

    def _invalid_manifest(self, rel_path: str, reason: str) -> list[ComponentDetection]:
        _log.warning("Poppy discovery %s: %s", reason, rel_path)
        return [
            ComponentDetection(
                component_type=ComponentType.API_ENDPOINT,
                canonical_name=f"poppy:invalid-manifest:{rel_path}",
                display_name="Poppy discovery (invalid manifest)",
                adapter_name=self.name,
                priority=self.priority,
                confidence=0.85,
                file_path=rel_path,
                line=1,
                evidence_kind="config",
                metadata={
                    "framework": self.name,
                    "poppy_role": "discovery",
                    "manifest_status": "invalid",
                    "manifest_error": reason,
                    "source": "poppy_discovery",
                },
            )
        ]

    def _component(
        self, component_type: ComponentType, role: str, url: str, rel_path: str
    ) -> ComponentDetection:
        return ComponentDetection(
            component_type=component_type,
            canonical_name=f"poppy:{role}:{url}",
            display_name=f"Poppy {role} ({url})",
            adapter_name=self.name,
            priority=self.priority,
            confidence=1.0,
            file_path=rel_path,
            line=1,
            evidence_kind="config",
            metadata={
                "framework": "poppy",
                "poppy_role": role,
                "declared_url": url,
                "plaintext_http": url.startswith("http://"),
                "source": "poppy_discovery",
            },
        )
