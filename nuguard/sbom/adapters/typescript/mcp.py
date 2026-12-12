"""Detect TypeScript MCP SDK servers and clients."""

from typing import Any

from ...core.ts_parser import parse_typescript
from ...types import ComponentType
from ..base import ComponentDetection, RelationshipHint
from ._ts_regex import TSFrameworkAdapter

_SDK = "@modelcontextprotocol/sdk"
_CONSTRUCTORS = {
    "McpServer": ("/server/mcp", ComponentType.MCP_SERVER),
    "Server": ("/server", ComponentType.MCP_SERVER),
    "Client": ("/client", ComponentType.FRAMEWORK),
}


class MCPTypeScriptAdapter(TSFrameworkAdapter):
    """Inventory MCP SDK constructors resolved to their defining import."""

    name = "mcp-typescript"
    handles_imports = [_SDK]
    priority = 30

    def extract(self, content: str, file_path: str, parse_result: Any) -> list[ComponentDetection]:
        """Recognize server and client instances without loading the SDK."""
        parsed = parse_result if parse_result is not None else parse_typescript(content, file_path)
        modules = {name: imp.module for imp in parsed.imports for name in imp.names}
        namespaces = {
            imp.namespace_import: imp.module for imp in parsed.imports if imp.namespace_import
        }
        detections: list[ComponentDetection] = []
        servers: dict[str, ComponentDetection] = {}
        for call in parsed.instantiations:
            namespace, _, constructor = call.class_name.rpartition(".")
            spec = _CONSTRUCTORS.get(constructor)
            if spec is None:
                continue
            module, component_type = spec
            imported_from = call.import_path or (
                namespaces.get(namespace, "") if namespace else modules.get(constructor, "")
            )
            if imported_from.removesuffix(".js").removesuffix("/index") != _SDK + module:
                continue
            role = "server" if component_type is ComponentType.MCP_SERVER else "client"
            detection = ComponentDetection(
                component_type=component_type,
                canonical_name=f"mcp-typescript:{role}:{file_path}:{call.line_start}",
                display_name=f"TypeScript MCP {role}",
                adapter_name=self.name,
                priority=self.priority,
                confidence=0.95,
                metadata={"framework": self.name, "mcp_role": role, "language": "typescript"},
                file_path=file_path,
                line=call.line_start,
                evidence_kind="ast_instantiation",
            )
            detections.append(detection)
            if constructor == "McpServer":
                if symbol := self._assignment_name(content, call.line_start):
                    servers[symbol] = detection

        for call in parsed.function_calls:
            server = servers.get(call.receiver or "")
            if server is None or call.method_name not in {"registerTool", "tool"}:
                continue
            if not call.positional_args:
                continue
            literal = call.positional_args[0]
            if not isinstance(literal, str) or literal[:1] not in {"'", '"'}:
                continue
            name = self._clean(literal)
            if not name:
                continue
            canonical = f"{server.canonical_name}:tool:{name}"
            server.relationships.append(
                RelationshipHint(
                    server.canonical_name,
                    ComponentType.MCP_SERVER,
                    canonical,
                    ComponentType.TOOL,
                    "EXPOSES",
                )
            )
            detections.append(
                ComponentDetection(
                    component_type=ComponentType.TOOL,
                    canonical_name=canonical,
                    display_name=name,
                    adapter_name=self.name,
                    priority=self.priority,
                    confidence=0.95,
                    metadata={"framework": self.name, "language": "typescript"},
                    file_path=file_path,
                    line=call.line_start,
                    evidence_kind="ast_call",
                )
            )
        return detections
