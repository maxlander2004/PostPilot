"""Optional S3-compatible object storage (Backblaze B2) for finished videos.

Turns on only when B2_KEY_ID, B2_APP_KEY, B2_BUCKET and B2_ENDPOINT are set.
When any is missing, PostPilot keeps the local media folder as before.

No AWS SDK is needed: uploads and signed download links use a small AWS
Signature V4 signer with httpx. Secrets are never logged or returned.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

MAX_PRESIGN_SECONDS = 604800  # 7 days, the SigV4 maximum


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def key_id() -> str:
    return _env("B2_KEY_ID")


def app_key() -> str:
    return _env("B2_APP_KEY")


def bucket() -> str:
    return _env("B2_BUCKET")


def endpoint() -> str:
    return _env("B2_ENDPOINT")


def _host() -> str:
    raw = endpoint()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    return urlparse(raw).netloc


def region() -> str:
    explicit = _env("B2_REGION")
    if explicit:
        return explicit
    parts = _host().split(".")
    if len(parts) >= 3 and parts[0] == "s3":
        return parts[1]
    return "us-east-1"


def configured() -> bool:
    return bool(key_id() and app_key() and bucket() and _host())


def _uri(key: str) -> str:
    return "/" + bucket() + "/" + quote((key or "").lstrip("/"), safe="/")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, datestamp: str, region_name: str) -> bytes:
    k = _hmac(("AWS4" + secret).encode("utf-8"), datestamp)
    k = _hmac(k, region_name)
    k = _hmac(k, "s3")
    return _hmac(k, "aws4_request")


def _amz_now() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")


def _signature(string_to_sign: str, datestamp: str) -> str:
    return hmac.new(
        _signing_key(app_key(), datestamp, region()),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def put_object(key: str, data: bytes, content_type: str = "application/octet-stream") -> bool:
    """Upload one object. Returns True on success and False on any failure."""
    if not configured() or not key:
        return False
    try:
        host = _host()
        amz_date, datestamp = _amz_now()
        payload_hash = hashlib.sha256(data).hexdigest()
        uri = _uri(key)
        headers = {
            "content-type": content_type,
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        signed_headers = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_request = (
            f"PUT\n{uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )
        scope = f"{datestamp}/{region()}/s3/aws4_request"
        string_to_sign = (
            "AWS4-HMAC-SHA256\n"
            f"{amz_date}\n{scope}\n"
            + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        )
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={key_id()}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={_signature(string_to_sign, datestamp)}"
        )
        r = httpx.put(
            f"https://{host}{uri}",
            headers={
                "Content-Type": content_type,
                "x-amz-content-sha256": payload_hash,
                "x-amz-date": amz_date,
                "Authorization": authorization,
            },
            content=data,
            timeout=120,
        )
        return r.status_code < 300
    except Exception:
        return False


def delete_object(key: str) -> bool:
    """Best-effort delete of one object (used when a post or account is deleted)."""
    if not configured() or not key:
        return False
    try:
        host = _host()
        amz_date, datestamp = _amz_now()
        uri = _uri(key)
        empty_hash = hashlib.sha256(b"").hexdigest()
        headers = {
            "host": host,
            "x-amz-content-sha256": empty_hash,
            "x-amz-date": amz_date,
        }
        signed_headers = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_request = f"DELETE\n{uri}\n\n{canonical_headers}\n{signed_headers}\n{empty_hash}"
        scope = f"{datestamp}/{region()}/s3/aws4_request"
        string_to_sign = (
            "AWS4-HMAC-SHA256\n"
            f"{amz_date}\n{scope}\n"
            + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        )
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={key_id()}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={_signature(string_to_sign, datestamp)}"
        )
        r = httpx.delete(
            f"https://{host}{uri}",
            headers={
                "x-amz-content-sha256": empty_hash,
                "x-amz-date": amz_date,
                "Authorization": authorization,
            },
            timeout=30,
        )
        return r.status_code < 300
    except Exception:
        return False


def presigned_get(key: str, expires: int = MAX_PRESIGN_SECONDS) -> str:
    """Return a signed GET URL for a private bucket, or an empty string."""
    if not configured() or not key:
        return ""
    try:
        host = _host()
        amz_date, datestamp = _amz_now()
        uri = _uri(key)
        scope = f"{datestamp}/{region()}/s3/aws4_request"
        try:
            ttl = max(60, min(int(expires), MAX_PRESIGN_SECONDS))
        except (TypeError, ValueError):
            ttl = MAX_PRESIGN_SECONDS
        params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{key_id()}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(ttl),
            "X-Amz-SignedHeaders": "host",
        }
        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(params[k], safe='-_.~')}" for k in sorted(params)
        )
        canonical_request = (
            f"GET\n{uri}\n{canonical_query}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = (
            "AWS4-HMAC-SHA256\n"
            f"{amz_date}\n{scope}\n"
            + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        )
        sig = _signature(string_to_sign, datestamp)
        return f"https://{host}{uri}?{canonical_query}&X-Amz-Signature={sig}"
    except Exception:
        return ""


def upload_post_media(run_id: str, media_path: Path | None, thumb_path: Path | None) -> dict:
    """Upload a finished video and thumbnail. Returns the object keys that worked."""
    out: dict = {}
    if not configured():
        return out
    if media_path and Path(media_path).exists():
        key = f"media/post_{run_id}.mp4"
        try:
            if put_object(key, Path(media_path).read_bytes(), "video/mp4"):
                out["media_object_key"] = key
        except OSError:
            pass
    if thumb_path and Path(thumb_path).exists():
        key = f"thumbs/post_{run_id}.jpg"
        try:
            if put_object(key, Path(thumb_path).read_bytes(), "image/jpeg"):
                out["thumb_object_key"] = key
        except OSError:
            pass
    return out


def download_object(key: str, out_path: Path) -> bool:
    """Download an object to a local file (used when the local disk lost the file)."""
    url = presigned_get(key)
    if not url:
        return False
    try:
        with httpx.stream("GET", url, timeout=120, follow_redirects=True) as r:
            if r.status_code >= 300:
                return False
            with open(out_path, "wb") as fh:
                for chunk in r.iter_bytes():
                    if chunk:
                        fh.write(chunk)
        return Path(out_path).stat().st_size > 0
    except Exception:
        try:
            Path(out_path).unlink(missing_ok=True)
        except OSError:
            pass
        return False
