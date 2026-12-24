"""Shared test setup. Uses a fresh temp SQLite folder, or DATABASE_URL if set."""
import os
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Set env before the app modules read it. Keep the database backend from the caller
# (DATABASE_URL empty -> SQLite, set -> Postgres).
SESSION_KEY = Fernet.generate_key().decode()
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="postpilot-tests-"))
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", SESSION_KEY)
for _name in ("POSTPILOT_DEV_MODE", "MASTER_CODE", "PAYSTACK_SECRET_KEY", "POSTPILOT_OWNER_EMAILS",
              "PAYSTACK_PLAN_CREATOR", "PAYSTACK_PLAN_BUSINESS", "PAYSTACK_PLAN_NGN", "PAYSTACK_PLAN_USD",
              "PRICE_NGN", "PRICE_USD"):
    os.environ.pop(_name, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import main  # noqa: E402

# Importing main creates the schema and folders. Make sure the tables exist first.
db.init_db()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Every test starts with no dev mode, no Paystack key, no master code env."""
    import billing
    import crypto

    monkeypatch.delenv("POSTPILOT_DEV_MODE", raising=False)
    monkeypatch.delenv("PAYSTACK_SECRET_KEY", raising=False)
    monkeypatch.delenv("MASTER_CODE", raising=False)
    monkeypatch.delenv("POSTPILOT_OWNER_EMAILS", raising=False)
    for _k in ("PAYSTACK_PLAN_CREATOR", "PAYSTACK_PLAN_BUSINESS", "PAYSTACK_PLAN_NGN", "PAYSTACK_PLAN_USD",
               "PRICE_NGN", "PRICE_USD"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", SESSION_KEY)
    assert crypto.key_configured()
    assert billing.test_mode()
    with db.dbc() as conn:
        conn.execute("DELETE FROM rate_limits")
    yield


@pytest.fixture()
def api():
    """A fresh browser session (own cookies) against the app."""
    return TestClient(main.app)


def signup(client, email, password="pw123456", name=""):
    r = client.post("/api/auth/signup", json={"email": email, "password": password, "name": name})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def login(client, email, password="pw123456"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def make_owner(client, monkeypatch, email, code="TEST-MASTER-CODE-123", password="pw123456"):
    monkeypatch.setenv("MASTER_CODE", code)
    signup(client, email, password)
    r = client.post("/api/settings/master-code", json={"code": code})
    assert r.status_code == 200, r.text
    return r.json()["user"]
