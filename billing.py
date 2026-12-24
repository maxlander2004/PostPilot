"""Billing: Paystack subscriptions (NGN + USD) with a clear test mode, and a
provider seam so Paddle (GBP/EUR) can be added later.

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

PAYSTACK_API = "https://api.paystack.co"
# The single source of truth for the monthly price. Change these to update the app,
# the landing page and the pricing page. PRICE_NGN / PRICE_USD can override them.
DEFAULT_PRICES = {"NGN": 5000, "USD": 5}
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

    def create_checkout(self, user: dict, currency: str, base_url: str) -> dict:
        raise NotImplementedError

    def verify(self, reference: str) -> dict | None:
        raise NotImplementedError


class PaystackProvider(BillingProvider):
    name = "paystack"
    label = "Paystack"
    currencies = ["NGN", "USD"]

    def is_configured(self) -> bool:
        return bool(paystack_secret())

    def create_checkout(self, user: dict, currency: str, base_url: str) -> dict:
        currency = currency.upper()
        if currency not in self.currencies:
            raise ValueError("Paystack supports NGN and USD only.")
        secret = paystack_secret()
        plan_code = db.get_secret("paystack_plan_ngn" if currency == "NGN" else "paystack_plan_usd")
        payload = {
            "email": user["email"],
            "amount": int(round(price(currency) * 100)),
            "currency": currency,
            "callback_url": base_url.rstrip("/") + "/app?billing=callback",
            "metadata": {
                "user_id": user["id"],
                "currency": currency,
                "product": "PostPilot monthly",
            },
        }
        if plan_code:
            payload["plan"] = plan_code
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
            "amount": payload["amount"] / 100,
            "plan_code": plan_code or None,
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
        return {
            "reference": d.get("reference") or reference,
            "amount": (d.get("amount") or 0) / 100,
            "currency": (d.get("currency") or "NGN").upper(),
            "email": (d.get("customer") or {}).get("email"),
            "metadata": d.get("metadata") or {},
        }


class PaddleProvider(BillingProvider):
    """Placeholder for GBP/EUR buyers. Set paddle_api_key and paddle_webhook_secret
    to enable; checkout and webhook routes already dispatch by provider name."""
    name = "paddle"
    label = "Paddle (GBP/EUR) - coming soon"
    currencies = ["GBP", "EUR"]

    def is_configured(self) -> bool:
        return bool(db.get_secret("paddle_api_key"))

    def create_checkout(self, user: dict, currency: str, base_url: str) -> dict:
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
             amount: float | None, days: int = PLAN_DAYS, raw: str | None = None) -> dict | None:
    """Mark a user's subscription active for `days`, extending any existing time."""
    user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        return None
    now = datetime.now(timezone.utc)
    base = now
    if user["plan"] == "active":
        cur = _parse_iso(user["plan_expires_at"])
        if cur and cur > now:
            base = cur
    expires = (base + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "UPDATE users SET plan='active', plan_expires_at=?, currency=COALESCE(?, currency) WHERE id=?",
        (expires, currency, user_id),
    )
    conn.execute(
        "INSERT INTO payments(user_id, provider, reference, currency, amount, status, plan, raw, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(reference) DO UPDATE SET status=excluded.status, raw=excluded.raw",
        (user_id, provider, reference or f"manual-{user_id}-{db.now_iso()}", currency, amount,
         "success", "monthly", raw or "", db.now_iso()),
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


def simulate_payment(conn, user: dict, currency: str = "NGN") -> dict:
    """Local dev only. Needs POSTPILOT_DEV_MODE=1 and no Paystack key."""
    if not simulate_enabled():
        raise RuntimeError(
            "Simulated payments are disabled. Set POSTPILOT_DEV_MODE=1 for local testing "
            "and keep Paystack keys empty."
        )
    cur = currency.upper() if currency.upper() in ("NGN", "USD") else "NGN"
    ref = f"TEST-{user['id']}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    updated = activate(conn, user["id"], "test-mode", ref, cur, price(cur), PLAN_DAYS, raw='{"test_mode": true}')
    return updated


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
                    PLAN_DAYS, raw=json.dumps(info))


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
        sub_code = data.get("subscription_code")
        row = conn.execute(
            "SELECT * FROM users WHERE lower(email)=lower(?)", (email or "",)
        ).fetchone()
        if row and not (row["is_owner"] or row["unlimited"]):
            # Cancelled subscriptions keep access until the paid period ends.
            exp = row["plan_expires_at"]
            if exp and exp > db.now_iso():
                return 200, "subscription cancelled, access kept until period end"
            conn.execute("UPDATE users SET plan='locked' WHERE id=?", (row["id"],))
        return 200, "subscription closed"
    return 200, "ignored"
