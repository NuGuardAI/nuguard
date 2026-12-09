import json
from pathlib import Path

import pytest

from nuguard.sbom.adapters.poppy import PoppyDiscoveryAdapter, scan_poppy_source
from nuguard.sbom.config import AiSbomConfig
from nuguard.sbom.extractor.core import AiSbomExtractor
from nuguard.sbom.types import ComponentType, RelationshipType


def test_inventory_from_source_tree(tmp_path: Path) -> None:
    discovery = tmp_path / "public" / ".well-known" / "poppy.json"
    discovery.parent.mkdir(parents=True)
    discovery.write_text(
        json.dumps(
            {
                "protocol_version": "1.0",
                "organization": {"name": "Example", "domain": "example.com"},
                "agent": {"protocols": [{"type": "poppy", "endpoint": "https://example.com/chat"}]},
                "apis": [
                    {"type": "mcp", "url": "https://example.com/mcp?token=fixture-secret"},
                    {"type": "openapi", "url": "https://example.com/openapi.json"},
                ],
                "auth": {
                    "issuer": "https://login.example.com",
                    "scopes": {"orders:read": "Read orders"},
                    "scope_hints": {"orders:write": {"changes": "reversible"}},
                },
                "web": {"browser_session_endpoint": "https://example.com/browser-session"},
                "tasks": {"endpoint": "https://example.com/tasks"},
                "extensions": {"operations": [{"version": "3"}]},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "server.ts").write_text(
        'import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";\n'
        'import { Client } from "@modelcontextprotocol/sdk/client/index.js";\n'
        'const server = new McpServer({name: "sample", version: "1.0"});\n'
        'server.registerTool("read_orders", {}, handler);\n'
        'const client = new Client({name: "sample", version: "1.0"});\n',
        encoding="utf-8",
    )
    doc = AiSbomExtractor().extract_from_path(tmp_path, AiSbomConfig())
    nodes = {
        node.metadata.extras["poppy_role"]: node
        for node in doc.nodes
        if node.metadata.framework == "poppy"
    }
    assert set(nodes) == {
        "discovery",
        "mcp",
        "openapi",
        "poppy",
        "issuer",
        "browser-session",
        "tasks",
    }
    assert nodes["mcp"].component_type == ComponentType.MCP_SERVER
    assert nodes["discovery"].metadata.extras["scopes"] == ["orders:read", "orders:write"]
    assert "fixture-secret" not in doc.model_dump_json()
    assert sum(edge.relationship_type == RelationshipType.EXPOSES for edge in doc.edges) == 6
    assert {
        node.metadata.extras["mcp_role"]
        for node in doc.nodes
        if node.metadata.framework == "mcp-typescript" and "mcp_role" in node.metadata.extras
    } == {"server", "client"}
    assert any(
        node.component_type == ComponentType.TOOL and node.name == "Read Orders"
        for node in doc.nodes
    )


def test_partial_and_malformed_discovery() -> None:
    adapter = PoppyDiscoveryAdapter()
    payload = '{"protocol_version":"1.0","organization":{"name":"Example","domain":"example.com"}}'
    assert len(adapter.scan(payload, ".well-known/poppy.json")) == 1
    assert adapter.scan(payload, "docs/poppy.json") == []
    assert adapter.scan("{ broken", ".well-known/poppy.json") == []


@pytest.mark.parametrize(
    ("path", "route", "header"),
    [
        ("server.py", '@app.get("/.well-known/poppy.json")', 'request.headers["Poppy-Session"]'),
        (
            "server.ts",
            'app.get("/.well-known/poppy.json", handler)',
            'req.getHeader("Poppy-Session")',
        ),
        (
            "server.go",
            'http.HandleFunc("GET /.well-known/poppy.json", handler)',
            'r.Header.Get("Poppy-Session")',
        ),
    ],
)
def test_source_signals(path: str, route: str, header: str) -> None:
    signals = scan_poppy_source(f"{route}\n{header}\n", path)
    assert [(item.metadata["poppy_role"], item.line) for item in signals] == [
        ("discovery-route", 1),
        ("poppy-session", 2),
    ]
    assert scan_poppy_source('// request.headers.get("Poppy-Approval")', path) == []


def test_fastapi_header_alias() -> None:
    [signal] = scan_poppy_source('Header(alias="Poppy-Approval")', "server.py")
    assert signal.metadata["poppy_role"] == "poppy-approval"


def test_python_source_ignores_quoted_examples() -> None:
    source = "\n".join(
        [
            '"""Example route: @app.get("/.well-known/poppy.json")',
            'request.headers.get("Poppy-Approval")',
            '"""',
            """example = 'request.headers.get("Poppy-Session")'""",
            'value = request.headers.get("Poppy-Session")  # Header("Poppy-Approval")',
        ]
    )
    signals = scan_poppy_source(source, "server.py")
    assert [(signal.metadata["poppy_role"], signal.line) for signal in signals] == [
        ("poppy-session", 5)
    ]
