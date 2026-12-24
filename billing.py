"""Billing: Paystack subscriptions with three plans (Free, Creator, Business).

Creator is NGN 3,000 a month and Business is NGN 10,000 a month. The two
monthly plan codes come from PAYSTACK_PLAN_CREATOR and PAYSTACK_PLAN_BUSINESS
(or the owner Settings page). The old single-plan NGN/USD flow is kept for
backward compatibility.

All paid checks happen on the server. When no Paystack secret key is present,
`test_mode()` is True and the UI offers a "Simulate payment" button instead of
a real checkout.
"""
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone

import httpx

import db
import plans

PAYSTACK_API = "https://api.paystack.co"
# Legacy fallback prices. The three plans live in plans.py (Creator 3,000 NGN,
# Business 10,000 NGN). PRICE_NGN / PRICE_USD still override the legacy path.
DEFAULT_PRICES = {"NGN": plans.PLANS["creator"]["price_ngn"], "USD": 5}
PLAN_DAYS = 30


# ------------------------------------------------------------ configuration

def price(currency: str) -> float:
    currency = currency.upper()
    key = "price_ngn" if currency == "NGN" else "price_usd"
    default = DEFAULT_PRICES.get(currency, DEFAULT_PRICES["USD"])
    raw = db.get_secret(key)
    try:
        return float(raw) if raw else float(default)
    except ValueError:
        return float(default)


def prices() -> dict:
    return {"NGN": price("NGN"), "USD": price("USD")}


def plan_price(plan_slug: str, currency: str = "NGN") -> float:
    """Price for one of the three plans, in NGN (or legacy USD)."""
    currency = currency.upper()
    if plan_slug in plans.PLANS and currency == "NGN":
        return float(plans.PLANS[plan_slug]["price_ngn"])
    return price(currency)


def plan_code(plan_slug: str) -> str:
    """Recurring Paystack plan code for Creator or Business (empty when unset)."""
    if plan_slug in plans.PAID_PLANS:
        return db.get_secret("paystack_plan_" + plan_slug)
    return ""


def paystack_secret() -> str:
    return db.get_secret("paystack_secret_key")


def test_mode() -> bool:
    return not paystack_secret()


def dev_mode() -> bool:
    """Local development switch. POSTPILOT_DEV_MODE=1 allows simulated payments."""
    return (os.environ.get("POSTPILOT_DEV_MODE") or "").strip().lower() in ("1", "true", "yes", "on")


def simulate_enabled() -> bool:
    return test_mode() and dev_mode()


# ------------------------------------------------------------ provider seam

class BillingProvider:
    """A payment provider. Add PaddleProvider later without touching routes."""
    name = "base"
    label = "Base"
    currencies: list[str] = []

    def is_configured(self) -> bool:
        return False

    def create_checkout(self, user: dict, currency: str, base_url: str, plan_slug: str = "creator") -> dict:
        raise NotImplementedError

    def verify(self, reference: str) -> dict | None:
        raise NotImplementedError


