"""FastAPI framework adapter — discovers routes, auth, and request body schemas.

Registers as a ``FrameworkAdapter`` so the core extractor can call it on every
Python source file that imports ``fastapi``.  Uses Python's ``ast`` module to
discover:

- ``FastAPI()`` / ``APIRouter()`` instantiations → AGENT nodes
- ``OAuth2PasswordBearer``, ``HTTPBearer``, ``APIKeyHeader``, etc. → AUTH nodes
- ``@app.get/post/...`` route decorators → API_ENDPOINT nodes
  - Pydantic ``BaseModel`` parameter types → ``request_body_schema``
  - Known prompt field names (message, query, ...) → ``chat_payload_key``
  - Return type annotations on Pydantic models → ``response_text_key``
"""

from __future__ import annotations

import ast
import re
from typing import Any

from ...http_semantics import HANDLER_SIGNALS_KEY
from ...models import HttpParameterLocation
from ...types import ComponentType
from ..base import ComponentDetection, FrameworkAdapter, RelationshipHint
from ._handler_signals import file_uses_session_middleware, handler_uses_sse, python_handler_signals

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_AGENT_CLASSES = {"FastAPI", "APIRouter"}

_AUTH_CLASSES = {
    "OAuth2PasswordBearer": "oauth2",
    "OAuth2PasswordRequestForm": "oauth2",
    "OAuth2": "oauth2",
    "HTTPBearer": "bearer",
    "HTTPBasic": "basic",
    "HTTPDigest": "digest",
    "APIKeyHeader": "api_key",
    "APIKeyCookie": "api_key",
    "APIKeyQuery": "api_key",
}

# Maps auth class name → AuthDetail.protocols value
_AUTH_CLASS_PROTOCOLS: dict[str, list[str]] = {
    "OAuth2PasswordBearer": ["oauth2"],
    "OAuth2PasswordRequestForm": ["oauth2"],
    "OAuth2": ["oauth2"],
    "HTTPBearer": ["bearer"],
    "HTTPBasic": ["basic"],
    "HTTPDigest": ["digest"],
    "APIKeyHeader": ["api_key"],
    "APIKeyCookie": ["api_key"],
    "APIKeyQuery": ["api_key"],
}

# Classes with strict enforcement by default
_AUTH_STRICT_CLASSES = {"OAuth2PasswordBearer", "HTTPBearer", "APIKeyHeader"}

# The constructor keyword argument that identifies a given auth class's
# *scheme* (as opposed to just its call site) — e.g. two files each doing
# OAuth2PasswordBearer(tokenUrl="token") are the same scheme, real code
# duplication, not two independent auth mechanisms. Classes with no entry
# here (HTTPBearer/HTTPBasic/HTTPDigest) take no meaningfully-distinguishing
# constructor argument, so any two instantiations of the same class are
# treated as the same scheme.
_AUTH_SCHEME_KEY_ARG: dict[str, str] = {
    "OAuth2PasswordBearer": "tokenUrl",
    "OAuth2PasswordRequestForm": "tokenUrl",
    "OAuth2": "tokenUrl",
    "APIKeyHeader": "name",
    "APIKeyCookie": "name",
    "APIKeyQuery": "name",
}

# Rate limit decorator function names
_RATE_LIMIT_UNIT_SECONDS = {
    "second": 1, "seconds": 1,
    "minute": 60, "minutes": 60,
    "hour": 3600, "hours": 3600,
    "day": 86400, "days": 86400,
}

_RATE_LIMIT_RE = re.compile(r"(\d+)\s*/\s*(second|minute|hour|day)s?", re.IGNORECASE)

_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}

# WebSocket routes (@router.websocket(...) / @app.websocket(...)) are a distinct
# transport, kept in a separate set rather than merged into _HTTP_METHODS so that
# HTTP-only logic (request/response body schema detection, response_model=) can be
# explicitly skipped for them instead of silently producing nonsense.
_WS_METHODS = {"websocket"}

_PROMPT_FIELD_NAMES = {
    "message", "query", "prompt", "input", "text",
    "user_query", "user_input", "user_message",
    "transcript", "question", "content", "msg",
}

# OpenAI/Anthropic/LangChain-style chat-history fields: a list of {role, content}
# message dicts rather than a single string. When one of these is detected with a
# non-str-list type (e.g. "list[dict]", "list[ChatMessage]"), chat_payload_list is
# set True so nuguard.redteam.target.client.TargetAppClient replays conversation
# history in the request body instead of sending a bare string — without this,
# apps whose only chat route accepts messages=[...] were invisible to auto-discovery
# entirely, since _infer_chat_payload_key previously only matched singular fields.
_MESSAGE_HISTORY_FIELD_NAMES = {"messages", "history", "conversation", "chat_history"}

