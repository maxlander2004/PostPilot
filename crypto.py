"""Encrypt social platform tokens at rest with a Fernet key.

Key comes from the TOKEN_ENCRYPTION_KEY environment variable. Generate one with:

    python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Stored values use the prefix "enc:v1:". Plaintext values from before this
change are still read, and are encrypted once by migrate_plaintext_tokens().
"""
import json
import os

from cryptography.fernet import Fernet

PREFIX = "enc:v1:"
TOKEN_ACCOUNT_KEYS = {
    "youtube_access_token", "youtube_refresh_token", "instagram_access_token", "tiktok_access_token",
}
TOKEN_SETTING_KEYS = set(TOKEN_ACCOUNT_KEYS)


class CryptoError(RuntimeError):
    pass


def _fernet():
    raw = (os.environ.get("TOKEN_ENCRYPTION_KEY") or "").strip()
    if not raw:
        return None
    try:
        return Fernet(raw.encode("ascii"))
    except Exception:
        raise CryptoError("TOKEN_ENCRYPTION_KEY is not a valid Fernet key.")


def key_configured() -> bool:
    try:
        return _fernet() is not None
    except CryptoError:
        return False


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value: str) -> str:
    if not value:
        return ""
    if is_encrypted(value):
        return value
    f = _fernet()
    if f is None:
        raise CryptoError("Token encryption is not set up. Set TOKEN_ENCRYPTION_KEY on the server.")
    return PREFIX + f.encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: str) -> str:
    if not value:
        return ""
    if not is_encrypted(value):
        return value  # legacy plaintext or a value from an environment variable
    try:
        f = _fernet()
    except CryptoError:
        return ""
    if f is None:
        return ""
    try:
        return f.decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def encrypt_accounts(accounts: dict) -> dict:
    out = {}
    for k, v in (accounts or {}).items():
        s = str(v or "")
        if k in TOKEN_ACCOUNT_KEYS and s and not s.startswith("\u2022"):
            s = encrypt(s)
        out[k] = s
    return out


def decrypt_accounts(accounts: dict) -> dict:
    out = {}
    for k, v in (accounts or {}).items():
        s = str(v or "")
        if k in TOKEN_ACCOUNT_KEYS and s:
            s = decrypt(s)
        out[k] = s
    return out


def migrate_plaintext_tokens(conn) -> int:
    """Encrypt any plaintext social tokens in app_settings and clients.accounts.

    Safe to run more than once: already-encrypted values are skipped.
    Returns the number of rows changed. Raises CryptoError if the key is bad.
    """
    if _fernet() is None:
        return 0
    changed = 0
    for row in conn.execute("SELECT key, value FROM app_settings").fetchall():
        key = row["key"]
        value = row["value"] or ""
        if key in TOKEN_SETTING_KEYS and value and not is_encrypted(value):
            conn.execute("UPDATE app_settings SET value=? WHERE key=?", (encrypt(value), key))
            changed += 1
    for row in conn.execute("SELECT id, accounts FROM clients").fetchall():
        try:
            accounts = json.loads(row["accounts"] or "{}")
        except ValueError:
            continue
        if not isinstance(accounts, dict):
            continue
        dirty = False
        for k in list(accounts):
            value = str(accounts.get(k) or "")
            if k in TOKEN_ACCOUNT_KEYS and value and not is_encrypted(value):
                accounts[k] = encrypt(value)
                dirty = True
        if dirty:
            conn.execute("UPDATE clients SET accounts=? WHERE id=?", (json.dumps(accounts), row["id"]))
            changed += 1
    return changed