class PaystackProvider(BillingProvider):
    name = "paystack"
    label = "Paystack"
    currencies = ["NGN", "USD"]

    def is_configured(self) -> bool:
        return bool(paystack_secret())

    def create_checkout(self, user: dict, currency: str, base_url: str, plan_slug: str = "creator") -> dict:
        currency = currency.upper()
        if currency not in self.currencies:
            raise ValueError("Paystack supports NGN and USD only.")
        secret = paystack_secret()
        slug = (plan_slug or "creator").strip().lower()
        if slug not in plans.PAID_PLANS:
            raise ValueError("Choose the Creator or Business plan.")
        name = plans.PLANS[slug]["name"]
        if currency == "NGN":
            amount = int(round(plans.PLANS[slug]["price_ngn"] * 100))
            code = plan_code(slug)
            if not code:
                env_name = "PAYSTACK_PLAN_" + slug.upper()
                raise RuntimeError(
                    f"The {name} plan code is not set yet. Add {env_name} on the server "
                    "(Paystack Dashboard > Subscriptions > Plans)."
                )
            mode = "plan"
            plan_c = code
        else:
            # Legacy USD path: single plan code and price.
            amount = int(round(price(currency) * 100))
            plan_c = db.get_secret("paystack_plan_usd")
            mode = "legacy"
            slug = "business"  # legacy paid accounts keep broad access
            name = "PostPilot"
        payload = {
            "email": user["email"],
            "amount": amount,
            "currency": currency,
            "callback_url": base_url.rstrip("/") + "/app?billing=callback",
            "metadata": {
                "user_id": user["id"],
                "currency": currency,
                "plan_tier": slug,
                "billing_mode": mode,
                "product": f"PostPilot {name} monthly",
            },
        }
        if plan_c:
            payload["plan"] = plan_c
        r = httpx.post(
            PAYSTACK_API + "/transaction/initialize",
            headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json"},
            json=payload,
            timeout=20,
        )
        data = r.json() if r.content else {}
        if r.status_code >= 300 or not data.get("status"):
            raise RuntimeError(data.get("message") or f"Paystack error ({r.status_code})")
        return {
            "authorization_url": data["data"]["authorization_url"],
            "reference": data["data"]["reference"],
            "currency": currency,
            "amount": amount / 100,
            "plan": slug,
            "plan_code": plan_c or None,
        }

    def verify(self, reference: str) -> dict | None:
        secret = paystack_secret()
        r = httpx.get(
            PAYSTACK_API + f"/transaction/verify/{reference}",
            headers={"Authorization": f"Bearer {secret}"},
            timeout=20,
        )
        data = r.json() if r.content else {}
        if r.status_code >= 300 or not data.get("status"):
            return None
        d = data.get("data") or {}
        if d.get("status") != "success":
            return None
        plan_obj = d.get("plan")
        plan_c = ""
        if isinstance(plan_obj, dict):
            plan_c = plan_obj.get("plan_code") or ""
        elif isinstance(plan_obj, str):
            plan_c = plan_obj
        return {
            "reference": d.get("reference") or reference,
            "amount": (d.get("amount") or 0) / 100,
            "currency": (d.get("currency") or "NGN").upper(),
            "email": (d.get("customer") or {}).get("email"),
            "metadata": d.get("metadata") or {},
            "plan_code": plan_c,
        }


class PaddleProvider(BillingProvider):
    """Placeholder for GBP/EUR buyers. Set paddle_api_key and paddle_webhook_secret
    to enable; checkout and webhook routes already dispatch by provider name."""
    name = "paddle"
    label = "Paddle (GBP/EUR) - coming soon"
    currencies = ["GBP", "EUR"]

    def is_configured(self) -> bool:
        return bool(db.get_secret("paddle_api_key"))

    def create_checkout(self, user: dict, currency: str, base_url: str, plan_slug: str = "creator") -> dict:
        raise RuntimeError("Paddle is not enabled yet. Add your Paddle price IDs and API key in Settings.")


PROVIDERS: dict[str, BillingProvider] = {
    "paystack": PaystackProvider(),
    "paddle": PaddleProvider(),
}


def public_config() -> dict:
    subs = []
    for slug, p in PROVIDERS.items():
        subs.append({
            "slug": slug,
            "label": p.label,
            "currencies": p.currencies,
            "configured": p.is_configured(),
        })
    return {
        "provider": "paystack",
        "test_mode": test_mode(),
        "simulate": simulate_enabled(),
        "prices": prices(),
        "plans": plans.public_plans(),
        "plan_codes": {slug: bool(plan_code(slug)) for slug in plans.PAID_PLANS},
        "providers": subs,
    }


# ------------------------------------------------------------ activation

def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def activate(conn, user_id: int, provider: str, reference: str | None, currency: str,
             amount: float | None, days: int = PLAN_DAYS, raw: str | None = None,
             plan_tier: str = "business") -> dict | None:
    """Mark a user's subscription active for `days`, extending any existing time."""
    user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        return None
    tier = (plan_tier or "").strip().lower()
    if tier not in plans.PLANS:
        tier = "business"
    now = datetime.now(timezone.utc)
    base = now
    if user["plan"] == "active":
        cur = _parse_iso(user["plan_expires_at"])
        if cur and cur > now:
            base = cur
    expires = (base + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "UPDATE users SET plan='active', plan_tier=?, plan_expires_at=?, currency=COALESCE(?, currency) WHERE id=?",
        (tier, expires, currency, user_id),
    )
    conn.execute(
        "INSERT INTO payments(user_id, provider, reference, currency, amount, status, plan, raw, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(reference) DO UPDATE SET status=excluded.status, raw=excluded.raw",
        (user_id, provider, reference or f"manual-{user_id}-{db.now_iso()}", currency, amount,
         "success", tier, raw or "", db.now_iso()),
    )
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(row)


def find_user_for_payment(conn, metadata: dict, email: str | None):
    uid = None
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            metadata = {}
    if isinstance(metadata, dict):
        uid = metadata.get("user_id")
    if uid:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row:
            return dict(row)
    if email:
        row = conn.execute("SELECT * FROM users WHERE lower(email)=lower(?)", (email.strip(),)).fetchone()
        if row:
            return dict(row)
    return None


