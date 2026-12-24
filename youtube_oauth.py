"""YouTube sign-in with Google OAuth 2.0.

The feature is off unless GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and
TOKEN_ENCRYPTION_KEY are set. The refresh token is stored in the client's
accounts, encrypted with the existing TOKEN_ENCRYPTION_KEY. Before each
upload the access token is refreshed.

A single-use state token (valid 10 minutes) prevents login CSRF.
No secret is written to the log.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

import crypto
import db

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"
STATE_MINUTES = 10


def client_id() -> str:
    return (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()


def client_secret() -> str:
    return (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()


def configured() -> bool:
    """True only when the Google client and token encryption are both ready."""
    return bool(client_id() and client_secret() and crypto.key_configured())


def public_base(base_url: str) -> str:
    pub = (os.environ.get("POSTPILOT_PUBLIC_URL") or "").strip().rstrip("/")
    if pub:
        return pub
    return (base_url or "").strip().rstrip("/")


def redirect_uri(base_url: str) -> str:
    return public_base(base_url) + "/api/oauth/youtube/callback"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_state(conn, user_id: int, client_pk: int) -> str:
    """Store a one-time state token for this user and client."""
    now = _now()
    conn.execute("DELETE FROM oauth_states WHERE expires_at <= ?", (now.strftime("%Y-%m-%dT%H:%M:%SZ"),))
    state = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO oauth_states(state, user_id, client_id, created_at, expires_at) VALUES(?,?,?,?,?)",
        (
            state,
            user_id,
            client_pk,
            db.now_iso(),
            (now + timedelta(minutes=STATE_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )
    return state


def consume_state(conn, state: str) -> dict | None:
    """Return the saved state row once, or None when missing, used or expired."""
    raw = (state or "").strip()
    if not raw:
        return None
    row = conn.execute(
        "SELECT state, user_id, client_id, expires_at FROM oauth_states WHERE state=?", (raw,)
    ).fetchone()
    if not row:
        return None
    data = dict(row)
    conn.execute("DELETE FROM oauth_states WHERE state=?", (raw,))
    if (data.get("expires_at") or "") <= db.now_iso():
        return None
    return data


def authorize_url(redirect: str, state: str) -> str:
    params = {
        "client_id": client_id(),
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state,
    }
    return AUTH_URL + "?" + urlencode(params)


def _expiry_iso(seconds) -> str:
    try:
        secs = max(60, int(seconds or 3600))
    except (TypeError, ValueError):
        secs = 3600
    return (_now() + timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def exchange_code(code: str, redirect: str) -> dict | None:
    """Swap the auth code for tokens. Returns None on any failure."""
    try:
        r = httpx.post(
            TOKEN_URL,
            data={
                "client_id": client_id(),
                "client_secret": client_secret(),
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect,
            },
            timeout=25,
        )
        if r.status_code >= 300:
            return None
        data = r.json() or {}
        access = str(data.get("access_token") or "")
        refresh = str(data.get("refresh_token") or "")
        if not access or not refresh:
            return None
        return {"access_token": access, "refresh_token": refresh, "expires_in": int(data.get("expires_in") or 3600)}
    except Exception:
        return None


def refresh_access_token(refresh_token: str) -> dict | None:
    """Get a new access token from a stored refresh token."""
    if not refresh_token or not configured():
        return None
    try:
        r = httpx.post(
            TOKEN_URL,
            data={
                "client_id": client_id(),
                "client_secret": client_secret(),
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=25,
        )
        if r.status_code >= 300:
            return None
        data = r.json() or {}
        access = str(data.get("access_token") or "")
        if not access:
            return None
        return {
            "access_token": access,
            "refresh_token": str(data.get("refresh_token") or refresh_token),
            "expires_in": int(data.get("expires_in") or 3600),
        }
    except Exception:
        return None


def _load_raw_accounts(client: dict) -> dict:
    try:
        data = json.loads(client.get("accounts") or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def connect_client(conn, client: dict, tokens: dict) -> None:
    """Save encrypted refresh and access tokens on the client row."""
    raw = _load_raw_accounts(client)
    raw["youtube_refresh_token"] = crypto.encrypt(tokens["refresh_token"])
    raw["youtube_access_token"] = crypto.encrypt(tokens["access_token"])
    raw["youtube_token_expires_at"] = _expiry_iso(tokens.get("expires_in"))
    raw["youtube_oauth"] = "1"
    conn.execute(
        "UPDATE clients SET accounts=?, updated_at=? WHERE id=?",
        (json.dumps(raw), db.now_iso(), client["id"]),
    )


def disconnect_client(conn, client: dict) -> None:
    """Remove the YouTube sign-in tokens for this client."""
    raw = _load_raw_accounts(client)
    for key in ("youtube_refresh_token", "youtube_access_token", "youtube_token_expires_at", "youtube_oauth"):
        raw.pop(key, None)
    conn.execute(
        "UPDATE clients SET accounts=?, updated_at=? WHERE id=?",
        (json.dumps(raw), db.now_iso(), client["id"]),
    )


def refresh_client_token(conn, client: dict) -> tuple[dict, str | None]:
    """Refresh the access token for a client that signed in with Google.

    Returns (client, error). When the client has no refresh token, the client is
    returned unchanged and error is None. On success the new access token is
    stored encrypted and returned in the client dict for the adapter.
    """
    if not configured():
        return client, None
    try:
        accounts = json.loads(client.get("accounts") or "{}")
        if not isinstance(accounts, dict):
            return client, None
        plain = crypto.decrypt_accounts(accounts)
        refresh_token = str(plain.get("youtube_refresh_token") or "").strip()
    except (ValueError, TypeError):
        return client, None
    if not refresh_token:
        return client, None
    tokens = refresh_access_token(refresh_token)
    if not tokens:
        return client, "YouTube sign-in expired or was removed. Connect YouTube again in the app."
    raw = _load_raw_accounts(client)
    raw["youtube_refresh_token"] = crypto.encrypt(tokens["refresh_token"])
    raw["youtube_access_token"] = crypto.encrypt(tokens["access_token"])
    raw["youtube_token_expires_at"] = _expiry_iso(tokens.get("expires_in"))
    raw["youtube_oauth"] = "1"
    conn.execute(
        "UPDATE clients SET accounts=?, updated_at=? WHERE id=?",
        (json.dumps(raw), db.now_iso(), client["id"]),
    )
    updated = dict(client)
    updated["accounts"] = json.dumps(raw)
    return updated, None
