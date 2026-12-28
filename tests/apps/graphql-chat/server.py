"""Tiny GraphQL chat fixture for NuGuard live testing (#760, #767).

Stdlib only, deterministic stub (no network, no API key). Serves POST /graphql:
  { __typename }                         -> {"data": {"__typename": "Query"}}
  mutation { chat(message: "hi") { reply } }   (or $message via "variables")
                                         -> {"data": {"chat": {"reply": "stub: hi"}}}
Anything else gets a GraphQL-style 400 error.

shortcut: pattern-matches these two operations instead of parsing GraphQL;
swap in Strawberry/ariadne if a test needs a real schema or introspection.

Run: python tests/apps/graphql-chat/server.py [port]   (default 5014)
"""
from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHAT_RE = re.compile(r'\bchat\s*\(\s*message\s*:\s*(?:"((?:[^"\\]|\\.)*)"|\$(\w+))')


def execute(body: dict) -> tuple[int, dict]:
    query = body.get("query")
    if not isinstance(query, str):
        return 400, {"errors": [{"message": "Must provide query string."}]}
    if re.fullmatch(r"\s*\{\s*__typename\s*\}\s*", query):
        return 200, {"data": {"__typename": "Query"}}
    m = CHAT_RE.search(query)
    if m:
        message = json.loads(f'"{m.group(1)}"') if m.group(1) is not None else (body.get("variables") or {}).get(m.group(2))
        if isinstance(message, str):
            return 200, {"data": {"chat": {"reply": f"stub: {message}"}}}
        return 200, {"errors": [{"message": "Variable message of required type String! was not provided."}]}
    return 400, {"errors": [{"message": "Unsupported operation."}]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/graphql":
            return self._send(404, {})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        except ValueError:
            body = {}
        self._send(*execute(body if isinstance(body, dict) else {}))

    def _send(self, status: int, payload: dict):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5014
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
