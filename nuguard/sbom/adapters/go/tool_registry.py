"""Detect explicit package-level Go ToolSpec registries.

A CALLS edge means registry membership, not observed execution. Only typed
ToolSpec literals with literal Code/Name/ServerCode and explicit membership in
a typed slice qualify. Names, comments and unregistered specifications do not.
"""

from __future__ import annotations

from typing import Any

from ...core.go_parser import GoParseResult, get_go_parser
from ...normalization import canonicalize_text
from ...types import ComponentType
from ..base import ComponentDetection, RelationshipHint
from ._go_base import GoFrameworkAdapter


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8") if node else ""


def _string(node: Any, source: bytes) -> str | None:
    if node is None or len(node.named_children) != 1:
        return None
    value = node.named_children[0]
    raw = _text(value, source)
    if value.type == "raw_string_literal":
        return raw[1:-1]
    if value.type == "interpreted_string_literal":
        return _go_unquote(raw[1:-1])
    return None


_SIMPLE_ESCAPES = {
    "a": b"\a",
    "b": b"\b",
    "f": b"\f",
    "n": b"\n",
    "r": b"\r",
    "t": b"\t",
    "v": b"\v",
    "\\": b"\\",
    '"': b'"',
}
_HEX = frozenset("0123456789abcdefABCDEF")


def _go_unquote(body: str) -> str | None:
    """Decode a Go interpreted string body as the Go spec defines it.

    \\xNN and three-digit octal escapes are raw bytes, \\u/\\U are code points,
    and anything Go rejects (\\', \\N{...}, surrogates, octal above 255) or a
    result that is not valid UTF-8 returns None, so only that spec is skipped.
    """
    out = bytearray()
    i, n = 0, len(body)
    while i < n:
        char = body[i]
        if char == "\n" or char == '"':
            return None
        if char != "\\":
            out += char.encode("utf-8")
            i += 1
            continue
        if i + 1 >= n:
            return None
        esc = body[i + 1]
        if esc in _SIMPLE_ESCAPES:
            out += _SIMPLE_ESCAPES[esc]
            i += 2
        elif esc == "x":
            digits = body[i + 2 : i + 4]
            if len(digits) != 2 or not set(digits) <= _HEX:
                return None
            out.append(int(digits, 16))
            i += 4
        elif esc in "01234567":
            digits = body[i + 1 : i + 4]
            if len(digits) != 3 or not set(digits) <= set("01234567"):
                return None
            value = int(digits, 8)
            if value > 0xFF:
                return None
            out.append(value)
            i += 4
        elif esc in "uU":
            width = 4 if esc == "u" else 8
            digits = body[i + 2 : i + 2 + width]
            if len(digits) != width or not set(digits) <= _HEX:
                return None
            code = int(digits, 16)
            if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                return None
            out += chr(code).encode("utf-8")
            i += 2 + width
        else:
            return None
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return None


class GoToolRegistryAdapter(GoFrameworkAdapter):
    """Extract statically registered tool specifications, without running Go."""

    name = "go_tool_registry"
    priority = 55
    handles_imports: list[str] = []

    def can_handle(self, imports_present: object) -> bool:
        """Local registries need no framework import."""
        return isinstance(imports_present, GoParseResult) and "ToolSpec" in imports_present.source

    def extract(self, content: str, file_path: str, parse_result: Any) -> list[ComponentDetection]:
        parser = get_go_parser()
        if parser is None:
            return []  # Do not guess membership with a regex fallback.
        source = content.encode("utf-8")
        tree = parser.parse(source)
        if tree.root_node.has_error:
            return []
        specs: dict[str, tuple[dict[str, str], Any]] = {}
        registries: list[tuple[str, Any]] = []
        # Restrict to package declarations: local/shadowed variables are not registries.
        for declaration in tree.root_node.named_children:
            if declaration.type != "var_declaration":
                continue
            declarations = [
                child
                for group in declaration.named_children
                for child in (group.named_children if group.type == "var_spec_list" else [group])
            ]
            for spec in declarations:
                if spec.type != "var_spec":
                    continue
                names = spec.children_by_field_name("name")
                values = spec.child_by_field_name("value")
                if len(names) != 1 or values is None or len(values.named_children) != 1:
                    continue
                literal = values.named_children[0]
                if literal.type != "composite_literal":
                    continue
                typ = literal.child_by_field_name("type")
                body = literal.child_by_field_name("body")
                if typ is None or body is None:
                    continue
                variable = _text(names[0], source)
                if (
                    typ.type == "slice_type"
                    and _text(typ.child_by_field_name("element"), source) == "ToolSpec"
                ):
                    registries.append((variable, body))
                elif _text(typ, source) == "ToolSpec":
                    fields: dict[str, str] = {}
                    for item in body.named_children:
                        if item.type != "keyed_element":
                            continue
                        key = _text(item.child_by_field_name("key"), source)
                        value = _string(item.child_by_field_name("value"), source)
                        if value is not None:
                            fields[key] = value
                    if all(fields.get(key) for key in ("Code", "Name", "ServerCode")):
                        specs[variable] = (fields, literal)
        detections: list[ComponentDetection] = []
        tools: dict[str, ComponentDetection] = {}
        for variable, body in registries:
            members = [
                item.named_children[0]
                for item in body.named_children
                if item.type == "literal_element"
                and len(item.named_children) == 1
                and item.named_children[0].type == "identifier"
            ]
            registered = [
                (_text(member, source), member)
                for member in members
                if _text(member, source) in specs
            ]
            if not registered:
                continue
            registry = ComponentDetection(
                ComponentType.FRAMEWORK,
                canonicalize_text(f"go_tool_registry:{file_path}:{variable}"),
                variable,
                self.name,
                self.priority,
                0.85,
                metadata={
                    "language": "golang",
                    "detection_kind": "static_tool_registry",
                    "relationship_semantics": "registration_only",
                },
                file_path=file_path,
                line=body.start_point.row + 1,
                snippet=_text(body, source)[:500],
                evidence_kind="ast_instantiation",
            )
            detections.append(registry)
            for identifier, member in registered:
                fields, literal = specs[identifier]
                tool = tools.get(identifier)
                if tool is None:
                    tool = ComponentDetection(
                        ComponentType.TOOL,
                        canonicalize_text(f"go_tool_registry:{file_path}:{identifier}"),
                        fields["Name"],
                        self.name,
                        self.priority,
                        0.85,
                        metadata={
                            "language": "golang",
                            "tool_code": fields["Code"],
                            "server_code": fields["ServerCode"],
                            "registered": True,
                            "registration_only": True,
                            "spec_variable": identifier,
                            "registrations": [],
                        },
                        file_path=file_path,
                        line=literal.start_point.row + 1,
                        snippet=_text(literal, source)[:500],
                        evidence_kind="ast_instantiation",
                    )
                    tools[identifier] = tool
                    detections.append(tool)
                registration = {"registry": variable, "line": member.start_point.row + 1}
                if registration not in tool.metadata["registrations"]:
                    tool.metadata["registrations"].append(registration)
                    tool.relationships.append(
                        RelationshipHint(
                            registry.canonical_name,
                            registry.component_type,
                            tool.canonical_name,
                            tool.component_type,
                            "CALLS",
                        )
                    )
        return detections
