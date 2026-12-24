"""Plan definitions and effective plan resolution.

Free, Creator and Business plans with server-side limits. The owner (master
code) is always unlimited. A plan that expires or is cancelled drops the
account to Free limits; no data is deleted.
"""
from __future__ import annotations

import db

PLANS = {
    "free": {
        "slug": "free", "name": "Free", "price_ngn": 0,
        "clients": 1, "videos": 3, "ai": 10,
    },
    "creator": {
        "slug": "creator", "name": "Creator", "price_ngn": 3000,
        "clients": 5, "videos": 30, "ai": 100,
    },
    "business": {
        "slug": "business", "name": "Business", "price_ngn": 10000,
        "clients": 25, "videos": 150, "ai": 500,
    },
}
ORDER = ("free", "creator", "business")
PAID_PLANS = ("creator", "business")


def is_owner_like(user: dict | None) -> bool:
    if not user:
        return False
    return bool(
        user.get("is_owner") or user.get("unlimited")
        or user.get("plan") in ("owner", "unlimited")
    )


def subscription_active(user: dict | None) -> bool:
    if not user or user.get("plan") != "active":
        return False
    exp = user.get("plan_expires_at")
    if not exp:
        return True
    return exp > db.now_iso()


def effective_plan(user: dict | None) -> str:
    """Return free, creator, business or owner for this user row."""
    if not user:
        return "free"
    if is_owner_like(user):
        return "owner"
    if subscription_active(user):
        tier = str(user.get("plan_tier") or "").strip().lower()
        if tier in PAID_PLANS:
            return tier
        # Paid accounts from before the three plans keep broad access.
        return "business"
    return "free"


def plan_limits(user: dict | None) -> dict | None:
    """Return {"clients": n, "videos": n, "ai": n}, or None for unlimited."""
    slug = effective_plan(user)
    if slug == "owner":
        return None
    p = PLANS[slug]
    return {"clients": p["clients"], "videos": p["videos"], "ai": p["ai"]}


def plan_name(user: dict | None) -> str:
    slug = effective_plan(user)
    if slug == "owner":
        return "Owner"
    return PLANS[slug]["name"]


def plan_label(user: dict | None) -> str:
    slug = effective_plan(user)
    if slug == "owner":
        return "Owner - Unlimited"
    if slug == "free":
        if user and user.get("plan") == "active":
            return "Free - plan expired"
        return "Free"
    return PLANS[slug]["name"] + " - active"


def public_plans() -> list[dict]:
    """Plan cards for the landing and pricing pages. No secrets."""
    return [
        {
            "slug": PLANS[k]["slug"],
            "name": PLANS[k]["name"],
            "price_ngn": PLANS[k]["price_ngn"],
            "clients": PLANS[k]["clients"],
            "videos": PLANS[k]["videos"],
            "ai": PLANS[k]["ai"],
        }
        for k in ORDER
    ]
