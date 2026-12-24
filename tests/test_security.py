"""Phase 1 security tests. Run with pytest on SQLite (default) and Postgres (DATABASE_URL)."""
import hashlib
import hmac
import ipaddress
import json
import socket
import uuid

import pytest
from fastapi.testclient import TestClient

import auth
import billing
import crypto
import db
import main
import maker
import net
import social
from conftest import SESSION_KEY, login, make_owner, signup


def uid(prefix="u"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.test"


def me(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 200, r.text
    return r.json()["user"]


def raw_user(user_id):
    with db.dbc() as conn:
        return dict(conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


# ------------------------------------------------------------ owner rules

def test_signup_never_makes_owner_and_owner_flag_stays(api, monkeypatch):
    email = uid("first")
    monkeypatch.setenv("POSTPILOT_OWNER_EMAILS", email)  # old env var must do nothing
    user = signup(api, email)
    assert user["is_owner"] is False
    assert user["unlimited"] is False
    assert user["active"] is False
    assert raw_user(user["id"])["is_owner"] == 0

    r = login(api, email)
    assert r.status_code == 200
    assert r.json()["user"]["is_owner"] is False

    # Second signup is also not the owner.
    other = signup(api, uid("second"))
    assert other["is_owner"] is False

    # An account that already has the owner flag keeps it after login.
    with db.dbc() as conn:
        conn.execute("UPDATE users SET is_owner=1, unlimited=1, plan='owner' WHERE id=?", (user["id"],))
    r = login(api, email)
    assert r.status_code == 200
    assert r.json()["user"]["is_owner"] is True
    assert r.json()["user"]["active"] is True


def test_only_master_code_grants_owner(api, monkeypatch):
    email = uid("master")
    user = signup(api, email)
    assert user["is_owner"] is False

    monkeypatch.setenv("MASTER_CODE", "TEST-MASTER-CODE-123")
    r = api.post("/api/settings/master-code", json={"code": "wrong-code"})
    assert r.status_code == 403
    r = api.post("/api/settings/master-code", json={"code": "TEST-MASTER-CODE-123"})
    assert r.status_code == 200, r.text
    data = r.json()["user"]
    assert data["is_owner"] is True
    assert data["unlimited"] is True
    assert data["active"] is True
    row = raw_user(user["id"])
    assert row["is_owner"] == 1 and row["unlimited"] == 1 and row["plan"] == "owner"


def test_master_code_not_logged(capsys, monkeypatch):
    secret = "SUPER-SECRET-MASTER-CODE-987"
    monkeypatch.setenv("MASTER_CODE", secret)
    with TestClient(main.app):
        pass
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert secret not in out
    assert "Master backup code is set" in out


def test_landing_has_no_owner_email(api):
    html = api.get("/").text
    assert "akindediekola67@gmail.com" not in html


# ------------------------------------------------------------ rate limits

def test_login_rate_limit(api):
    email = uid("rl")
    signup(api, email)
    for _ in range(auth.LOGIN_LIMIT):
        r = login(api, email, "wrong-password")
        assert r.status_code == 401
    r = login(api, email, "wrong-password")
    assert r.status_code == 429
    assert "Retry-After" in r.headers
    # Even the right password waits while locked out.
    r = login(api, email)
    assert r.status_code == 429
    # Another account is not blocked.
    other = uid("rl-other")
    signup(api, other)
    assert login(api, other).status_code == 200
    # After the window passes, the first account can log in again.
    with db.dbc() as conn:
        conn.execute("UPDATE rate_limits SET reset_at=0 WHERE key LIKE ?", (f"%{email}",))
    assert login(api, email).status_code == 200


def test_master_code_rate_limit(api, monkeypatch):
    email = uid("mrl")
    signup(api, email)
    monkeypatch.setenv("MASTER_CODE", "TEST-MASTER-CODE-123")
    for _ in range(auth.MASTER_LIMIT):
        r = api.post("/api/settings/master-code", json={"code": "bad"})
        assert r.status_code == 403
    r = api.post("/api/settings/master-code", json={"code": "TEST-MASTER-CODE-123"})
    assert r.status_code == 429
    assert "Retry-After" in r.headers
    assert me(api)["is_owner"] is False
    # A different account can still use the code.
    api2 = TestClient(main.app)
    signup(api2, uid("mrl2"))
    r = api2.post("/api/settings/master-code", json={"code": "TEST-MASTER-CODE-123"})
    assert r.status_code == 200


# ------------------------------------------------------------ billing

def test_simulate_payment_needs_dev_mode(api, monkeypatch):
    email = uid("sim")
    signup(api, email)
    assert api.get("/api/meta").json()["billing"]["simulate"] is False
    r = api.post("/api/billing/simulate", json={"currency": "NGN"})
    assert r.status_code == 403
    assert me(api)["active"] is False

    monkeypatch.setenv("POSTPILOT_DEV_MODE", "1")
    assert api.get("/api/meta").json()["billing"]["simulate"] is True
    r = api.post("/api/billing/simulate", json={"currency": "NGN"})
    assert r.status_code == 200, r.text
    assert me(api)["active"] is True
    assert me(api)["plan"] == "active"

    # A Paystack key turns simulation off even in dev mode.
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_fake")
    assert api.get("/api/meta").json()["billing"]["simulate"] is False
    r = api.post("/api/billing/simulate", json={"currency": "NGN"})
    assert r.status_code == 403


def _webhook_event(kind, email):
    body = json.dumps({"event": kind, "data": {"customer": {"email": email},
                                               "subscription_code": "SUB_test"}}).encode()
    sig = hmac.new(b"sk_test_fake", body, hashlib.sha512).hexdigest()
    return body, sig


def test_cancellation_keeps_access_until_expiry(api, monkeypatch):
    email = uid("cancel")
    user = signup(api, email)
    future = "2099-01-01T00:00:00Z"
    with db.dbc() as conn:
        conn.execute("UPDATE users SET plan='active', plan_expires_at=? WHERE id=?", (future, user["id"]))
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_fake")
    assert billing.test_mode() is False

    for kind in ("subscription.disable", "subscription.notcreate"):
        body, sig = _webhook_event(kind, email)
        r = api.post("/api/billing/webhook", content=body,
                     headers={"x-paystack-signature": sig, "Content-Type": "application/json"})
        assert r.status_code == 200, r.text
        row = raw_user(user["id"])
        assert row["plan"] == "active"
        assert row["plan_expires_at"] == future
        assert me(api)["active"] is True

    # Once the paid period is over, the next disable event locks the account.
    with db.dbc() as conn:
        conn.execute("UPDATE users SET plan_expires_at='2000-01-01T00:00:00Z' WHERE id=?", (user["id"],))
    body, sig = _webhook_event("subscription.disable", email)
    r = api.post("/api/billing/webhook", content=body,
                 headers={"x-paystack-signature": sig, "Content-Type": "application/json"})
    assert r.status_code == 200
    assert raw_user(user["id"])["plan"] == "locked"
    assert me(api)["active"] is False


# ------------------------------------------------------------ owner-only server tokens

def test_server_tokens_only_for_owner(api, monkeypatch):
    owner = make_owner(api, monkeypatch, uid("own"))
    with db.dbc() as conn:
        db.set_setting(conn, "youtube_access_token", "server-yt-token-9876")
        owner_row = dict(conn.execute("SELECT * FROM users WHERE id=?", (owner["id"],)).fetchone())

    # Owner client with no client-level token uses the server token.
    r = api.post("/api/clients", json={"name": "Owner client"})
    assert r.status_code == 201, r.text
    owner_client = r.json()["client"]
    assert owner_client["connections"]["youtube"]["connected"] is True

    # A normal paid user does not see or use the server token.
    api2 = TestClient(main.app)
    monkeypatch.setenv("POSTPILOT_DEV_MODE", "1")
    normal = signup(api2, uid("normal"))
    assert api2.post("/api/billing/simulate", json={"currency": "NGN"}).status_code == 200
    r = api2.post("/api/clients", json={"name": "Normal client"})
    assert r.status_code == 201, r.text
    normal_client = r.json()["client"]
    assert normal_client["connections"]["youtube"]["connected"] is False

    with db.dbc() as conn:
        normal = dict(conn.execute("SELECT * FROM users WHERE id=?", (normal["id"],)).fetchone())
        assert social.load_settings(conn, normal)["youtube_access_token"] == ""
        assert social.load_settings(conn, owner_row)["youtube_access_token"] == "server-yt-token-9876"
        assert social.load_settings(conn, None)["youtube_access_token"] == ""
        # connection_status uses the same settings.
        client_dict = dict(conn.execute("SELECT * FROM clients WHERE id=?", (normal_client["id"],)).fetchone())
        assert social.connection_status(client_dict, social.load_settings(conn, normal))["youtube"]["connected"] is False
        assert social.connection_status(client_dict, social.load_settings(conn, owner_row))["youtube"]["connected"] is True
        assert social.load_settings(conn, owner_row)["youtube_access_token"] == "server-yt-token-9876"

        # Publishing without a client token for the normal user goes to the tray, not the owner token.
        media = db.MEDIA_DIR / "test_owner_token.mp4"
        media.write_bytes(b"fake")
        post = {"id": 0, "platform": "youtube", "title": "T", "caption": "C", "hashtags": "",
                "description": "D", "copy_json": "{}", "media_file": media.name}
        res = social.publish(conn, post, client_dict, normal)
        assert res["ok"] is False and res["tray"] is True
        media.unlink(missing_ok=True)

        # The normal user can still use their own per-client token.
        client_dict["accounts"] = json.dumps(crypto.encrypt_accounts({"youtube_access_token": "own-token-1234"}))
        assert social.connection_status(client_dict, social.load_settings(conn, normal))["youtube"]["connected"] is True


# ------------------------------------------------------------ encryption + migration

def test_tokens_encrypted_at_rest_and_migrated(api, monkeypatch):
    email = uid("enc")
    user = signup(api, email)
    now = db.now_iso()

    # Legacy plaintext rows, as stored before this change.
    with db.dbc() as conn:
        db.set_setting(conn, "youtube_api_key", "plain-api-key")  # not a token: stays plain
        conn.execute(
            "INSERT INTO app_settings(key, value) VALUES('youtube_access_token', 'legacy-setting-token-1111') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        conn.execute(
            "INSERT INTO clients(user_id, name, accounts, created_at, updated_at) VALUES(?,?,?,?,?)",
            (user["id"], "Legacy client",
             json.dumps({"youtube_access_token": "legacy-client-token-2222", "youtube_channel_id": "UC123"}),
             now, now))

    with db.dbc() as conn:
        row = conn.execute("SELECT id FROM clients WHERE user_id=? AND name='Legacy client' LIMIT 1",
                           (user["id"],)).fetchone()
        client_id = row["id"]
        changed = crypto.migrate_plaintext_tokens(conn)
        assert changed >= 2
        assert crypto.migrate_plaintext_tokens(conn) == 0  # second run does nothing

    with db.dbc() as conn:
        raw_setting = conn.execute("SELECT value FROM app_settings WHERE key='youtube_access_token'").fetchone()["value"]
        raw_api = conn.execute("SELECT value FROM app_settings WHERE key='youtube_api_key'").fetchone()["value"]
        raw_client = conn.execute("SELECT accounts FROM clients WHERE id=?", (client_id,)).fetchone()["accounts"]
    assert raw_setting.startswith("enc:v1:")
    assert "legacy-setting-token-1111" not in raw_setting
    assert raw_api == "plain-api-key"
    accounts_raw = json.loads(raw_client)
    assert accounts_raw["youtube_access_token"].startswith("enc:v1:")
    assert "legacy-client-token-2222" not in raw_client
    assert accounts_raw["youtube_channel_id"] == "UC123"
    # Reads give the plaintext back.
    assert db.get_secret("youtube_access_token") == "legacy-setting-token-1111"
    assert social._accounts({"accounts": raw_client})["youtube_access_token"] == "legacy-client-token-2222"

    # A wrong key cannot read the token.
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", crypto.Fernet.generate_key().decode())
    assert crypto.decrypt(raw_setting) == ""
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", SESSION_KEY)

    # Saving through the API encrypts tokens too.
    api2 = TestClient(main.app)
    make_owner(api2, monkeypatch, uid("enc-owner"))
    r = api2.post("/api/clients", json={"name": "New client",
                                        "accounts": {"youtube_access_token": "api-client-token-3333",
                                                     "youtube_channel_id": "UC999"}})
    assert r.status_code == 201, r.text
    created = r.json()["client"]
    with db.dbc() as conn:
        stored = conn.execute("SELECT accounts FROM clients WHERE id=?", (created["id"],)).fetchone()["accounts"]
    assert "api-client-token-3333" not in stored
    assert "enc:v1:" in stored
    assert created["accounts"]["youtube_access_token"].endswith("3333")

    r = api2.put("/api/settings", json={"youtube_access_token": "setting-token-4444"})
    assert r.status_code == 200, r.text
    with db.dbc() as conn:
        stored = conn.execute("SELECT value FROM app_settings WHERE key='youtube_access_token'").fetchone()["value"]
    assert "setting-token-4444" not in stored and stored.startswith("enc:v1:")
    fields = api2.get("/api/settings").json()["fields"]
    assert fields["youtube_access_token"]["value"].endswith("4444")


def test_tokens_refused_without_encryption_key(api, monkeypatch):
    make_owner(api, monkeypatch, uid("nokey"))
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    assert crypto.key_configured() is False
    with pytest.raises(crypto.CryptoError):
        crypto.encrypt("abc")
    r = api.post("/api/clients", json={"name": "C", "accounts": {"youtube_access_token": "tok-1234"}})
    assert r.status_code == 503
    r = api.put("/api/settings", json={"youtube_access_token": "tok-1234"})
    assert r.status_code == 503
    # A client with no token still works.
    r = api.post("/api/clients", json={"name": "No token"})
    assert r.status_code == 201


# ------------------------------------------------------------ music URL safety

def _fake_getaddrinfo(host, port, *args, **kwargs):
    if host == "music.example":
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
    if host == "internal.example":
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
    ip = ipaddress.ip_address(host)  # literal IP: keep it
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (host, port))]


def test_music_url_blocks_internal_addresses(api, monkeypatch, tmp_path):
    monkeypatch.setattr(net.socket, "getaddrinfo", _fake_getaddrinfo)
    for bad in ("http://localhost/x.mp3", "http://127.0.0.1/x.mp3", "http://10.0.0.1/x.mp3",
                "http://192.168.1.5/x.mp3", "http://169.254.169.254/latest/meta-data",
                "http://[::1]/x.mp3", "http://0.0.0.0/x.mp3", "http://internal.example/x.mp3",
                "file:///etc/passwd", "ftp://music.example/x.mp3", "gopher://127.0.0.1/x"):
        with pytest.raises(net.UnsafeURLError):
            net.validate_public_url(bad)
    assert net.validate_public_url("https://music.example/song.mp3") == "https://music.example/song.mp3"

    # download_music refuses an internal URL without making a request.
    out = tmp_path / "music.bin"
    assert maker.download_music("http://127.0.0.1/secret.mp3", out) is False
    assert maker.download_music("http://internal.example/secret.mp3", out) is False
    assert not out.exists()

    # The maker endpoint rejects an internal music URL.
    make_owner(api, monkeypatch, uid("music"))
    r = api.post("/api/clients", json={"name": "Music client"})
    assert r.status_code == 201
    cid = r.json()["client"]["id"]
    r = api.post("/api/maker", data={"client_id": str(cid), "title": "Test",
                                     "music_url": "http://127.0.0.1/x.mp3"})
    assert r.status_code == 400, r.text
    assert "public internet address" in r.json()["detail"]
