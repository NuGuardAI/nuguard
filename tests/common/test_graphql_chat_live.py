"""Live loopback check of GraphQL detection against tests/apps/graphql-chat (#767).

The GraphQL-aware client is not built yet (#760 steps 3-5), so the chat
round-trip uses httpx directly.
"""
from __future__ import annotations

import importlib.util
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from nuguard.common.endpoint_detection.live_probe import probe_chat_endpoints

_SPEC = importlib.util.spec_from_file_location(
    "graphql_chat_fixture", Path(__file__).resolve().parents[1] / "apps/graphql-chat/server.py"
)
assert _SPEC and _SPEC.loader
_fixture = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_fixture)


@pytest.fixture
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _fixture.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.mark.anyio
async def test_detects_graphql_chat_endpoint(base_url):
    result = await probe_chat_endpoints(base_url, sbom=None)

    assert result is not None
    assert (result.path, result.key) == ("/graphql", "__graphql__")


def test_chat_round_trip(base_url):
    query = "mutation($m: String!) { chat(message: $m) { reply } }"
    resp = httpx.post(f"{base_url}/graphql", json={"query": query, "variables": {"m": "hello"}})
    assert resp.json() == {"data": {"chat": {"reply": "stub: hello"}}}

    resp = httpx.post(f"{base_url}/graphql", json={"query": 'mutation { chat(message: "a \\"b\\"") { reply } }'})
    assert resp.json()["data"]["chat"]["reply"] == 'stub: a "b"'

    assert httpx.post(f"{base_url}/graphql", json={"message": "flat"}).status_code == 400
