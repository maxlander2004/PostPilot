"""PostPilot database helpers: SQLite (default) or Postgres via DATABASE_URL,
schema, connections and server-side settings.

SQLite is used when DATABASE_URL is empty. When DATABASE_URL is set (for example
a free Neon Postgres URL), the same SQL runs on Postgres through a small
adapter: `?` placeholders become `%s`, rows come back as dicts, and the schema
is created with Postgres types.
"""
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import crypto

BASE_DIR = Path(__file__).resolve().parent


def load_dotenv() -> None:
    """Read .env before any module reads env vars (db is imported first)."""
    path = BASE_DIR / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv()

# DATA_DIR is the main name. POSTPILOT_DATA_DIR is kept as an alias.
DATA_DIR = Path(
    os.environ.get("DATA_DIR") or os.environ.get("POSTPILOT_DATA_DIR") or str(BASE_DIR / "data")
)
MEDIA_DIR = DATA_DIR / "media"
THUMB_DIR = DATA_DIR / "thumbs"
UPLOAD_DIR = DATA_DIR / "uploads"
WORK_DIR = DATA_DIR / "work"
DB_PATH = Path(os.environ.get("POSTPILOT_DB", str(DATA_DIR / "postpilot.db")))

# Env var that overrides each stored setting. Env always wins over the settings page.
ENV_MAP = {
    "paystack_secret_key": "PAYSTACK_SECRET_KEY",
    "paystack_public_key": "PAYSTACK_PUBLIC_KEY",
    "paystack_plan_creator": "PAYSTACK_PLAN_CREATOR",
    "paystack_plan_business": "PAYSTACK_PLAN_BUSINESS",
    "paystack_plan_ngn": "PAYSTACK_PLAN_NGN",
    "paystack_plan_usd": "PAYSTACK_PLAN_USD",
    "price_ngn": "PRICE_NGN",
    "price_usd": "PRICE_USD",
    "ai_api_key": "AI_API_KEY",
    "ai_base_url": "AI_BASE_URL",
    "ai_model": "AI_MODEL",
    "groq_api_key": "GROQ_API_KEY",
    "pexels_api_key": "PEXELS_API_KEY",
    "youtube_api_key": "YOUTUBE_API_KEY",
    "youtube_client_id": "YOUTUBE_CLIENT_ID",
    "youtube_client_secret": "YOUTUBE_CLIENT_SECRET",
    "youtube_access_token": "YOUTUBE_ACCESS_TOKEN",
    "google_client_id": "GOOGLE_CLIENT_ID",
    "google_client_secret": "GOOGLE_CLIENT_SECRET",
    "meta_app_id": "META_APP_ID",
    "meta_app_secret": "META_APP_SECRET",
    "instagram_access_token": "INSTAGRAM_ACCESS_TOKEN",
    "instagram_user_id": "INSTAGRAM_USER_ID",
    "tiktok_client_key": "TIKTOK_CLIENT_KEY",
    "tiktok_client_secret": "TIKTOK_CLIENT_SECRET",
    "tiktok_access_token": "TIKTOK_ACCESS_TOKEN",
    "tiktok_open_id": "TIKTOK_OPEN_ID",
    "paddle_api_key": "PADDLE_API_KEY",
    "paddle_webhook_secret": "PADDLE_WEBHOOK_SECRET",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    plan TEXT NOT NULL DEFAULT 'locked',
    plan_tier TEXT NOT NULL DEFAULT 'free',
    is_owner INTEGER NOT NULL DEFAULT 0,
    unlimited INTEGER NOT NULL DEFAULT 0,
    plan_expires_at TEXT,
    currency TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    business_desc TEXT NOT NULL DEFAULT '',
    niche TEXT NOT NULL DEFAULT '',
    style TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Africa/Lagos',
    country TEXT NOT NULL DEFAULT 'NG',
    posting_times TEXT NOT NULL DEFAULT '09:00,18:00',
    platforms TEXT NOT NULL DEFAULT '["tiktok","instagram","youtube"]',
    accounts TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    client_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT 'tiktok',
    caption TEXT NOT NULL DEFAULT '',
    hashtags TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    copy_json TEXT NOT NULL DEFAULT '{}',
    trend TEXT NOT NULL DEFAULT '',
    media_file TEXT,
    thumb_file TEXT,
    duration REAL,
    bpm INTEGER,
    music TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    scheduled_at TEXT,
    published_at TEXT,
    platform_post_id TEXT,
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    claimed_at TEXT,
    media_object_key TEXT,
    thumb_object_key TEXT,
    approval_token TEXT,
    approval_status TEXT NOT NULL DEFAULT '',
    approval_note TEXT NOT NULL DEFAULT '',
    approval_decided_at TEXT,
    approval_revoked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    provider TEXT NOT NULL,
    reference TEXT UNIQUE,
    currency TEXT,
    amount REAL,
    status TEXT NOT NULL,
    plan TEXT,
    raw TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trend_cache (
    key TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rate_limits (
    key TEXT PRIMARY KEY,
    count INTEGER NOT NULL,
    reset_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_usage (
    user_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, month)
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    client_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS video_usage (
    user_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, month)
);
CREATE INDEX IF NOT EXISTS idx_posts_approval_token ON posts(approval_token);
CREATE INDEX IF NOT EXISTS idx_clients_user ON clients(user_id);
CREATE INDEX IF NOT EXISTS idx_posts_client ON posts(client_id);
CREATE INDEX IF NOT EXISTS idx_posts_user ON posts(user_id);
"""

# Same tables for Postgres: auto-increment ids and 8-byte floats.
PG_SCHEMA = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY").replace(
    " REAL", " DOUBLE PRECISION"
)


def database_url() -> str:
    """Postgres URL. Empty means SQLite."""
    return (os.environ.get("DATABASE_URL") or "").strip()


def use_postgres() -> bool:
    return bool(database_url())


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_dirs() -> None:
    for d in (DATA_DIR, MEDIA_DIR, THUMB_DIR, UPLOAD_DIR, WORK_DIR):
        d.mkdir(parents=True, exist_ok=True)


class PgConnection:
    """Small adapter so existing sqlite-style SQL and calls work on Postgres.

    - `?` placeholders are sent as `%s`.
    - Rows are dicts (column name -> value), like sqlite3.Row with string keys.
    - execute() returns a cursor with fetchone/fetchall/rowcount.
    """

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql: str, params=()):
        from psycopg.rows import dict_row

        cur = self._raw.cursor(row_factory=dict_row)
        cur.execute(sql.replace("?", "%s"), params if params else None)
        return cur

    def executescript(self, script: str) -> None:
        for stmt in _split_sql(script):
            self.execute(stmt)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()


def _split_sql(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


def connect():
    if use_postgres():
        import psycopg

        return PgConnection(psycopg.connect(database_url(), connect_timeout=15))
    ensure_dirs()
    # check_same_thread=False: publish/stats helpers run in a worker thread with the request's
    # connection. Access is still one call at a time (awaited before the request continues).
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def dbc():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after the first release. Existing databases get them once.
POST_EXTRA_COLUMNS = (
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("next_attempt_at", "TEXT"),
    ("claimed_at", "TEXT"),
    ("media_object_key", "TEXT"),
    ("thumb_object_key", "TEXT"),
    ("approval_token", "TEXT"),
    ("approval_status", "TEXT NOT NULL DEFAULT ''"),
    ("approval_note", "TEXT NOT NULL DEFAULT ''"),
    ("approval_decided_at", "TEXT"),
    ("approval_revoked", "INTEGER NOT NULL DEFAULT 0"),
)
USER_EXTRA_COLUMNS = (
    ("plan_tier", "TEXT NOT NULL DEFAULT 'free'"),
)


def _table_columns(conn, table: str) -> set[str]:
    if use_postgres():
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name=?", (table,)
        ).fetchall()
        return {r["column_name"] for r in rows}
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_columns(conn) -> None:
    for table, extra in (("posts", POST_EXTRA_COLUMNS), ("users", USER_EXTRA_COLUMNS)):
        existing = _table_columns(conn, table)
        for name, ddl in extra:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    if use_postgres():
        with dbc() as conn:
            conn.executescript(PG_SCHEMA)
            _ensure_columns(conn)
        print("[PostPilot] Database backend: postgres", flush=True)
    else:
        with dbc() as conn:
            conn.executescript(SCHEMA)
            _ensure_columns(conn)
        print("[PostPilot] Database backend: sqlite", flush=True)


# ---------------------------------------------------------------- settings

def get_secret(key: str, conn=None) -> str:
    """Return a server-side setting. Environment variables win over the DB.

    The env var is read first, so it works even before the database is touched
    and on a fresh database with empty app_settings.
    """
    env_name = ENV_MAP.get(key, key.upper())
    env_val = (os.environ.get(env_name) or "").strip()
    if env_val:
        return env_val
    own = conn is None
    if own:
        conn = connect()
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        value = (row["value"] or "").strip() if row else ""
    finally:
        if own:
            conn.close()
    if key in crypto.TOKEN_SETTING_KEYS and value:
        value = crypto.decrypt(value)
    return value


def setting_source(key: str, conn) -> str:
    env_name = ENV_MAP.get(key, key.upper())
    if (os.environ.get(env_name) or "").strip():
        return "env"
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return "db" if row and (row["value"] or "").strip() else ""


def set_setting(conn, key: str, value: str) -> None:
    if value and key in crypto.TOKEN_SETTING_KEYS:
        value = crypto.encrypt(value)  # raises CryptoError when no key is set
    if value:
        conn.execute(
            "INSERT INTO app_settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    else:
        conn.execute("DELETE FROM app_settings WHERE key=?", (key,))


def rate_limit(conn, key: str, limit: int, window_seconds: int) -> int:
    """Count one attempt for key. Return 0 when allowed, else seconds to wait."""
    now = time.time()
    row = conn.execute("SELECT count, reset_at FROM rate_limits WHERE key=?", (key,)).fetchone()
    if not row or float(row["reset_at"] or 0) <= now:
        conn.execute(
            "INSERT INTO rate_limits(key, count, reset_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET count=excluded.count, reset_at=excluded.reset_at",
            (key, 1, now + window_seconds),
        )
        return 0
    if int(row["count"] or 0) >= limit:
        return max(1, int(float(row["reset_at"]) - now) + 1)
    conn.execute("UPDATE rate_limits SET count=count+1 WHERE key=?", (key,))
    return 0


def rate_clear(conn, key: str) -> None:
    conn.execute("DELETE FROM rate_limits WHERE key=?", (key,))


def get_master_code(conn) -> str:
    """Owner backup code. Env MASTER_CODE wins. Else stored, else generated once."""
    env_val = (os.environ.get("MASTER_CODE") or "").strip()
    if env_val:
        return env_val
    row = conn.execute("SELECT value FROM app_settings WHERE key='master_code'").fetchone()
    if row and row["value"]:
        return row["value"]
    code = "PP-" + secrets.token_hex(4).upper()
    set_setting(conn, "master_code", code)
    try:
        ensure_dirs()
        (DATA_DIR / "master_code.txt").write_text(code + "\n", encoding="utf-8")
    except OSError:
        pass
    return code
