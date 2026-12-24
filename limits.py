"""Server-side plan limits: clients, videos per month and AI scripts per month.

Every check runs on the server. A blocked request gets a plain message that
names the limit and the plan to upgrade to. Existing data is never deleted
when a plan drops; only new work over the limit is blocked.
"""
from __future__ import annotations

from datetime import datetime, timezone

import db
import plans


def month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _month_start() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-01T00:00:00Z")


def _plan_slug(user: dict | None) -> str:
    return plans.effective_plan(user)


def _plan_word(user: dict | None) -> str:
    slug = _plan_slug(user)
    if slug == "owner":
        return "Owner"
    return plans.PLANS[slug]["name"]


def _upgrade_hint(user: dict | None, field: str, unit: str) -> str:
    slug = _plan_slug(user)
    if slug in ("free", "creator"):
        nxt_key = "creator" if slug == "free" else "business"
        nxt = plans.PLANS[nxt_key]
        suffix = " a month" if field in ("videos", "ai") else ""
        word = unit
        if field == "clients":
            word = "client" if nxt[field] == 1 else "clients"
        return f"Upgrade to {nxt['name']} for {nxt[field]} {word}{suffix}."
    return "This is the top plan. Contact support if you need a higher limit."


def _blocked(user: dict | None, field: str, limit: int, used: int, unit: str) -> str:
    word = _plan_word(user)
    period = " a month" if field in ("videos", "ai") else ""
    have = f" You have {used}." if used != limit else ""
    return (
        f"{word} plan allows {limit} {unit}{period}.{have} "
        + _upgrade_hint(user, field, unit)
    )


def _video_used(conn, user_id: int) -> int:
    month = month_key()
    row = conn.execute(
        "SELECT count FROM video_usage WHERE user_id=? AND month=?", (user_id, month)
    ).fetchone()
    if row:
        return int(row["count"] or 0)
    # First read this month: start from the posts already made this month.
    base_row = conn.execute(
        "SELECT COUNT(*) AS c FROM posts WHERE user_id=? AND created_at >= ?",
        (user_id, _month_start()),
    ).fetchone()
    base = int(base_row["c"] or 0) if base_row else 0
    conn.execute(
        "INSERT INTO video_usage(user_id, month, count) VALUES(?,?,?) "
        "ON CONFLICT(user_id, month) DO NOTHING",
        (user_id, month, base),
    )
    return base


def video_used(conn, user_id: int) -> int:
    return _video_used(conn, user_id)


def ai_used(conn, user_id: int) -> int:
    row = conn.execute(
        "SELECT count FROM ai_usage WHERE user_id=? AND month=?", (user_id, month_key())
    ).fetchone()
    return int(row["count"] or 0) if row else 0


def check_client(conn, user: dict) -> str | None:
    """Return a plain limit message, or None when a new client is allowed."""
    limits = plans.plan_limits(user)
    if limits is None:
        return None
    row = conn.execute("SELECT COUNT(*) AS c FROM clients WHERE user_id=?", (user["id"],)).fetchone()
    used = int(row["c"] or 0) if row else 0
    if used >= limits["clients"]:
        return _blocked(user, "clients", limits["clients"], used, "client" if limits["clients"] == 1 else "clients")
    return None


def check_video(conn, user: dict) -> str | None:
    limits = plans.plan_limits(user)
    if limits is None:
        return None
    used = _video_used(conn, user["id"])
    if used >= limits["videos"]:
        return _blocked(user, "videos", limits["videos"], used, "videos")
    return None


def check_ai(conn, user: dict) -> str | None:
    limits = plans.plan_limits(user)
    if limits is None:
        return None
    used = ai_used(conn, user["id"])
    if used >= limits["ai"]:
        return _blocked(user, "ai", limits["ai"], used, "AI scripts")
    return None


def record_video(user_id: int) -> int:
    """Count one finished video for this month. Returns the new count."""
    month = month_key()
    with db.dbc() as conn:
        _video_used(conn, user_id)
        conn.execute(
            "UPDATE video_usage SET count=count+1 WHERE user_id=? AND month=?", (user_id, month)
        )
        row = conn.execute(
            "SELECT count FROM video_usage WHERE user_id=? AND month=?", (user_id, month)
        ).fetchone()
    return int(row["count"] or 0) if row else 0


def ai_limit(user: dict | None) -> int | None:
    limits = plans.plan_limits(user)
    return None if limits is None else limits["ai"]


def public_plan(conn, user: dict) -> dict:
    """Plan state and usage for the app UI. Contains no secrets."""
    slug = plans.effective_plan(user)
    limits = plans.plan_limits(user)
    clients_row = conn.execute("SELECT COUNT(*) AS c FROM clients WHERE user_id=?", (user["id"],)).fetchone()
    usage = {
        "clients": int(clients_row["c"] or 0) if clients_row else 0,
        "videos": _video_used(conn, user["id"]),
        "ai": ai_used(conn, user["id"]),
    }
    return {
        "slug": slug,
        "name": plans.plan_name(user),
        "label": plans.plan_label(user),
        "limits": limits,
        "usage": usage,
        "unlimited": limits is None,
        "active": plans.subscription_active(user) or plans.is_owner_like(user),
    }