def simulate_payment(conn, user: dict, currency: str = "NGN", plan_tier: str = "creator") -> dict:
    """Local dev only. Needs POSTPILOT_DEV_MODE=1 and no Paystack key."""
    if not simulate_enabled():
        raise RuntimeError(
            "Simulated payments are disabled. Set POSTPILOT_DEV_MODE=1 for local testing "
            "and keep Paystack keys empty."
        )
    tier = (plan_tier or "creator").strip().lower()
    if tier not in plans.PAID_PLANS:
        tier = "creator"
    cur = currency.upper() if currency.upper() in ("NGN", "USD") else "NGN"
    ref = f"TEST-{user['id']}-{tier}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    return activate(conn, user["id"], "test-mode", ref, cur, plan_price(tier, cur),
                    PLAN_DAYS, raw=json.dumps({"test_mode": True, "plan_tier": tier}), plan_tier=tier)


def _payment_tier(info: dict) -> tuple[str, bool]:
    """Work out which plan a verified payment paid for. Returns (tier, legacy)."""
    meta = info.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    if not isinstance(meta, dict):
        meta = {}
    tier = str(meta.get("plan_tier") or "").strip().lower()
    legacy = str(meta.get("billing_mode") or "").strip().lower() == "legacy"
    code = info.get("plan_code") or ""
    if code:
        if code == plan_code("creator"):
            tier, legacy = "creator", False
        elif code == plan_code("business"):
            tier, legacy = "business", False
    if tier not in plans.PLANS:
        tier, legacy = "business", True
    if legacy:
        tier = "business"
    return tier, legacy


def verify_and_activate(conn, reference: str) -> dict | None:
    """Verify a Paystack reference with the API, then activate the matching user."""
    provider: PaystackProvider = PROVIDERS["paystack"]  # type: ignore[assignment]
    if not provider.is_configured():
        return None
    info = provider.verify(reference)
    if not info:
        return None
    user = find_user_for_payment(conn, info.get("metadata") or {}, info.get("email"))
    if not user:
        return None
    expected_currency = (info.get("currency") or "NGN").upper()
    tier, legacy = _payment_tier(info)
    if expected_currency == "NGN" and not legacy:
        expected_amount = plans.PLANS[tier]["price_ngn"]
    else:
        expected_amount = price(expected_currency)
    # Guard against underpayment tampering.
    if info["amount"] + 0.5 < expected_amount * 0.95:
        return None
    existing = conn.execute("SELECT status FROM payments WHERE reference=?", (reference,)).fetchone()
    if existing and existing["status"] == "success":
        # Idempotent: do not extend twice for the same reference.
        row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        return dict(row) if row else None
    return activate(conn, user["id"], "paystack", reference, expected_currency, info["amount"],
                    PLAN_DAYS, raw=json.dumps(info), plan_tier=tier)


def handle_webhook(conn, body: bytes, signature: str | None) -> tuple[int, str]:
    secret = paystack_secret()
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha512).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        return 401, "bad signature"
    try:
        event = json.loads(body.decode("utf-8"))
    except Exception:
        return 400, "bad json"
    kind = event.get("event")
    data = event.get("data") or {}
    if kind == "charge.success":
        reference = data.get("reference") or ""
        customer = (data.get("customer") or {}).get("email")
        user = find_user_for_payment(conn, data.get("metadata") or {}, customer)
        if not user:
            return 200, "no matching user"
        verified = verify_and_activate(conn, reference) if reference else None
        if verified:
            return 200, "activated"
        # Verification did not pass: record without activating.
        conn.execute(
            "INSERT INTO payments(user_id, provider, reference, currency, amount, status, plan, raw, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (user["id"], "paystack", reference, data.get("currency"), (data.get("amount") or 0) / 100,
             "unverified", "monthly", body.decode("utf-8", "ignore"), db.now_iso()),
        )
        return 200, "recorded, not activated"
    if kind in ("subscription.disable", "subscription.notcreate"):
        email = (data.get("customer") or {}).get("email")
        row = conn.execute(
            "SELECT * FROM users WHERE lower(email)=lower(?)", (email or "",)
        ).fetchone()
        if row and not (row["is_owner"] or row["unlimited"]):
            # Cancelled subscriptions keep access until the paid period ends.
            exp = row["plan_expires_at"]
            if exp and exp > db.now_iso():
                return 200, "subscription cancelled, access kept until period end"
            # Plan drops to Free limits. No data is deleted.
            conn.execute("UPDATE users SET plan='locked', plan_tier='free' WHERE id=?", (row["id"],))
        return 200, "subscription closed"
    return 200, "ignored"