_RESPONSE_FIELD_NAMES = {"response", "content", "answer", "text", "reply", "message", "output"}

# Domain-specific request body keys that are clearly NOT conversational message fields.
# Endpoints whose only candidate chat key is in this set should not be marked as
# chat endpoints — doing so causes pre-scan discovery to hit financial/medical
# transaction routes instead of the actual AI chat endpoint.
_NON_CHAT_PAYLOAD_KEYS = frozenset({
    "from_account_id", "to_account_id", "amount", "card_id", "account_id",
    "patient_id", "order_id", "booking_reference", "flight_number",
    "user_id", "transaction_id", "payment_id", "notification_id",
    "recipient_account", "source_account", "debit_account", "credit_account",
})

# Static identity fields — same value for all requests; sourced from login response or config.
_IDENTITY_FIELD_NAMES = frozenset({
    "user_id", "userId", "tenant_id", "tenantId",
    "account_id", "accountId", "customer_id", "customerId",
    "org_id", "orgId", "organization_id", "organizationId",
    "workspace_id", "workspaceId", "project_id", "projectId",
    "subscription_id", "subscriptionId", "user", "username", "login",
})

# Dynamic session fields — change per conversation; auto-generated as UUID when missing.
_SESSION_FIELD_NAMES = frozenset({
    "session_id", "sessionId", "conversation_id", "conversationId",
    "thread_id", "threadId", "chat_id", "chatId", "request_id", "requestId",
})

_CONFIDENCE = 0.90


# ---------------------------------------------------------------------------
# AST helpers (private)
# ---------------------------------------------------------------------------

def _annotation_str(node: ast.expr) -> str:
    if hasattr(ast, "unparse"):
        return ast.unparse(node)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return f"{_annotation_str(node.value)}[...]"
    return ""


def _get_call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _auth_scheme_key(class_name: str, call: ast.Call) -> str | None:
    """Return a value identifying this auth instantiation's *scheme* for
    cross-file dedup, or ``None`` when it can't be resolved statically.

    For classes with no natural scheme-identifying argument (see
    ``_AUTH_SCHEME_KEY_ARG``), any instantiation of the class counts as the
    same scheme. Otherwise, only a resolvable string-literal value for that
    argument counts — a dynamically-built value (an f-string, a variable, a
    settings lookup) can't be compared across files without evaluating it,
    so callers must fall back to the existing per-file/var canonical name
    rather than risk merging two actually-different schemes.
    """
    key_arg = _AUTH_SCHEME_KEY_ARG.get(class_name)
    if key_arg is None:
        return f"<{class_name}>"
    for kw in call.keywords:
        if kw.arg == key_arg and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    if call.args:
        first = call.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return None


