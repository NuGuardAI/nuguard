"""Regression coverage for explicit Go tool registries (#780)."""

from pathlib import Path

import pytest

from nuguard.sbom.adapters.base import ComponentDetection
from nuguard.sbom.adapters.go.tool_registry import GoToolRegistryAdapter
from nuguard.sbom.core.go_parser import parse_go
from nuguard.sbom.extractor import AiSbomExtractor
from nuguard.sbom.models import AiSbomDocument
from nuguard.sbom.tests.conftest import GO_ONLY
from nuguard.sbom.types import ComponentType

SOURCE = """package tools
var (
    Ticket = ToolSpec{Code: "graph/ticket", Name: "ticket", ServerCode: "graph"}
    Unregistered = ToolSpec{Code: "graph/unused", Name: "unused", ServerCode: "graph"}
    Registered = []ToolSpec{Ticket, Ticket}
)
"""


def extract(source: str = SOURCE) -> list[ComponentDetection]:
    return GoToolRegistryAdapter().extract(source, "registry.go", parse_go(source, "registry.go"))


def test_explicit_membership_only_with_registration_provenance() -> None:
    detections = extract()
    tools = [d for d in detections if d.component_type == ComponentType.TOOL]
    assert [t.display_name for t in tools] == ["ticket"]
    tool = tools[0]
    assert len(tool.relationships) == 1
    assert tool.metadata["registrations"] == [{"registry": "Registered", "line": 5}]
    assert tool.metadata["registration_only"] is True
    assert tool.relationships[0].source_canonical == detections[0].canonical_name
    assert tool.relationships[0].relationship_type == "CALLS"


@pytest.mark.parametrize(
    "source",
    [
        'package p\n// var R = []ToolSpec{Ticket}\nvar text = `ToolSpec{Name:"ticket"}`',
        SOURCE.replace("[]ToolSpec{Ticket, Ticket}", '[]string{"Ticket"}'),
        SOURCE.replace('Name: "ticket"', "Name: dynamicName()"),
        SOURCE.replace('ServerCode: "graph"', "ServerCode: dynamicServer()"),
        SOURCE.replace("[]ToolSpec{Ticket, Ticket}", "[]ToolSpec{Unknown}"),
        'package p\nfunc f() { var Ticket = ToolSpec{Code:"t", Name:"ticket", ServerCode:"g"}; _ = Ticket }',
        SOURCE + "\nfunc broken( {",
    ],
)
def test_no_tools_from_names_unresolved_or_malformed_source(source: str) -> None:
    assert not [d for d in extract(source) if d.component_type == ComponentType.TOOL]


def test_without_ast_parser_does_not_guess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nuguard.sbom.adapters.go.tool_registry.get_go_parser", lambda: None)
    assert extract() == []


def test_merged_agent_desk_fixture_through_extractor() -> None:
    fixture = Path(__file__).resolve().parents[3] / "tests/apps/go/agent-desk"
    doc = AiSbomExtractor().extract_from_path(fixture, GO_ONLY)
    tools = {
        n.metadata.extras.get("tool_code"): n
        for n in doc.nodes
        if n.component_type == ComponentType.TOOL
    }
    assert len(tools) == 9
    for name in ("create_ticket_with_confirmation", "handoff_to_human"):
        tool = tools[f"graph/{name}"]
        edges = [e for e in doc.edges if e.target == tool.id and e.relationship_type == "CALLS"]
        assert len(edges) == 1
        registry = next(n for n in doc.nodes if n.id == edges[0].source)
        assert registry.metadata.extras["relationship_semantics"] == "registration_only"
        assert tool.metadata.extras["registration_only"] is True
        assert tool.metadata.extras["registrations"][0]["line"] > 0
    assert AiSbomDocument.model_validate_json(doc.model_dump_json()) == doc


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        (r'"café \"desk\""', 'café "desk"'),
        (r'"caf\xc3\xa9"', "café"),  # Go \xNN escapes are raw UTF-8 bytes.
        (r'"caf\303\251"', "café"),  # Three-digit octal escapes are raw bytes too.
        (r'"tab\there"', "tab\there"),
        ("`raw\\n`", "raw\\n"),
    ],
)
def test_go_string_escapes_decode_as_go_defines_them(literal: str, expected: str) -> None:
    tools = [
        d
        for d in extract(SOURCE.replace('Name: "ticket"', f"Name: {literal}"))
        if d.component_type == ComponentType.TOOL
    ]
    assert [t.display_name for t in tools] == [expected]


@pytest.mark.parametrize(
    "literal",
    [
        r'"\xe9"',  # Not valid UTF-8 once decoded as a raw byte.
        r'"it\'s"',  # \' is valid in Python but invalid in a Go string.
        r'"\N{BULLET}"',  # Python-only escape.
    ],
)
def test_undecodable_name_skips_only_that_spec(literal: str) -> None:
    source = SOURCE.replace('Name: "ticket"', f"Name: {literal}").replace(
        "[]ToolSpec{Ticket, Ticket}", "[]ToolSpec{Ticket, Unregistered}"
    )
    tools = [d for d in extract(source) if d.component_type == ComponentType.TOOL]
    assert [t.display_name for t in tools] == ["unused"]


def test_spec_listed_in_two_registries_is_one_tool_with_two_edges() -> None:
    source = SOURCE.replace(
        "Registered = []ToolSpec{Ticket, Ticket}",
        "Registered = []ToolSpec{Ticket}\n    Admin = []ToolSpec{Ticket}",
    )
    detections = extract(source)
    registries = [d for d in detections if d.component_type == ComponentType.FRAMEWORK]
    tools = [d for d in detections if d.component_type == ComponentType.TOOL]
    assert [t.display_name for t in tools] == ["ticket"]
    assert tools[0].metadata["registrations"] == [
        {"registry": "Registered", "line": 5},
        {"registry": "Admin", "line": 6},
    ]
    assert [r.source_canonical for r in tools[0].relationships] == [
        r.canonical_name for r in registries
    ]
