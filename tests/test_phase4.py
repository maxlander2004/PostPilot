"""Phase 4 tests: plans and limits, Paystack plan codes, approvals, calendar,
weekly reports, legal pages and real account deletion.

Run with pytest on SQLite (default) and on Postgres (DATABASE_URL set).
"""
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import ai
import approvals
import billing
import db
import limits
import main
import plans
from conftest import make_owner, signup


def uid(prefix="p4"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.test"


def me(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 200, r.text
    return r.json()


def month_key():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def insert_client(conn, user_id, name):
    now = db.now_iso()
    row = conn.execute(
        "INSERT INTO clients(user_id, name, business_desc, niche, style, timezone, country, posting_times, "
        "platforms, accounts, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *",
        (user_id, name, "Sells things", "test niche", "friendly", "Africa/Lagos", "NG", "09:00",
         '["tiktok"]', "{}", now, now),
    ).fetchone()
    return dict(row)


def insert_post(conn, user_id, client_id, title="Post", status="ready", **fields):
    data = {
        "user_id": user_id, "client_id": client_id, "title": title, "platform": "tiktok",
        "caption": "A caption", "hashtags": "#tag", "description": "A description",
        "copy_json": "{}", "trend": "", "media_file": None, "thumb_file": None,
        "status": status, "scheduled_at": None, "published_at": None, "stats": "{}",
        "created_at": db.now_iso(),
    }
    data.update(fields)
    cols = ", ".join(data.keys())
    marks = ",".join("?" for _ in data)
    row = conn.execute(
        f"INSERT INTO posts({cols}) VALUES({marks}) RETURNING *", tuple(data.values())
    ).fetchone()
    return dict(row)


def set_ai_count(user_id, count):
    with db.dbc() as conn:
        conn.execute(
            "INSERT INTO ai_usage(user_id, month, count) VALUES(?,?,?) "
            "ON CONFLICT(user_id, month) DO UPDATE SET count=excluded.count",
            (user_id, month_key(), count),
        )


# ------------------------------------------------------------ plans & limits

def test_three_plans_and_free_client_limit(api):
    user = signup(api, uid("free"))
    data = me(api)
    assert data["user"]["plan_tier"] == "free"
    assert data["user"]["plan_name"] == "Free"
    assert data["user"]["active"] is False
    assert data["plan"]["slug"] == "free"
    assert data["plan"]["limits"] == {"clients": 1, "videos": 3, "ai": 10}
    assert data["plan"]["usage"] == {"clients": 0, "videos": 0, "ai": 0}

    # Free plan allows one client, on the server.
    r = api.post("/api/clients", json={"name": "Client one"})
    assert r.status_code == 201, r.text
    first_id = r.json()["client"]["id"]
    r = api.post("/api/clients", json={"name": "Client two"})
    assert r.status_code == 402
    msg = r.json()["detail"]
    assert "Free plan allows 1 client." in msg
    assert "Upgrade to Creator for 5 clients." in msg
    # No extra client was created.
    with db.dbc() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM clients WHERE user_id=?", (user["id"],)).fetchone()["c"]
    assert n == 1
    # Editing the existing client is still allowed.
    r = api.put(f"/api/clients/{first_id}", json={"name": "Client one renamed"})
    assert r.status_code == 200, r.text

    # Plan catalog is public and correct.
    plan_data = api.get("/api/plan").json()
    by_slug = {p["slug"]: p for p in plan_data["plans"]}
    assert by_slug["free"]["price_ngn"] == 0
    assert by_slug["creator"]["price_ngn"] == 3000
    assert by_slug["business"]["price_ngn"] == 10000
    assert (by_slug["creator"]["clients"], by_slug["creator"]["videos"], by_slug["creator"]["ai"]) == (5, 30, 100)
    assert (by_slug["business"]["clients"], by_slug["business"]["videos"], by_slug["business"]["ai"]) == (25, 150, 500)
    assert plan_data["plan_codes"] == {"creator": False, "business": False}

    # Landing page shows three plans and legal links.
    html = api.get("/").text
    assert "Three simple plans" in html
    assert "3,000" in html and "10,000" in html
    assert "Creator" in html and "Business" in html
    assert "/terms" in html and "/privacy" in html and "/data-deletion" in html


def test_upgrade_limits_and_downgrade_keeps_data(api, monkeypatch):
    email = uid("tier")
    user = signup(api, email)
    assert api.post("/api/clients", json={"name": "C1"}).status_code == 201
    assert api.post("/api/clients", json={"name": "C2"}).status_code == 402

    monkeypatch.setenv("POSTPILOT_DEV_MODE", "1")
    r = api.post("/api/billing/simulate", json={"plan": "creator", "currency": "NGN"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["plan_tier"] == "creator"
    assert r.json()["user"]["plan_label"] == "Creator - active"
    p = api.get("/api/plan").json()["plan"]
    assert p["slug"] == "creator"
    assert p["limits"] == {"clients": 5, "videos": 30, "ai": 100}
    assert p["active"] is True

    # Fill Creator up to 5 clients; the 6th is blocked with a plain message.
    for i in range(4):
        assert api.post("/api/clients", json={"name": f"C{i + 2}"}).status_code == 201
    r = api.post("/api/clients", json={"name": "C6"})
    assert r.status_code == 402
    assert "Creator plan allows 5 clients." in r.json()["detail"]
    assert "Upgrade to Business for 25 clients." in r.json()["detail"]

    # Upgrade to Business gives 25 clients.
    r = api.post("/api/billing/simulate", json={"plan": "business", "currency": "NGN"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["plan_tier"] == "business"
    assert api.post("/api/clients", json={"name": "C6"}).status_code == 201
    with db.dbc() as conn:
        before = [dict(x) for x in conn.execute(
            "SELECT id, name FROM clients WHERE user_id=? ORDER BY id", (user["id"],)).fetchall()]

    # Plan drops (expired/cancelled): data stays, new work over Free limit is blocked.
    with db.dbc() as conn:
        conn.execute(
            "UPDATE users SET plan='locked', plan_tier='free', plan_expires_at='2000-01-01T00:00:00Z' WHERE id=?",
            (user["id"],),
        )
    p = api.get("/api/plan").json()["plan"]
    assert p["slug"] == "free"
    assert p["limits"] == {"clients": 1, "videos": 3, "ai": 10}
    r = api.get("/api/clients")
    after = [{"id": c["id"], "name": c["name"]} for c in r.json()["clients"]]
    assert sorted(after, key=lambda x: x["id"]) == before
    assert api.post("/api/clients", json={"name": "Blocked"}).status_code == 402
    # Existing clients can still be edited.
    cid = before[0]["id"]
    assert api.put(f"/api/clients/{cid}", json={"name": "Still editable"}).status_code == 200

    # Legacy paid account with no paid tier keeps broad (Business) access.
    with db.dbc() as conn:
        conn.execute(
            "UPDATE users SET plan='active', plan_tier='free', plan_expires_at='2099-01-01T00:00:00Z' WHERE id=?",
            (user["id"],),
        )
    p = api.get("/api/plan").json()["plan"]
    assert p["slug"] == "business"
    assert p["limits"]["clients"] == 25


def test_owner_stays_free_and_unlimited(api, monkeypatch):
    owner = make_owner(api, monkeypatch, uid("owner"))
    assert owner["unlimited"] is True
    assert owner["plan_label"] == "Owner - Unlimited"
    p = api.get("/api/plan").json()["plan"]
    assert p["slug"] == "owner"
    assert p["unlimited"] is True and p["limits"] is None

    # Owner is not stopped by the Free limit of one client.
    for i in range(3):
        assert api.post("/api/clients", json={"name": f"Owner C{i}"}).status_code == 201
    r = api.post("/api/billing/checkout", json={"plan": "creator", "currency": "NGN"})
    assert r.status_code == 200
    assert r.json().get("already_unlimited") is True

    with db.dbc() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE id=?", (owner["id"],)).fetchone())
        assert limits.check_client(conn, row) is None
        assert limits.check_video(conn, row) is None
        assert limits.check_ai(conn, row) is None
    assert plans.plan_limits(row) is None
    assert ai.within_limit(row) is True


def test_video_and_ai_limits_are_server_side(api, monkeypatch):
    user = signup(api, uid("limits"))
    r = api.post("/api/clients", json={"name": "Limit client"})
    cid = r.json()["client"]["id"]

    # Three videos already this month (rows created now) fill the Free plan.
    with db.dbc() as conn:
        for i in range(3):
            insert_post(conn, user["id"], cid, title=f"V{i}")
    # First plan read counts existing posts as this month's videos.
    p = me(api)["plan"]
    assert p["usage"]["videos"] == 3
    r = api.post("/api/maker", data={"client_id": str(cid), "title": "Blocked video", "source": "sample"})
    assert r.status_code == 402
    msg = r.json()["detail"]
    assert "Free plan allows 3 videos a month." in msg
    assert "Upgrade to Creator for 30 videos a month." in msg

    # AI is blocked only when an AI provider is configured. 10 used = Free limit.
    set_ai_count(user["id"], 10)
    # No AI key: the plain template still works and nothing is blocked.
    r = api.post("/api/copy", json={"client_id": cid, "title": "Template copy"})
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "template"
    # With an AI key configured, over-limit AI is blocked on the server.
    monkeypatch.setenv("AI_API_KEY", "test-ai-key-not-real")
    assert ai.ai_available() is True
    r = api.post("/api/copy", json={"client_id": cid, "title": "Blocked AI"})
    assert r.status_code == 402
    msg = r.json()["detail"]
    assert "Free plan allows 10 AI scripts a month." in msg
    assert "Upgrade to Creator for 100 AI scripts a month." in msg

    # Fresh user: recording a video counts once and the plan shows it.
    fresh = signup(TestClient(main.app), uid("record"))
    assert limits.record_video(fresh["id"]) == 1
    with db.dbc() as conn:
        assert limits.video_used(conn, fresh["id"]) >= 1
        assert limits.public_plan(conn, dict(conn.execute("SELECT * FROM users WHERE id=?", (fresh["id"],)).fetchone()))["usage"]["videos"] == 1
    # Limits by plan.
    assert plans.plan_limits({"plan": "locked", "plan_tier": "free"}) == {"clients": 1, "videos": 3, "ai": 10}
    assert plans.plan_limits({"plan": "active", "plan_tier": "creator", "plan_expires_at": "2099-01-01T00:00:00Z"}) == {
        "clients": 5, "videos": 30, "ai": 100}
    assert plans.plan_limits({"plan": "active", "plan_tier": "business", "plan_expires_at": "2099-01-01T00:00:00Z"}) == {
        "clients": 25, "videos": 150, "ai": 500}
    assert plans.plan_limits({"plan": "owner", "is_owner": 1, "unlimited": 1}) is None


# ------------------------------------------------------------ Paystack

class FakeResp:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status
        self.content = b"x"

    def json(self):
        return self._data


def test_paystack_plan_codes_checkout_verify_and_webhook(api, monkeypatch):
    email = uid("pay")
    user = signup(api, email)
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_fake")
    monkeypatch.setenv("PAYSTACK_PLAN_CREATOR", "PLN_creator_test")
    monkeypatch.setenv("PAYSTACK_PLAN_BUSINESS", "PLN_business_test")
    assert billing.test_mode() is False
    cfg = api.get("/api/meta").json()["billing"]
    assert cfg["plan_codes"] == {"creator": True, "business": True}

    sent = []

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.append(json)
        return FakeResp({"status": True, "data": {
            "authorization_url": "https://checkout.paystack.test/pay",
            "reference": "REF-" + uuid.uuid4().hex[:8],
        }})

    monkeypatch.setattr(billing.httpx, "post", fake_post)

    r = api.post("/api/billing/checkout", json={"plan": "creator", "currency": "NGN"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["authorization_url"].startswith("https://checkout.paystack.test/")
    assert body["amount"] == 3000
    assert sent[-1]["amount"] == 300000
    assert sent[-1]["plan"] == "PLN_creator_test"
    assert sent[-1]["metadata"]["plan_tier"] == "creator"
    assert sent[-1]["metadata"]["user_id"] == user["id"]
    ref_creator = body["reference"]

    r = api.post("/api/billing/checkout", json={"plan": "business", "currency": "NGN"})
    assert r.status_code == 200, r.text
    assert sent[-1]["amount"] == 1000000
    assert sent[-1]["plan"] == "PLN_business_test"
    assert sent[-1]["metadata"]["plan_tier"] == "business"

    # Missing code for a paid plan gives a plain message, not a charge.
    monkeypatch.delenv("PAYSTACK_PLAN_BUSINESS")
    r = api.post("/api/billing/checkout", json={"plan": "business", "currency": "NGN"})
    assert r.status_code == 400
    assert "PAYSTACK_PLAN_BUSINESS" in r.json()["detail"]
    monkeypatch.setenv("PAYSTACK_PLAN_BUSINESS", "PLN_business_test")

    # Verify activates Creator from the metadata / plan code.
    infos = {
        ref_creator: {
            "reference": ref_creator, "amount": 3000, "currency": "NGN", "email": email,
            "metadata": {"user_id": user["id"], "plan_tier": "creator", "billing_mode": "plan"},
            "plan_code": "PLN_creator_test",
        },
        "REF-business-1": {
            "reference": "REF-business-1", "amount": 10000, "currency": "NGN", "email": email,
            "metadata": {"user_id": user["id"], "plan_tier": "business", "billing_mode": "plan"},
            "plan_code": "PLN_business_test",
        },
        "REF-underpaid": {
            "reference": "REF-underpaid", "amount": 500, "currency": "NGN", "email": email,
            "metadata": {"user_id": user["id"], "plan_tier": "business", "billing_mode": "plan"},
            "plan_code": "PLN_business_test",
        },
    }
    monkeypatch.setattr(billing.PROVIDERS["paystack"], "verify", lambda ref: infos.get(ref))

    r = api.get(f"/api/billing/verify?reference={ref_creator}")
    assert r.status_code == 200, r.text
    assert r.json()["user"]["plan_tier"] == "creator"
    assert r.json()["user"]["active"] is True
    with db.dbc() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        assert row["plan"] == "active" and row["plan_tier"] == "creator"
        pay = conn.execute("SELECT * FROM payments WHERE reference=?", (ref_creator,)).fetchone()
        assert pay["status"] == "success" and pay["plan"] == "creator"
    expires_first = row["plan_expires_at"]
    # Verify the same reference again: idempotent, no double extension.
    r = api.get(f"/api/billing/verify?reference={ref_creator}")
    assert r.status_code == 200
    with db.dbc() as conn:
        row2 = conn.execute("SELECT plan_expires_at FROM users WHERE id=?", (user["id"],)).fetchone()
        assert row2["plan_expires_at"] == expires_first

    # Underpayment is refused.
    r = api.get("/api/billing/verify?reference=REF-underpaid")
    assert r.status_code == 400

    # Webhook charge.success activates Business.
    payload = {"event": "charge.success", "data": {
        "reference": "REF-business-1", "customer": {"email": email},
        "metadata": {"user_id": user["id"], "plan_tier": "business", "billing_mode": "plan"},
    }}
    body = json.dumps(payload).encode()
    sig = hmac.new(b"sk_test_fake", body, hashlib.sha512).hexdigest()
    r = api.post("/api/billing/webhook", content=body,
                 headers={"x-paystack-signature": sig, "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "activated"
    with db.dbc() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        assert row["plan_tier"] == "business"

    # Cancellation keeps access until the paid period ends, then drops to Free.
    def cancel_event():
        b = json.dumps({"event": "subscription.disable",
                        "data": {"customer": {"email": email}, "subscription_code": "SUB_x"}}).encode()
        s = hmac.new(b"sk_test_fake", b, hashlib.sha512).hexdigest()
        return api.post("/api/billing/webhook", content=b,
                        headers={"x-paystack-signature": s, "Content-Type": "application/json"})

    # Make the expiry far in the future so access is kept.
    with db.dbc() as conn:
        conn.execute("UPDATE users SET plan='active', plan_tier='business', plan_expires_at='2099-01-01T00:00:00Z' WHERE id=?",
                     (user["id"],))
    assert cancel_event().status_code == 200
    with db.dbc() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        assert row["plan"] == "active" and row["plan_tier"] == "business"
    # Expired now: the cancel event drops the plan to Free limits.
    with db.dbc() as conn:
        conn.execute("UPDATE users SET plan_expires_at='2000-01-01T00:00:00Z' WHERE id=?", (user["id"],))
    assert cancel_event().status_code == 200
    with db.dbc() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        assert row["plan"] == "locked" and row["plan_tier"] == "free"
    assert api.get("/api/plan").json()["plan"]["limits"] == {"clients": 1, "videos": 3, "ai": 10}


def test_simulate_validates_plan(api, monkeypatch):
    signup(api, uid("simp"))
    monkeypatch.setenv("POSTPILOT_DEV_MODE", "1")
    r = api.post("/api/billing/simulate", json={"plan": "free", "currency": "NGN"})
    assert r.status_code == 400
    r = api.post("/api/billing/simulate", json={"plan": "business", "currency": "NGN"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["plan_tier"] == "business"
    assert "Business plan" in r.json()["message"]


# ------------------------------------------------------------ approvals

def test_approval_links_are_unguessable_revocable_and_safe(api):
    user = signup(api, uid("apv"))
    with db.dbc() as conn:
        client = insert_client(conn, user["id"], "Approval client")
        post = insert_post(conn, user["id"], client["id"], title="Approve me",
                           caption="Look at this", status="scheduled",
                           scheduled_at="2026-12-30T09:00:00Z", media_file="x.mp4")
    pid = post["id"]

    # Another user cannot create or revoke a link for this post.
    other = TestClient(main.app)
    signup(other, uid("apv-other"))
    assert other.post(f"/api/posts/{pid}/approval-link").status_code == 404
    assert other.delete(f"/api/posts/{pid}/approval-link").status_code == 404

    r = api.post(f"/api/posts/{pid}/approval-link")
    assert r.status_code == 200, r.text
    data = r.json()
    token1 = data["post"]["approval"]["token"]
    assert data["post"]["approval"]["link_active"] is True
    assert data["post"]["approval"]["status"] == "none"
    assert token1 in data["link"]
    assert "/approve/" in data["link"]
    assert len(token1) >= 40
    # Second post gets a different random token.
    with db.dbc() as conn:
        p2 = insert_post(conn, user["id"], client["id"], title="Second")
    tokn2 = api.post(f"/api/posts/{p2['id']}/approval-link").json()["post"]["approval"]["token"]
    assert tokn2 != token1

    # Public no-login view shows only the post preview.
    pub = TestClient(main.app)
    r = pub.get(f"/api/approve/{token1}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["post"]["title"] == "Approve me"
    assert body["post"]["caption"] == "Look at this"
    assert body["post"]["client_name"] == "Approval client"
    assert body["post"]["media_url"] == "/media/x.mp4"
    assert body["approval"]["status"] == "pending"
    raw = json.dumps(body).lower()
    for secret in ("password", "email", "token", "user_id", "paystack", "api_key"):
        assert secret not in raw
    assert "token" not in body["approval"]
    page = pub.get(f"/approve/{token1}")
    assert page.status_code == 200
    assert "Client review" in page.text and "PostPilot" in page.text
    # No auth cookie is needed (fresh client, no session).
    assert not pub.cookies

    # Client taps Approve.
    r = pub.post(f"/api/approve/{token1}", json={"action": "approve"})
    assert r.status_code == 200, r.text
    assert r.json()["approval"]["status"] == "approved"
    owner_view = api.get(f"/api/posts/{pid}").json()["post"]
    assert owner_view["approval"]["status"] == "approved"
    assert owner_view["approval"]["decided_at"]

    # Client asks for changes with a note.
    r = pub.post(f"/api/approve/{token1}", json={"action": "changes", "note": "Change the title please"})
    assert r.status_code == 200, r.text
    assert r.json()["approval"]["status"] == "changes"
    assert r.json()["approval"]["note"] == "Change the title please"
    listed = api.get(f"/api/posts?client_id={client['id']}").json()["posts"]
    found = [x for x in listed if x["id"] == pid][0]
    assert found["approval"]["status"] == "changes"
    assert found["approval"]["note"] == "Change the title please"

    # Bad action and bad token.
    r = pub.post(f"/api/approve/{token1}", json={"action": "maybe"})
    assert r.status_code == 400
    assert "Choose Approve or Request changes." in r.json()["detail"]
    assert pub.get("/api/approve/not-a-real-token").status_code == 404
    assert pub.post("/api/approve/not-a-real-token", json={"action": "approve"}).status_code == 404

    # New link replaces the old one: old link stops working, answer resets.
    r = api.post(f"/api/posts/{pid}/approval-link")
    token2 = r.json()["post"]["approval"]["token"]
    assert token2 != token1
    assert r.json()["post"]["approval"]["status"] == "none"
    assert pub.get(f"/api/approve/{token1}").status_code == 404
    assert pub.get(f"/api/approve/{token2}").status_code == 200

    # Revoke kills the link for good.
    r = api.delete(f"/api/posts/{pid}/approval-link")
    assert r.status_code == 200, r.text
    assert r.json()["post"]["approval"]["link_active"] is False
    assert r.json()["post"]["approval"]["token"] == ""
    assert pub.get(f"/api/approve/{token2}").status_code == 404
    assert pub.post(f"/api/approve/{token2}", json={"action": "approve"}).status_code == 404
    # A fresh link can still be made later.
    r = api.post(f"/api/posts/{pid}/approval-link")
    assert r.status_code == 200
    assert pub.get(f"/api/approve/{r.json()['post']['approval']['token']}").status_code == 200
    assert approvals.ACTIONS["approve"] == "approved"


# ------------------------------------------------------------ calendar

def test_calendar_month_grouping_and_client_filter(api):
    user = signup(api, uid("cal"))
    with db.dbc() as conn:
        a = insert_client(conn, user["id"], "Cal A")
        b = insert_client(conn, user["id"], "Cal B")
        insert_post(conn, user["id"], a["id"], title="Scheduled A", status="scheduled",
                    scheduled_at="2026-12-05T09:00:00Z")
        published = insert_post(conn, user["id"], a["id"], title="Posted A", status="published",
                                published_at="2026-12-10T10:00:00Z")
        failed = insert_post(conn, user["id"], a["id"], title="Failed A", status="failed",
                             scheduled_at="2026-12-10T18:00:00Z", error="Token expired")
        insert_post(conn, user["id"], a["id"], title="Manual A", status="posted_manual",
                    published_at="2026-12-20T12:00:00Z")
        insert_post(conn, user["id"], a["id"], title="Next month A", status="scheduled",
                    scheduled_at="2027-01-02T09:00:00Z")
        insert_post(conn, user["id"], b["id"], title="Scheduled B", status="scheduled",
                    scheduled_at="2026-12-10T11:00:00Z")
        other_user = insert_client(conn, 999999, "Not mine")

    r = api.get(f"/api/calendar?client_id={a['id']}&month=2026-12")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["month"] == "2026-12"
    assert sorted(data["days"].keys()) == ["2026-12-05", "2026-12-10", "2026-12-20"]
    assert data["total"] == 4
    assert data["days"]["2026-12-05"][0]["title"] == "Scheduled A"
    assert data["days"]["2026-12-05"][0]["bucket"] == "scheduled"
    day10 = data["days"]["2026-12-10"]
    assert [x["title"] for x in day10] == ["Posted A", "Failed A"]
    assert [x["bucket"] for x in day10] == ["posted", "failed"]
    assert day10[1]["error"] == "Token expired"
    assert data["days"]["2026-12-20"][0]["bucket"] == "posted"
    assert all(x["id"] != published["id"] or x["title"] == "Posted A" for x in day10)
    assert all(x["client_name"] == "Cal A" for items in data["days"].values() for x in items)
    assert "2026-12-10" in data["days"] and failed["id"] in [x["id"] for x in data["days"]["2026-12-10"]]

    # Without client filter: both clients, but nothing outside this month or other accounts.
    r = api.get("/api/calendar?month=2026-12")
    data = r.json()
    assert data["total"] == 5
    titles = [x["title"] for items in data["days"].values() for x in items]
    assert "Scheduled B" in titles and "Scheduled A" in titles
    assert "Next month A" not in titles

    # Bad month and someone else's client.
    assert api.get("/api/calendar?month=2026-13").status_code == 400
    assert api.get("/api/calendar?month=bad").status_code == 400
    assert api.get(f"/api/calendar?client_id={other_user['id']}&month=2026-12").status_code == 404
    # Default month is the current month.
    data = api.get("/api/calendar").json()
    assert data["month"] == month_key()


# ------------------------------------------------------------ weekly report

def test_weekly_report_counts_top_post_and_summary(api):
    user = signup(api, uid("rep"))
    with db.dbc() as conn:
        c = insert_client(conn, user["id"], "Report client")
        insert_post(conn, user["id"], c["id"], title="Video post", status="scheduled",
                    created_at="2026-12-08T08:00:00Z", media_file="v1.mp4")
        insert_post(conn, user["id"], c["id"], title="Failed post", status="failed",
                    created_at="2026-12-09T08:00:00Z", error="Bad token")
        top = insert_post(conn, user["id"], c["id"], title="Winner post", status="published",
                          created_at="2026-12-10T08:00:00Z", published_at="2026-12-10T10:00:00Z",
                          media_file="v2.mp4", stats=json.dumps({"views": 500, "likes": 20, "comments": 3}))
        insert_post(conn, user["id"], c["id"], title="Small post", status="posted_manual",
                    created_at="2026-12-11T08:00:00Z", published_at="2026-12-11T09:00:00Z",
                    stats=json.dumps({"views": 100}))
        insert_post(conn, user["id"], c["id"], title="Old post", status="published",
                    created_at="2026-12-01T08:00:00Z", published_at="2026-12-01T09:00:00Z",
                    stats=json.dumps({"views": 9999}))
        quiet = insert_client(conn, user["id"], "Quiet client")
        insert_post(conn, user["id"], quiet["id"], title="No stats", status="scheduled",
                    created_at="2026-12-09T09:00:00Z")
        other = insert_client(conn, 999998, "Other")

    r = api.get(f"/api/clients/{c['id']}/report?start=2026-12-07")
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["client_id"] == c["id"]
    assert rep["client_name"] == "Report client"
    assert rep["start"] == "2026-12-07" and rep["end"] == "2026-12-13"
    assert rep["posts_made"] == 4
    assert rep["videos_made"] == 2
    assert rep["posts_failed"] == 1
    assert rep["top_post"]["id"] == top["id"]
    assert rep["top_post"]["title"] == "Winner post"
    assert rep["top_post"]["views"] == 500
    assert rep["top_post"]["likes"] == 20 and rep["top_post"]["comments"] == 3
    assert "4 posts made" in rep["summary"]
    assert "2 videos made" in rep["summary"]
    assert "1 failed" in rep["summary"]
    assert "Winner post" in rep["summary"] and "500 views" in rep["summary"]

    # No views data: top post is empty and the summary says so plainly.
    r = api.get(f"/api/clients/{quiet['id']}/report?start=2026-12-07")
    rep = r.json()
    assert rep["posts_made"] == 1
    assert rep["videos_made"] == 0
    assert rep["posts_failed"] == 0
    assert rep["top_post"] is None
    assert "Views data is not available yet" in rep["summary"]

    # Default week ends today.
    rep = api.get(f"/api/clients/{c['id']}/report").json()
    assert rep["start"] and rep["end"]
    d0 = datetime.strptime(rep["start"], "%Y-%m-%d")
    d1 = datetime.strptime(rep["end"], "%Y-%m-%d")
    assert (d1 - d0).days == 6
    # Bad date and other user's client.
    assert api.get(f"/api/clients/{c['id']}/report?start=not-a-date").status_code == 400
    assert api.get(f"/api/clients/{other['id']}/report").status_code == 404


# ------------------------------------------------------------ privacy & legal

def test_normal_users_never_see_keys_or_master_code_area(api, monkeypatch):
    make_owner(api, monkeypatch, uid("privacy-owner"))
    with db.dbc() as conn:
        db.set_setting(conn, "pexels_api_key", "pexels-secret-9876")
        db.set_setting(conn, "tiktok_client_secret", "tiktok-secret-5555")

    owner_settings = api.get("/api/settings")
    assert owner_settings.status_code == 200
    text = owner_settings.text
    assert "pexels-secret-9876" not in text
    assert "tiktok-secret-5555" not in text
    fields = owner_settings.json()["fields"]
    assert fields["pexels_api_key"]["value"].endswith("9876")
    assert fields["pexels_api_key"]["value"].startswith("\u2022")
    assert owner_settings.json()["allow_master_entry"] is True

    normal = TestClient(main.app)
    signup(normal, uid("privacy-normal"))
    r = normal.get("/api/settings")
    assert r.status_code == 200
    data = r.json()
    # No key fields at all, and the master code area is hidden once an owner exists.
    assert "fields" not in data
    assert data["allow_master_entry"] is False
    assert "pexels-secret-9876" not in r.text and "tiktok-secret-5555" not in r.text
    # Normal users cannot save server settings.
    assert normal.put("/api/settings", json={"pexels_api_key": "hack"}).status_code == 403

    # Other responses never leak stored keys or password hashes.
    for path in ("/api/meta", "/api/plan", "/api/auth/me"):
        rr = normal.get(path)
        assert rr.status_code == 200, (path, rr.text)
        body = rr.text
        for secret in ("pexels-secret-9876", "tiktok-secret-5555", "password_hash", "pbkdf2$"):
            assert secret not in body, (path, secret)
    # Landing page has no secrets either.
    landing = normal.get("/").text
    assert "pexels-secret-9876" not in landing


def test_legal_pages_and_real_account_deletion(api):
    for path, needle in (("/terms", "Terms of service"),
                         ("/privacy", "Privacy policy"),
                         ("/data-deletion", "Delete your account and data")):
        r = api.get(path)
        assert r.status_code == 200, path
        assert needle in r.text
        assert "Billing and payment records" in r.text or "Billing and payment records stay" in r.text

    email = uid("del")
    user = signup(api, email)
    keep_email = uid("keep")
    keep_user = signup(TestClient(main.app), keep_email)

    media_dir = db.MEDIA_DIR
    thumb_dir = db.THUMB_DIR
    m_file = f"del-{uuid.uuid4().hex[:8]}.mp4"
    t_file = f"del-{uuid.uuid4().hex[:8]}.jpg"
    (media_dir / m_file).write_bytes(b"fake-video")
    (thumb_dir / t_file).write_bytes(b"fake-thumb")

    with db.dbc() as conn:
        c = insert_client(conn, user["id"], "Delete client")
        insert_post(conn, user["id"], c["id"], title="Delete post", media_file=m_file, thumb_file=t_file)
        insert_client(conn, keep_user["id"], "Keep client")
        # A successful past payment (billing record) for the user being deleted.
        billing.activate(conn, user["id"], "paystack", "REF-KEEP-" + uuid.uuid4().hex[:8],
                         "NGN", 3000, plan_tier="creator")
        db.set_setting(conn, "pexels_api_key", "server-wide-keep-4321")

    # Wrong confirmation and wrong password do nothing.
    r = api.post("/api/account/delete", json={"password": "pw123456", "confirm": "yes"})
    assert r.status_code == 400
    assert "Type DELETE to confirm." in r.json()["detail"]
    r = api.post("/api/account/delete", json={"password": "wrong-password", "confirm": "DELETE"})
    assert r.status_code == 403
    with db.dbc() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE id=?", (user["id"],)).fetchone() is not None
        assert conn.execute("SELECT COUNT(*) AS c FROM clients WHERE user_id=?", (user["id"],)).fetchone()["c"] == 1

    # Confirmed with the right password: account data is really deleted.
    r = api.post("/api/account/delete", json={"password": "pw123456", "confirm": "DELETE"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["deleted"] is True
    assert any("Billing" in k for k in body["kept"])
    assert "Billing records stay" in body["message"]
    # Session is gone.
    assert api.get("/api/auth/me").status_code == 401
    assert api.get("/api/clients").status_code == 401
    with db.dbc() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE id=?", (user["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM sessions WHERE user_id=?", (user["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM clients WHERE user_id=?", (user["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM posts WHERE user_id=?", (user["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM ai_usage WHERE user_id=?", (user["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM video_usage WHERE user_id=?", (user["id"],)).fetchone() is None
        # Billing records stay.
        pays = conn.execute("SELECT * FROM payments WHERE user_id=?", (user["id"],)).fetchall()
        assert len(pays) >= 1 and all(p["status"] == "success" for p in pays)
        # Another account and server settings are untouched.
        assert conn.execute("SELECT 1 FROM users WHERE id=?", (keep_user["id"],)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM clients WHERE user_id=?", (keep_user["id"],)).fetchone() is not None
        assert db.get_secret("pexels_api_key", conn) == "server-wide-keep-4321"
    assert not (media_dir / m_file).exists()
    assert not (thumb_dir / t_file).exists()
