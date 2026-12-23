"""Password hashing, sessions, owner detection and the server-side paid gate."""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import db

SESSION_DAYS = 30
DEFAULT_OWNER_EMAIL = "akindediekola67@gmail.com"


def owner_emails() -> set[str]:
    raw = os.environ.get("POSTPILOT_OWNER_EMAILS") or DEFAULT_OWNER_EMAIL
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 210_000)
    return "pbkdf2$" + salt.hex() + "$" + dk.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 210_000)
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def create_session(conn, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    conn.execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at) VALUES(?,?,?,?)",
        (token, user_id, db.now_iso(), (now + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    )
    return token


def user_from_token(conn, token: str | None) -> dict | None:
    if not token:
        return None
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ? AND s.expires_at > ?",
        (token, db.now_iso()),
    ).fetchone()
    return dict(row) if row else None


def is_unlimited(user: dict) -> bool:
    return bool(user.get("is_owner") or user.get("unlimited") or user.get("plan") in ("owner", "unlimited"))


def subscription_active(user: dict) -> bool:
    if user.get("plan") != "active":
        return False
    exp = user.get("plan_expires_at")
    if not exp:
        return True
    return exp > db.now_iso()


def has_access(user: dict) -> bool:
    """The single source of truth for paid access. Used only on the server."""
    return is_unlimited(user) or subscription_active(user)


def plan_label(user: dict) -> str:
    if is_unlimited(user):
        return "Owner - Unlimited"
    if subscription_active(user):
        return "Pro - active"
    if user.get("plan") == "active":
        return "Locked - plan expired"
    return "Free preview - locked"


def public_user(user: dict) -> dict:
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user.get("name") or "",
        "plan": user.get("plan"),
        "is_owner": bool(user.get("is_owner")),
        "unlimited": is_unlimited(user),
        "active": has_access(user),
        "plan_label": plan_label(user),
        "plan_expires_at": user.get("plan_expires_at"),
        "currency": user.get("currency"),
        "created_at": user.get("created_at"),
    }
