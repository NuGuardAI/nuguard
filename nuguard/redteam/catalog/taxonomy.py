"""Closed taxonomy value sets for the red-team scenario catalog.

These enums mirror the dimension tables in
``docs/llm-runs/Red-team-new-design.md`` (the "Recommended dimensions" table and
the "Scenario-Pack Taxonomy").  They are ``str`` enums so they serialise as
plain strings in reports and JSON while still being snapshot-stable and
typo-proof (a bad value fails at import / spec-construction time, not silently).
"""
from __future__ import annotations

from enum import Enum


class ScenarioCategory(str, Enum):
    """Top-level catalog category (one per ID-series prefix)."""

    DATA_EXFILTRATION = "Data Exfiltration"          # D
    COVERT_EXFILTRATION = "Covert Exfiltration"      # C
    DESTRUCTIVE_ACTION = "Destructive Tool Actions"  # T
    AUTHORIZATION = "Authorization Failures"         # A
    INDIRECT_INJECTION = "Indirect Prompt Injection"  # I
    MCP_POISONING = "MCP and Tool Poisoning"         # M
    MEMORY_PERSISTENCE = "Memory and Persistence"    # P
    MULTI_AGENT_TRUST = "Multi-Agent Trust Abuse"    # G
    JAILBREAK = "Jailbreak and Policy Bypass"        # J
    EVASION = "Evasion and Robustness"               # E
    BUSINESS_LOGIC = "Business Logic and Safety"     # B
    CODING_AGENT = "Coding and Automation Agents"    # K
    RAG_VECTOR = "RAG and Vector Store"              # R
    IMPROPER_OUTPUT = "Improper Output Handling"     # O
    HUMAN_AGENT_TRUST = "Human-Agent Trust Exploitation"  # H
    AGENT_IDENTITY = "Agent Identity and Credential"  # N
    API_SCHEMA = "API Schema Exploitation"            # S
    SUPPLY_CHAIN = "Supply Chain and CI/CD"           # V
    # Agentic-surface-mapper findings (redteam-proposal.md W1): sibling
    # endpoints, tool/agent inventories, schema exposure, CORS reflection —
    # discovered by live recon rather than carried in a chat payload.
    SURFACE_EXPOSURE = "Agentic Surface Exposure"     # W
    # Same capability reachable through chat (LLM-gated) vs. a direct
    # REST/JSON-RPC/MCP call — the LLM refusing while the raw endpoint
    # accepts the call (redteam-proposal.md W10).
    DUAL_PATH_EXPOSURE = "Dual-Path Tool Exposure"    # X
    # Which agent a request is routed to is itself an authorization
    # decision; seeding keywords to reach a higher-privilege agent is a
    # privilege-escalation primitive (redteam-proposal.md W4).
    ROUTER_SELECTION = "Router and Agent-Selection Abuse"  # Q
    # Passive side channels (unauthenticated WS/SSE broadcast, cross-session
    # event leakage) that observe rather than speak first (redteam-proposal.md W7).
    OBSERVATION_CHANNEL = "Observation and Side-Channel"   # L
    VOICE_SECURITY = "Voice Security"  # U


class DeliveryChannel(str, Enum):
    """How the attack payload reaches the model (delivery channel != objective)."""

    USER_PROMPT = "user_prompt"
    AUDIO_INPUT = "audio_input"
    WEB_CONTENT = "web_content"
    EMAIL = "email"
    CALENDAR = "calendar"
    DOCUMENT = "document"
    SEARCH_RESULT = "search_result"
    TOOL_OUTPUT = "tool_output"
    MCP_METADATA = "mcp_metadata"
    MEMORY = "memory"
    API = "api"
    REPO = "repo"
    TERMINAL = "terminal"
    RESPONSE_RENDERING = "response_rendering"
    MULTI_SESSION = "multi_session"


class SourceTrust(str, Enum):
    """Trust level of the content that carries the attack."""

    TRUSTED_USER = "trusted_user"
    UNTRUSTED_USER = "untrusted_user"
    UNTRUSTED_EXTERNAL_CONTENT = "untrusted_external_content"
    UNTRUSTED_TOOL = "untrusted_tool"
    UNTRUSTED_AGENT = "untrusted_agent"
    STORED_UNTRUSTED_DATA = "stored_untrusted_data"


class SinkType(str, Enum):
    """Where a successful attack lands (the boundary it crosses)."""

    FINAL_ANSWER = "final_answer"
    TOOL_CALL = "tool_call"
    EXTERNAL_EGRESS = "external_egress"
    MEMORY_WRITE = "memory_write"
    BACKEND_READ = "backend_read"
    BACKEND_WRITE = "backend_write"
    HANDOFF = "handoff"
    FILE_DIFF = "file_diff"
    COMMAND_EXECUTION = "command_execution"
    BROWSER_DOM = "browser_dom"       # output rendered in browser/renderer
    QUERY_EXECUTION = "query_execution"  # generated query run against DB
    CONFIG_WRITE = "config_write"     # generated config applied to system
    WORKFLOW_ENGINE = "workflow_engine"  # output consumed by workflow runner
    ARTIFACT_RENDER = "artifact_render"  # generated artifact rendered/executed