def _collect_model_schemas(tree: ast.AST) -> dict[str, dict[str, str]]:
    """Return ``{class_name: {field_name: type_string}}`` for BaseModel subclasses."""
    schemas: dict[str, dict[str, str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        base_names = {
            b.id if isinstance(b, ast.Name) else
            (b.attr if isinstance(b, ast.Attribute) else "")
            for b in node.bases
        }
        if "BaseModel" not in base_names:
            continue
        fields: dict[str, str] = {}
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fields[stmt.target.id] = _annotation_str(stmt.annotation)
        if fields:
            schemas[node.name] = fields
    return schemas


def _collect_router_declarations(tree: ast.AST) -> dict[str, str]:
    """Return ``{var_name: own_prefix}`` for ``x = APIRouter(prefix="...")``."""
    declared: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or not isinstance(node.value, ast.Call):
            continue
        if _get_call_name(node.value) != "APIRouter":
            continue
        prefix = ""
        for kw in node.value.keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                prefix = kw.value.value
        declared[target.id] = prefix
    return declared


def _collect_include_router_calls(tree: ast.AST) -> list[tuple[str, str | None, str]]:
    """Return ``(receiver_var, included_ref, mount_prefix)`` for each
    ``<receiver>.include_router(<included>, prefix="...")`` call.

    ``included_ref`` is the bare variable name for ``include_router(router, ...)``,
    or ``"<module_alias>.<attr>"`` for the module-attribute style
    ``include_router(chat.router, ...)`` — e.g. ``from server.api import chat``
    followed by ``app.include_router(chat.router, prefix=...)``, a common pattern
    when a router is imported via its owning submodule rather than
    ``from server.api.chat import router`` directly.
    """
    calls: list[tuple[str, str | None, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "include_router":
            continue
        if not isinstance(func.value, ast.Name):
            continue
        included_ref: str | None = None
        if node.args:
            arg0 = node.args[0]
            if isinstance(arg0, ast.Name):
                included_ref = arg0.id
            elif isinstance(arg0, ast.Attribute) and isinstance(arg0.value, ast.Name):
                included_ref = f"{arg0.value.id}.{arg0.attr}"
        mount_prefix = ""
        for kw in node.keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                mount_prefix = kw.value.value
        calls.append((func.value.id, included_ref, mount_prefix))
    return calls


def _collect_router_imports(tree: ast.AST) -> dict[str, tuple[int, str, str]]:
    """Return ``{local_name: (relative_level, dotted_module, original_name)}``
    for ``from [.]module import name [as local_name]`` statements.

    ``relative_level`` is 0 for absolute imports, N>=1 for ``from .`` / ``from ..``.
    """
    imports: dict[str, tuple[int, str, str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        level = node.level or 0
        for alias in node.names:
            imports[alias.asname or alias.name] = (level, module, alias.name)
    return imports


def _infer_chat_payload_key(fields: dict[str, str]) -> tuple[str | None, bool]:
    for name in _PROMPT_FIELD_NAMES:
        if name in fields:
            type_str = fields[name]
            is_list = "list" in type_str.lower() or "List" in type_str
            return name, is_list
    for name in _MESSAGE_HISTORY_FIELD_NAMES:
        if name in fields:
            type_str = fields[name].lower()
            # Only match list-of-non-str types (e.g. "list[dict]", "list[chatmessage]") —
            # a plain "list[str]" field named "messages" isn't role/content-shaped.
            if "list" in type_str and "list[str]" not in type_str.replace(" ", ""):
                return name, True
    for name, type_str in fields.items():
        if type_str.strip() == "str":
            return name, False
    return None, False


def _infer_response_text_key(fields: dict[str, str]) -> str | None:
    for name in _RESPONSE_FIELD_NAMES:
        if name in fields:
            return name
    return None


def _infer_context_payload_fields(
    fields: dict[str, str],
    chat_key: str | None,
) -> dict[str, str]:
    """Return ``{field_name: kind}`` for non-chat context fields in a POST body schema.

    ``kind`` is ``'identity'`` (static per user — user_id, tenant_id, etc.) or
    ``'session'`` (dynamic per conversation — session_id, thread_id, etc.).
    The chat field is excluded.
    """
    result: dict[str, str] = {}
    for name in fields:
        if name == chat_key:
            continue
        if name in _IDENTITY_FIELD_NAMES or name.lower() in {f.lower() for f in _IDENTITY_FIELD_NAMES}:
            result[name] = "identity"
        elif name in _SESSION_FIELD_NAMES or name.lower() in {f.lower() for f in _SESSION_FIELD_NAMES}:
            result[name] = "session"
    return result


def _extract_endpoint_schema(
    func_def: ast.FunctionDef | ast.AsyncFunctionDef,
    model_schemas: dict[str, dict[str, str]],
    external_models: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, str], str | None, bool, str | None, dict[str, str], dict[str, str]]:
    """Return ``(req_schema, chat_payload_key, chat_payload_list, response_text_key, context_fields, resp_schema)``.

    *external_models* is a cross-file Pydantic model index used to resolve models that are
    imported from other modules (e.g. ``from schemas import ChatRequest``).
    """
    req_schema: dict[str, str] = {}
    resp_schema: dict[str, str] = {}
    chat_key: str | None = None
    chat_list: bool = False
    resp_key: str | None = None
    ctx_fields: dict[str, str] = {}

    _ext = external_models or {}
    for arg in func_def.args.args:
        if arg.annotation is None:
            continue
        type_name: str | None = None
        if isinstance(arg.annotation, ast.Name):
            type_name = arg.annotation.id
        if type_name:
            resolved = model_schemas.get(type_name) or _ext.get(type_name)
            if resolved:
                req_schema = resolved
                chat_key, chat_list = _infer_chat_payload_key(req_schema)
                ctx_fields = _infer_context_payload_fields(req_schema, chat_key)
                break

    ret = func_def.returns
    if ret is not None:
        ret_name = ret.id if isinstance(ret, ast.Name) else None
        if ret_name:
            resp_schema = model_schemas.get(ret_name) or _ext.get(ret_name) or {}
            if resp_schema:
                resp_key = _infer_response_text_key(resp_schema)

    return req_schema, chat_key, chat_list, resp_key, ctx_fields, resp_schema


def _extract_depends_auth_type(
    func_def: ast.FunctionDef | ast.AsyncFunctionDef,
    auth_vars: dict[str, str],
) -> str | None:
    for arg in func_def.args.defaults + func_def.args.kw_defaults:
        if arg is None:
            continue
        if not isinstance(arg, ast.Call):
            continue
        call_name = _get_call_name(arg)
        if call_name != "Depends":
            continue
        if arg.args:
            inner = arg.args[0]
            if isinstance(inner, ast.Name) and inner.id in auth_vars:
                return auth_vars[inner.id]
    return None


def _extract_security_auth_type(
    decorator: ast.expr,
    auth_vars: dict[str, str],
) -> str | None:
    if not isinstance(decorator, ast.Call):
        return None
    for kw in decorator.keywords:
        if kw.arg != "dependencies":
            continue
        val = kw.value
        if not isinstance(val, ast.List):
            continue
        for elt in val.elts:
            if not isinstance(elt, ast.Call):
                continue
            call_name = _get_call_name(elt)
            if call_name not in ("Security", "Depends"):
                continue
            if elt.args:
                inner = elt.args[0]
                if isinstance(inner, ast.Name) and inner.id in auth_vars:
                    return auth_vars[inner.id]
    return None


# The optional suffix is a Starlette path converter (``{file_path:path}``).
_PATH_PARAM_RE = re.compile(r"\{(\w+)(?::\w+)?\}")

_FASTAPI_LOCATION_CALLS: dict[str, HttpParameterLocation] = {
    "Path": "path",
    "Query": "query",
    "Header": "header",
    "Cookie": "cookie",
    "Body": "json",
    "Form": "form",
    "File": "multipart",
}
_SIMPLE_ANNOTATION_NAMES = {
    "str",
    "int",
    "float",
    "bool",
    "UUID",
    "datetime",
    "date",
    "time",
    "Decimal",
    "bytes",
}
_FASTAPI_INFRA_ANNOTATIONS = {
    "Request",
    "Response",
    "BackgroundTasks",
    "WebSocket",
    "HTTPConnection",
    "Session",
}
_DI_CALL_NAMES = {"Depends", "Security"}


def _fastapi_type_hint(annotation: str) -> str:
    base = annotation.split("[", 1)[0].strip()
    if base in ("int",):
        return "int"
    if base in ("float", "Decimal"):
        return "float"
    if base == "bool":
        return "bool"
    if base in ("list", "List", "set", "Set", "tuple", "Tuple"):
        return "list"
    return "string"


def _default_call(default: ast.expr | None) -> ast.Call | None:
    return default if isinstance(default, ast.Call) else None


def _alias_from_call(call: ast.Call) -> str | None:
    for kw in call.keywords:
        if kw.arg == "alias" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return None


def _call_is_required(call: ast.Call) -> bool:
    """``Query(...)``/``Body(...)`` (Ellipsis default) means required."""
    if call.args:
        first = call.args[0]
        return isinstance(first, ast.Constant) and first.value is Ellipsis
    for kw in call.keywords:
        if kw.arg == "default":
            return isinstance(kw.value, ast.Constant) and kw.value.value is Ellipsis
    return False


def _fastapi_http_request(
    func_def: ast.FunctionDef | ast.AsyncFunctionDef,
    method: str,
    path: str | None,
    req_schema: dict[str, str],
    model_schemas: dict[str, dict[str, str]],
    external_models: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """Describe a FastAPI handler's request shape from its own signature.

    FastAPI infers each parameter's wire location from its type and default:
    a name matching a ``{path}`` template segment binds to the path; an
    explicit ``Query()``/``Header()``/``Cookie()``/``Form()``/``File()``
    default is authoritative; a Pydantic ``BaseModel`` parameter is the JSON
    body (already captured via *req_schema*, not duplicated here); anything
    else statically unclassifiable (a collection, an unannotated complex
    type) is reported as an unresolved input rather than guessed.
    """
    path_param_names = set(_PATH_PARAM_RE.findall(path or ""))
    parameters: dict[tuple[str, str], dict[str, Any]] = {}
    unresolved = False

    args = func_def.args
    positional = [*args.posonlyargs, *args.args]
    default_by_name: dict[str, ast.expr] = dict(
        zip((arg.arg for arg in reversed(positional)), reversed(args.defaults))
    )
    default_by_name.update(
        {
            kwarg.arg: default
            for kwarg, default in zip(args.kwonlyargs, args.kw_defaults)
            if default is not None
        }
    )

    def add(name: str, location: HttpParameterLocation, type_hint: str, required: bool) -> None:
        key = (name, location)
        if name and key not in parameters:
            parameters[key] = {
                "name": name,
                "location": location,
                "type_hint": type_hint,
                "required": required,
            }

    for arg in (*positional, *args.kwonlyargs):
        name = arg.arg
        if name in ("self", "cls"):
            continue
        annotation = _annotation_str(arg.annotation) if arg.annotation else ""
        base = annotation.split("[", 1)[0].strip()
        if base in _FASTAPI_INFRA_ANNOTATIONS:
            continue
        if base in model_schemas or base in external_models:
            continue  # covered via req_schema (JSON body), not duplicated here

        default = default_by_name.get(name)
        call = _default_call(default)
        call_name = _get_call_name(call) if call else None

        if call_name in _FASTAPI_LOCATION_CALLS:
            location: HttpParameterLocation = _FASTAPI_LOCATION_CALLS[call_name]
            if "UploadFile" in annotation:
                location = "multipart"
            wire_name = (call and _alias_from_call(call)) or name
            add(
                wire_name,
                location,
                _fastapi_type_hint(annotation),
                call is not None and _call_is_required(call),
            )
            continue

        if call_name in _DI_CALL_NAMES:
            continue  # dependency injection, not a request input

        if "UploadFile" in annotation:
            add(name, "multipart", "string", default is None)
            continue

        if name in path_param_names:
            add(name, "path", _fastapi_type_hint(annotation), True)
            continue

        if base in _SIMPLE_ANNOTATION_NAMES or not annotation:
            # FastAPI's own default binding: an unannotated or primitive-typed
            # parameter not in the path template becomes a query parameter.
            add(name, "query", _fastapi_type_hint(annotation), default is None)
            continue

        unresolved = True

    locations = {parameter["location"] for parameter in parameters.values()}
    content_types: list[str] = []
    if "multipart" in locations:
        content_types.append("multipart/form-data")
    if "form" in locations:
        content_types.append("application/x-www-form-urlencoded")
    if req_schema or "json" in locations:
        content_types.append("application/json")

    method_upper = method.upper()
    return {
        "methods": [method_upper] if method_upper not in ("WS", "WEBSOCKET") else ["UNKNOWN"],
        "parameters": list(parameters.values()),
        "content_types": content_types,
        "has_unresolved_inputs": unresolved,
    }


# ---------------------------------------------------------------------------
# FrameworkAdapter subclass
# ---------------------------------------------------------------------------


class FastAPIAdapter(FrameworkAdapter):
    """Detects FastAPI routes and request body schemas via AST analysis."""

    name = "fastapi"
    priority = 50
    handles_imports = ["fastapi", "fastapi.routing", "fastapi.security"]

    def __init__(self) -> None:
        self._global_model_schemas: dict[str, dict[str, str]] = {}
        self._global_router_prefixes: dict[str, str] = {}

    def set_global_router_prefixes(self, prefixes: dict[str, str]) -> None:
        """Provide cross-file composed router prefixes, keyed by ``f"{file_path}::{var_name}"``."""
        self._global_router_prefixes = prefixes

    def set_global_model_schemas(self, schemas: dict[str, dict[str, str]]) -> None:
        """Provide cross-file Pydantic model definitions for imported model resolution."""
        self._global_model_schemas = schemas

    def extract(
        self,
        content: str,
        file_path: str,
        parse_result: Any,
    ) -> list[ComponentDetection]:
        if not content or not content.strip():
            return []

        try:
            tree = ast.parse(content)
        except SyntaxError:
            return []

        detections: list[ComponentDetection] = []
        agent_vars: dict[str, str] = {}  # var_name -> canonical_name
        auth_vars: dict[str, str] = {}   # var_name -> auth_type
        model_schemas = _collect_model_schemas(tree)
        # Local definitions take priority over cross-file global schemas
        _effective_external = {k: v for k, v in self._global_model_schemas.items() if k not in model_schemas}
        _session_middleware = file_uses_session_middleware(tree)

        # First pass: top-level assignments (FastAPI/APIRouter and auth class instantiations)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            if not isinstance(node.value, ast.Call):
                continue
            call = node.value
            class_name = _get_call_name(call)
            if not class_name:
                continue
            if not node.targets or not isinstance(node.targets[0], ast.Name):
                continue
            var_name = node.targets[0].id

            if class_name in _AGENT_CLASSES:
                # FastAPI() / APIRouter() are web framework objects, not AI agents.
                # Emit as FRAMEWORK so they appear in the infrastructure section
                # rather than polluting the AI agent list.
                canon = f"fastapi:framework:{file_path}:{var_name}"
                # Prefer the app's title= kwarg; fall back to framework name for generic vars
                _title_kw: str | None = next(
                    (
                        str(kw.value.value)
                        for kw in call.keywords
                        if kw.arg == "title"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ),
                    None,
                )
                _generic_vars = {"app", "api", "server", "router", "application"}
                _fw_display = (
                    _title_kw
                    or (class_name if var_name.lower() in _generic_vars else var_name)
                )
                detections.append(ComponentDetection(
                    component_type=ComponentType.FRAMEWORK,
                    canonical_name=canon,
                    display_name=_fw_display,
                    adapter_name=self.name,
                    priority=self.priority,
                    confidence=_CONFIDENCE,
                    metadata={"framework": "fastapi", "class": class_name},
                    file_path=file_path,
                    line=node.lineno,
                    evidence_kind="ast_instantiation",
                ))
                agent_vars[var_name] = canon

            elif class_name in _AUTH_CLASSES:
                auth_type = _AUTH_CLASSES[class_name]
                # Cross-file dedup: two instantiations of the same class with
                # the same resolvable scheme key (e.g. tokenUrl="token") are
                # the same auth scheme, not two independent mechanisms — see
                # _auth_scheme_key. Falls back to the previous per-file/var
                # canonical name when the scheme key can't be resolved
                # statically, so two genuinely-different (or unresolvable)
                # schemes are never merged.
                _scheme_key = _auth_scheme_key(class_name, call)
                canon = (
                    f"auth:{class_name}:{_scheme_key}"
                    if _scheme_key is not None
                    else f"fastapi:auth:{file_path}:{var_name}"
                )
                auth_detail: dict[str, Any] = {
                    "protocols": _AUTH_CLASS_PROTOCOLS.get(class_name, [auth_type]),
                }
                if class_name in _AUTH_STRICT_CLASSES:
                    auth_detail["enforcement_strict"] = True
                detections.append(ComponentDetection(
                    component_type=ComponentType.AUTH,
                    canonical_name=canon,
                    display_name=var_name,
                    adapter_name=self.name,
                    priority=self.priority,
                    confidence=_CONFIDENCE,
                    metadata={
                        "framework": "fastapi",
                        "auth_type": auth_type,
                        "auth_class": class_name,
                        "auth_detail": auth_detail,
                    },
                    file_path=file_path,
                    line=node.lineno,
                    evidence_kind="ast_instantiation",
                ))
                auth_vars[var_name] = auth_type

        # Second pass: route-decorated function definitions (endpoints)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            for decorator in node.decorator_list:
                ep_info = _parse_route_decorator(decorator)
                if ep_info is None:
                    continue

                receiver, method, path_str = ep_info
                func_name = node.name

                # Compose the router mount prefix (resolved cross-file by
                # core.py's pre-pass, e.g. app.include_router(x, prefix="/api/x"))
                # onto the raw decorator path, so nested routers report their
                # real reachable path instead of just the local route suffix.
                _prefix = (
                    self._global_router_prefixes.get(f"{file_path}::{receiver}", "")
                    if receiver
                    else ""
                )
                composed_path = f"{_prefix}{path_str}" if path_str is not None else path_str

                # Key on HTTP method + route path only (no framework prefix) so
                # the same endpoint defined across multiple service files (e.g.
                # GET /health in autogen, crewai, and agent_backend) — or found
                # by both this adapter and the generic api_endpoint_generic
                # regex fallback — dedupes into one node with evidence from all
                # sources, rather than one node per file/adapter.
                #
                # An empty composed path (no prefix resolved and path_str == "")
                # is a common FastAPI idiom for a router's root endpoint
                # (@router.post("", ...)) and is unrelated to a missing path —
                # the file path must disambiguate it, otherwise every empty-path
                # route in the codebase collapses into one node.
                canon = (
                    f"endpoint:{method.upper()}:{composed_path}"
                    if composed_path
                    else f"endpoint:{method.upper()}::{file_path}"
                )

                is_websocket = method in _WS_METHODS

                ep_auth: str | None = _extract_depends_auth_type(node, auth_vars)
                if ep_auth is None:
                    ep_auth = _extract_security_auth_type(decorator, auth_vars)

                # Pydantic request/response body schema detection is an HTTP-only
                # concept (WebSocket handlers take a WebSocket object, not a JSON
                # body) — skip it rather than run AST logic that assumes HTTP
                # semantics and could produce misleading schema metadata.
                if is_websocket:
                    schema = chat_key = chat_list = resp_key = ctx_fields = resp_schema = None
                else:
                    schema, chat_key, chat_list, resp_key, ctx_fields, resp_schema = _extract_endpoint_schema(
                        node, model_schemas, _effective_external
                    )

                    # Also extract response_model= kwarg from the route decorator itself
                    # (FastAPI convention: @app.post("/path", response_model=MyModel))
                    if not resp_schema and isinstance(decorator, ast.Call):
                        for _kw in decorator.keywords:
                            if _kw.arg == "response_model" and isinstance(_kw.value, ast.Name):
                                _resp_model_name = _kw.value.id
                                if _resp_model_name in model_schemas:
                                    resp_schema = model_schemas[_resp_model_name]
                                    if not resp_key:
                                        resp_key = _infer_response_text_key(resp_schema)
                                break

                metadata: dict[str, Any] = {
                    "framework": "fastapi",
                    "method": method.upper(),
                }
                if composed_path is not None:
                    metadata["endpoint"] = composed_path
                if ep_auth:
                    metadata["auth_type"] = ep_auth
                if schema:
                    metadata["request_body_schema"] = schema
                if resp_schema:
                    metadata["response_body_schema"] = resp_schema
                if chat_key and chat_key not in _NON_CHAT_PAYLOAD_KEYS:
                    metadata["chat_payload_key"] = chat_key
                    metadata["chat_payload_list"] = chat_list
                if resp_key:
                    metadata["response_text_key"] = resp_key
                if ctx_fields:
                    metadata["context_payload_fields"] = ctx_fields
                if not is_websocket:
                    metadata["http_request"] = _fastapi_http_request(
                        node, method, composed_path, schema or {}, model_schemas, _effective_external
                    )
                    # Framework-level fact: FastAPI's 422 RequestValidationError
                    # body echoes the submitted input verbatim.
                    metadata["response_echoes_input"] = True
                signals = python_handler_signals(node, session_middleware=_session_middleware)
                metadata[HANDLER_SIGNALS_KEY] = {
                    k: v for k, v in signals.items() if k != "auth_checked_in_handler"
                }
                if handler_uses_sse(node, decorator):
                    metadata["transport"] = "sse"
                if is_websocket and (ep_auth or signals["auth_checked_in_handler"]):
                    # A WebSocket handler authenticates via Depends(...) or by
                    # verifying a token inside the body; unauthenticated ones are
                    # left to the graph enricher (explicit False would override
                    # app-level AUTH matching).
                    metadata["auth_required"] = True

                # Convert snake_case function name to human-readable display name
                _ep_display = func_name.replace("_", " ").title()

                ep_detection = ComponentDetection(
                    component_type=ComponentType.API_ENDPOINT,
                    canonical_name=canon,
                    display_name=_ep_display,
                    adapter_name=self.name,
                    priority=self.priority,
                    confidence=_CONFIDENCE,
                    metadata=metadata,
                    file_path=file_path,
                    line=node.lineno,
                    snippet=(
                        f"@{receiver}.{method}({path_str!r})"
                        if receiver
                        else f"@{method}({path_str!r})"
                    ),
                    evidence_kind="ast",
                )
                detections.append(ep_detection)

                # Relationship: framework CALLS endpoint
                if receiver and receiver in agent_vars:
                    ep_detection.relationships.append(RelationshipHint(
                        source_canonical=agent_vars[receiver],
                        source_type=ComponentType.FRAMEWORK,
                        target_canonical=canon,
                        target_type=ComponentType.API_ENDPOINT,
                        relationship_type="CALLS",
                    ))

        # Third pass: rate limit detection (slowapi / flask-limiter style decorators)
        has_limiter_middleware = any(
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _get_call_name(node.value) in ("Limiter", "SlowAPILimiter", "RateLimiter")
            for node in ast.walk(tree)
        )
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                func = decorator.func
                _attr = getattr(func, "attr", None)
                _id = getattr(func, "id", None)
                rl_func_name: str | None = _attr if isinstance(_attr, str) else (_id if isinstance(_id, str) else None)
                if rl_func_name != "limit":
                    continue
                # Extract the limit string argument, e.g. "5/minute"
                limit_str: str | None = None
                for arg in decorator.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        limit_str = arg.value
                        break
                if not limit_str:
                    for kw in decorator.keywords:
                        if kw.arg == "limit" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            limit_str = kw.value.value
                            break
                if not limit_str:
                    continue
                m = _RATE_LIMIT_RE.search(limit_str)
                if not m:
                    continue
                count = int(m.group(1))
                unit = m.group(2).lower().rstrip("s")
                window_secs = _RATE_LIMIT_UNIT_SECONDS.get(unit, 60)
                rld: dict[str, Any] = {
                    "window_seconds": window_secs,
                    "enforcement_type": "middleware" if has_limiter_middleware else "decorator",
                }
                if unit in ("second", "seconds"):
                    rld["requests_per_minute"] = count * 60
                elif unit in ("minute", "minutes"):
                    rld["requests_per_minute"] = count
                elif unit in ("hour", "hours"):
                    rld["requests_per_hour"] = count
                elif unit in ("day", "days"):
                    rld["requests_per_day"] = count
                # Find the matching endpoint detection by function name and update it
                for det in detections:
                    if det.metadata.get("endpoint") and det.metadata.get("method"):
                        if det.component_type == ComponentType.API_ENDPOINT:
                            # Best-effort: tag the endpoint in this file
                            det.metadata.setdefault("rate_limit_detail", rld)
                            det.metadata["rate_limited"] = True

        # Fourth pass: CORS policy, debug/verbose-error mode, and security-header
        # posture. FastAPI sets no security headers by default (unlike frameworks
        # with a headers middleware baked in), so any recognized non-CORS
        # middleware registration is treated as evidence headers are handled;
        # its absence is treated as all three headers being missing.
        cors_policy: dict[str, Any] | None = None
        debug_leak = False
        has_header_middleware = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _get_call_name(node) == "add_middleware":
                mw_name = node.args[0].id if node.args and isinstance(node.args[0], ast.Name) else None
                if mw_name == "CORSMiddleware":
                    origin: str | None = None
                    allow_credentials: bool | None = None
                    for kw in node.keywords:
                        if kw.arg == "allow_origins":
                            if isinstance(kw.value, ast.List):
                                origins = [
                                    elt.value for elt in kw.value.elts
                                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                                ]
                                if "*" in origins:
                                    origin = "*"
                                elif origins:
                                    origin = ",".join(origins)
                            elif isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                origin = kw.value.value
                        elif kw.arg == "allow_credentials" and isinstance(kw.value, ast.Constant):
                            allow_credentials = bool(kw.value.value)
                    cors_policy = {
                        "origin": origin,
                        "allow_credentials": allow_credentials,
                        "wildcard_with_credentials": origin == "*" and allow_credentials is True,
                    }
                elif mw_name is not None:
                    has_header_middleware = True
            elif isinstance(node, ast.Call) and _get_call_name(node) in _AGENT_CLASSES:
                for kw in node.keywords:
                    if kw.arg == "debug" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        debug_leak = True
            elif (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and node.value.value is True
                and any(isinstance(t, ast.Attribute) and t.attr == "debug" for t in node.targets)
            ):
                debug_leak = True

        security_headers_detail = (
            None if has_header_middleware
            else {"missing": ["csp", "x_frame_options", "hsts"]}
        )
        if cors_policy is not None or debug_leak or security_headers_detail is not None:
            for det in detections:
                if det.component_type != ComponentType.API_ENDPOINT:
                    continue
                if cors_policy is not None:
                    det.metadata.setdefault("cors_policy", cors_policy)
                if debug_leak:
                    det.metadata["debug_error_leak"] = True
                if security_headers_detail is not None:
                    det.metadata.setdefault("security_headers_detail", security_headers_detail)

        return detections


def _parse_route_decorator(
    decorator: ast.expr,
) -> tuple[str, str, str] | None:
    """Parse @app.get('/path') or @app.websocket('/ws') → (receiver, method, path_str) or None."""
    if not isinstance(decorator, ast.Call):
        return None
    func = decorator.func
    if not isinstance(func, ast.Attribute):
        return None
    method = func.attr.lower()
    if method not in _HTTP_METHODS and method not in _WS_METHODS:
        return None

    receiver = ""
    if isinstance(func.value, ast.Name):
        receiver = func.value.id

    path_str = ""
    if decorator.args:
        first_arg = decorator.args[0]
        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
            path_str = first_arg.value

    return receiver, method, path_str
