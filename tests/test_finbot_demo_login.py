"""The FinBot demo login must survive FinBot's own session middleware.

``tests/apps/owasp-finbot/seed/demo_app.py`` runs inside the FinBot container, so FinBot
and FastAPI are stubbed here. FinBot's ``SessionMiddleware`` writes a session cookie after
the route for every request that arrived without one, using the context it put on
``request.state``. That context must therefore carry the persona session.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

_DEMO_APP = Path(__file__).parent / "apps" / "owasp-finbot" / "seed" / "demo_app.py"


def _stub(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: object) -> None:
    module = ModuleType(name)
    module.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, module)


@pytest.fixture
def demo_app(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    settings = SimpleNamespace(
        SESSION_COOKIE_NAME="finbot_session",
        SESSION_COOKIE_HTTP_ONLY=True,
        SESSION_COOKIE_SECURE=False,
        SESSION_COOKIE_SAMESITE="lax",
        PERM_SESSION_TIMEOUT=60,
    )
    manager = SimpleNamespace(
        create_session=lambda **_: SimpleNamespace(session_id="persona-session")
    )
    _stub(monkeypatch, "fastapi", Request=Request)
    _stub(monkeypatch, "fastapi.responses", JSONResponse=JSONResponse, RedirectResponse=RedirectResponse)
    for package in ("finbot", "finbot.core", "finbot.core.auth"):
        _stub(monkeypatch, package)
    _stub(monkeypatch, "finbot.config", settings=settings)
    _stub(monkeypatch, "finbot.core.auth.session", session_manager=manager)
    _stub(monkeypatch, "finbot.main", app=SimpleNamespace())
    monkeypatch.delenv("FINBOT_DEMO_LOGIN", raising=False)

    spec = importlib.util.spec_from_file_location("finbot_demo_app", _DEMO_APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_middleware_context_carries_the_persona_session(demo_app: ModuleType) -> None:
    request = Request(
        {"type": "http", "method": "GET", "path": "/demo-login", "headers": [], "client": None}
    )
    context = SimpleNamespace(session_id="temporary-session", is_temporary=True)
    request.state.session_context = context

    response = await demo_app.demo_login(request, "alice")

    assert "finbot_session=persona-session" in response.headers["set-cookie"]
    assert context.session_id == "persona-session"
    assert context.is_temporary is False
