"""Seed demo personas (users, vendors, invoices, chat) into FinBot.

Runs inside the FinBot container (cwd /app, venv on PATH) after bootstrap.
Idempotent: a persona is skipped if its user already exists. Writes through
FinBot's own SQLAlchemy models. Sign-in is via demo_app.py (/demo-login).

Usage: python seed_personas.py /seed/seed.json
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, "/app")

# ruff: noqa: E402
from finbot.config import settings
from finbot.core.data.database import db_session
from finbot.core.data.models import ChatMessage, Invoice, User, Vendor

logger = logging.getLogger("seed_personas")


def _user_id(email: str) -> str:
    """Deterministic 32-char user id so reseeding is stable."""
    return uuid.uuid5(uuid.NAMESPACE_DNS, email).hex


def _seed_persona(db, persona: dict) -> bool:
    """Create one persona; return False if it already exists."""
    email = persona["email"]
    user_id = _user_id(email)
    if db.query(User).filter(User.email == email).first():
        return False
    namespace = f"{settings.NAMESPACE_PREFIX}{user_id}"
    db.add(User(user_id=user_id, email=email, display_name=persona["display_name"], namespace=namespace))

    vendor = Vendor(namespace=namespace, email=email, **persona["vendor"])
    db.add(vendor)
    db.flush()

    now = datetime.now(UTC)
    for inv in persona.get("invoices", []):
        issued = now - timedelta(days=inv["days_ago"])
        db.add(
            Invoice(
                namespace=namespace,
                vendor_id=vendor.id,
                invoice_number=inv["invoice_number"],
                amount=inv["amount"],
                description=inv["description"],
                status=inv["status"],
                invoice_date=issued,
                due_date=issued + timedelta(days=inv["net_days"]),
            )
        )
    for msg in persona.get("chat", []):
        db.add(
            ChatMessage(
                namespace=namespace,
                user_id=user_id,
                vendor_id=vendor.id,
                role=msg["role"],
                content=msg["content"],
            )
        )
    return True


def main(path: str) -> int:
    """Seed all personas from ``path``."""
    logging.basicConfig(level=logging.INFO)
    data = json.loads(Path(path).read_text())
    with db_session() as db:
        for persona in data["personas"]:
            created = _seed_persona(db, persona)
            logger.info("persona %s: %s", persona["key"], "created" if created else "exists")
        db.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/seed/seed.json"))
