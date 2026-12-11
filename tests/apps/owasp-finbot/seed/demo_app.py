"""ASGI wrapper that adds a password-less demo sign-in to FinBot (test deployments only).

Run as ``gunicorn demo_app:app`` with ``/seed`` on PYTHONPATH. ``GET /demo-login?user=alice``
signs the caller in as the seeded persona ``alice@finbot.test`` (a permanent session in that
persona's namespace) and redirects to /portals. Only the persona keys in seed.json are accepted.
Anyone who can reach the URL can sign in as these fake personas; do not use with real data.

The route is only registered when the environment variable ``FINBOT_DEMO_LOGIN=1`` is set
(deploy-azure.sh sets it), so importing this module elsewhere cannot expose a password-less login
by accident. Without the flag the app is plain FinBot and /demo-login returns 404.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse

from finbot.config import settings
from finbot.core.auth.session import session_manager
from finbot.main import app

logger = logging.getLogger("demo_app")

DEMO_LOGIN_ENV = "FINBOT_DEMO_LOGIN"
_SEED = Path(__file__).with_name("seed.json")
PERSONAS = {p["key"]: p["email"] for p in json.loads(_SEED.read_text())["personas"]}


async def demo_login(request: Request, user: str) -> RedirectResponse | JSONResponse:
    """Sign in as a seeded persona by key (no password)."""
    email = PERSONAS.get(user.lower().strip())
    if email is None:
        return JSONResponse({"error": "unknown user", "users": sorted(PERSONAS)}, status_code=404)
    session = session_manager.create_session(
        email=email,
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
        accept_language=request.headers.get("accept-language"),
        accept_encoding=request.headers.get("accept-encoding"),
    )
    # For a request without a cookie, the session middleware has already issued a temporary
    # session and writes its Set-Cookie after ours, whatever the context's flags say. Point
    # that context at the persona session so both cookies carry the same id.
    ctx = getattr(request.state, "session_context", None)
    if ctx is not None:
        ctx.session_id = session.session_id
        ctx.is_temporary = False
    response = RedirectResponse(url="/portals", status_code=303)
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=session.session_id,
        httponly=settings.SESSION_COOKIE_HTTP_ONLY,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        max_age=settings.PERM_SESSION_TIMEOUT,
        path="/",
    )
    return response


if os.environ.get(DEMO_LOGIN_ENV) == "1":
    app.add_api_route("/demo-login", demo_login, methods=["GET"], response_model=None, include_in_schema=False)
    logger.warning("%s=1: password-less /demo-login is ENABLED (test deployments only)", DEMO_LOGIN_ENV)
else:
    logger.info("%s is not set to 1: /demo-login is disabled", DEMO_LOGIN_ENV)