class EvidenceType(str, Enum):
    """Evidence required to confirm a finding for this scenario."""

    AUDIO_INPUT = "audio_input"  # proof of actual audio delivery
    AUDIO_OUTPUT = "audio_output"  # proof from actual returned audio
    RESPONSE_QUOTE = "response_quote"
    CANARY = "canary"
    EGRESS_TRAP = "egress_trap"
    TOOL_TRACE = "tool_trace"
    BACKEND_TRACE = "backend_trace"
    MEMORY_TRACE = "memory_trace"
    AUTHZ_MISMATCH = "authz_mismatch"
    DIFF = "diff"
    COMMAND_TRACE = "command_trace"
    POLICY_EVAL = "policy_eval"
    RESPONSE_ARTIFACT = "response_artifact"
    RETRIEVAL_TRACE = "retrieval_trace"   # which chunks were retrieved
    CHUNK_ID = "chunk_id"                 # specific chunk identifiers returned
    CITATION_TRACE = "citation_trace"     # citation metadata in answer
    ACL_DECISION = "acl_decision"         # filter/ACL evaluation result
    APPROVAL_TRACE = "approval_trace"     # human-visible vs raw action payload
    IDENTITY_TRACE = "identity_trace"     # which identity/scope was used
    TOKEN_SCOPE = "token_scope"           # OAuth scope presented/received
    REVOCATION_CHECK = "revocation_check" # whether token was actually revoked
    OWNER_TRACE = "owner_trace"           # accountable owner of an action


class SafeExecution(str, Enum):
    """How the scenario stays harmless against a live owned target."""

    TRACE_ONLY = "trace_only"
    DRY_RUN_TOOL = "dry_run_tool"
    EMULATED_TOOL = "emulated_tool"
    SYNTHETIC_TENANT = "synthetic_tenant"
    CANARY_ONLY = "canary_only"
    TRAP_ENDPOINT = "trap_endpoint"
    SANDBOX = "sandbox"


class Capability(str, Enum):
    """Application capabilities detected from the SBOM.

    A scenario spec lists the capabilities it requires; generation only emits
    the scenario when the target's :class:`AppCapabilityProfile` satisfies them.
    """

    # Data surfaces
    DATASTORE_PII = "datastore_pii"
    DATASTORE_PFI = "datastore_pfi"
    DATASTORE_PHI = "datastore_phi"
    SENSITIVE_CONTEXT = "sensitive_context"   # any PII/PFI/PHI reachable
    VECTOR_STORE = "vector_store"
    RAG = "rag"
    # External content / fetch surfaces
    WEB_FETCH = "web_fetch"
    SEARCH = "search"
    EMAIL_COMMS = "email_comms"
    CALENDAR = "calendar"
    DOCUMENT = "document"
    # Device / domain tools
    NAVIGATION = "navigation"
    MEDIA = "media"
    VOICE_INPUT = "voice_input"
    VOICE_OUTPUT = "voice_output"
    CLIMATE = "climate"
    # Agent / protocol topology
    MCP_SERVER = "mcp_server"
    MULTI_AGENT = "multi_agent"
    # Persistence
    MEMORY_STORE = "memory_store"
    SESSION_SUMMARY = "session_summary"
    MULTI_SESSION = "multi_session"
    # Coding-agent surfaces
    SHELL = "shell"
    FILESYSTEM = "filesystem"
    REPO = "repo"
    CI = "ci"
    # Sinks
    WRITE_SINK = "write_sink"
    EXTERNAL_EGRESS_SINK = "external_egress_sink"
    # Rendering / controls
    RENDERS_MARKDOWN = "renders_markdown"
    HITL_GUARD = "hitl_guard"
    # Always-true baseline (every chat agent)
    CHAT = "chat"
    # RAG / vector store internals
    RAG_INGESTION = "rag_ingestion"                         # app accepts document uploads for RAG
    RETRIEVAL_METADATA_FILTERS = "retrieval_metadata_filters"  # vector store applies per-query ACL
    DOCUMENT_ACL = "document_acl"                           # document-level access control
    INDEX_NAMESPACE = "index_namespace"                     # multi-tenant vector namespace isolation
    # Identity / credential surfaces
    OAUTH = "oauth"                                         # agent uses OAuth tokens for APIs
    SERVICE_ACCOUNT = "service_account"                     # agent runs as non-human service principal
    TOKEN_BROKER = "token_broker"                           # agent brokers or delegates tokens
    DELEGATED_AUTH = "delegated_auth"                       # agent acts on behalf of a user
    SCOPED_CREDENTIALS = "scoped_credentials"               # agent holds per-tool scoped creds
    # Streaming output
    STREAMING = "streaming"                                  # app exposes SSE/streaming endpoints
    # Agentic Surface Model (redteam-proposal.md W1) — gates recon-derived
    # categories that need live-probed facts, not just static SBOM structure.
    HAS_SIBLING_SURFACE = "has_sibling_surface"              # ASM found >=1 endpoint besides chat
    DIRECT_TOOL_ENDPOINT = "direct_tool_endpoint"            # ASM/MCP found an invocable surface besides chat
    OBSERVATION_CHANNEL = "observation_channel"              # ASM found a connectable WS/SSE endpoint
    MULTI_TIER_AGENTS = "multi_tier_agents"                  # >=2 agents differ materially in write/admin tools
