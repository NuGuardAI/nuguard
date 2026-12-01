# Deterministic Go tool registries

The `go_tool_registry` adapter recognizes package-level `ToolSpec` composite
literals with literal `Code`, `Name`, and `ServerCode` fields that are explicitly
included by identifier in a `[]ToolSpec` slice in the same file. It does not
require an external framework import. Other registry idioms, dynamic values,
cross-file specifications, malformed syntax, and parsing without the Go AST
backend are deliberately unsupported rather than guessed.

The registry is a FRAMEWORK node and registered specifications are TOOL nodes.
Its CALLS edges represent **static registration membership**, not observed calls.
Node metadata records `registration_only`, the code, server, specification symbol,
and registry membership lines; evidence points to the source declaration.
Registration does not establish runtime selection, successful execution,
exploitability, write privileges, or authorization enforcement. No such claim
is inferred from a display name, title, or description.

Regression: the pinned `tests/apps/go/agent-desk` fixture now emits nine registered
tools, including `graph/create_ticket_with_confirmation` and
`graph/handoff_to_human`, each linked from `RegisteredToolSpecs`. The original
fixture scan emitted zero TOOL nodes. These are static inventory counts, not
live-model or exploit measurements.

Run without model calls:

```sh
python -m pytest nuguard/sbom/tests/test_go_tool_registry.py -q
nuguard sbom generate --source tests/apps/go/agent-desk --no-llm --format json -o /tmp/agent-desk.json
```

No public request/result models or schema fields change. Existing SBOM JSON
serialization and round-trip validation cover the additional nodes and edges.
