"""Per-platform posting adapters.

Each adapter checks the credentials it needs. If they are missing, the post is
NOT failed: it goes to the "Ready to post" tray with a download link and
copy-ready captions. Nothing here is called in the build tests.
"""
import json
import os
import secrets
import time
from pathlib import Path

import httpx

import crypto
import db
import storage
import youtube_oauth

UA = {"User-Agent": "PostPilot/1.0"}
TOKEN_SETTING_KEYS = {"youtube_access_token", "instagram_access_token", "tiktok_access_token"}


def _accounts(client: dict) -> dict:
    try:
        data = json.loads(client.get("accounts") or "{}")
        return crypto.decrypt_accounts(data) if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _copy(post: dict) -> dict:
    try:
        data = json.loads(post.get("copy_json") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def platform_copy(post: dict, platform: str) -> dict:
    """Return caption/description/hashtags for a platform from the post."""
    copies = _copy(post).get("platforms") or {}
    pc = copies.get(platform) or {}
    caption = pc.get("caption") or post.get("caption") or post.get("title") or ""
    description = pc.get("description") or post.get("description") or caption
    hashtags = pc.get("hashtags") or post.get("hashtags") or ""
    title = pc.get("title") or post.get("title") or ""
    return {"title": title, "caption": caption, "description": description, "hashtags": hashtags}


def cred(accounts: dict, settings: dict, account_key: str, setting_key: str | None = None) -> str:
    value = str(accounts.get(account_key) or "").strip()
    if value:
        return value
    return (settings.get(setting_key or account_key) or "").strip()


def _tray(note: str) -> dict:
    return {"ok": False, "tray": True, "post_id": None, "error": note}


def _fail(msg: str) -> dict:
    return {"ok": False, "tray": False, "post_id": None, "error": msg[:500]}


def _ok(pid: str) -> dict:
    return {"ok": True, "tray": False, "post_id": pid, "error": None}


class YouTubeAdapter:
    name = "youtube"
    label = "YouTube"

    def publish(self, post: dict, client: dict, settings: dict, media_path: Path, public_url: str) -> dict:
        accounts = _accounts(client)
        token = cred(accounts, settings, "youtube_access_token")
        if not token:
            return _tray("YouTube is not connected. Add a YouTube access token in the client or Settings.")
        meta = platform_copy(post, "youtube")
        title = (meta["title"] or post.get("title") or "PostPilot video")[:100]
        desc = (meta["description"] + "\n\n" + meta["hashtags"]).strip()[:4900]
        tags = [t.lstrip("#") for t in meta["hashtags"].split() if t.startswith("#")][:15]
        try:
            r = httpx.post(
                "https://www.googleapis.com/upload/youtube/v3/videos",
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "snippet": {"title": title, "description": desc, "tags": tags, "categoryId": "22"},
                    "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
                },
                timeout=30,
            )
            if r.status_code >= 300:
                return _fail(f"YouTube init failed ({r.status_code}): {r.text[:300]}")
            upload_url = r.headers.get("Location")
            if not upload_url:
                return _fail("YouTube did not return an upload URL.")
            data = media_path.read_bytes()
            r2 = httpx.put(
                upload_url,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4",
                         "Content-Length": str(len(data))},
                content=data, timeout=300,
            )
            if r2.status_code >= 300:
                return _fail(f"YouTube upload failed ({r2.status_code}): {r2.text[:300]}")
            return _ok((r2.json() or {}).get("id") or "")
        except Exception as exc:
            return _fail(f"YouTube error: {type(exc).__name__}: {exc}")

    def fetch_stats(self, post: dict, client: dict, settings: dict) -> dict | None:
        key = (settings.get("youtube_api_key") or "").strip()
        if not key or not post.get("platform_post_id"):
            return None
        try:
            r = httpx.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "statistics", "id": post["platform_post_id"], "key": key},
                timeout=15,
            )
            items = (r.json().get("items") or []) if r.status_code < 300 else []
            if not items:
                return None
            st = items[0].get("statistics") or {}
            return {
                "views": int(st.get("viewCount") or 0),
                "likes": int(st.get("likeCount") or 0),
                "comments": int(st.get("commentCount") or 0),
            }
        except Exception:
            return None


class InstagramAdapter:
    name = "instagram"
    label = "Instagram"
    GRAPH = "https://graph.facebook.com/v21.0"

    def publish(self, post: dict, client: dict, settings: dict, media_path: Path, public_url: str) -> dict:
        accounts = _accounts(client)
        token = cred(accounts, settings, "instagram_access_token")
        user_id = cred(accounts, settings, "instagram_user_id")
        if not token or not user_id:
            return _tray("Instagram is not connected. Add the Instagram business account ID and access token in the client or Settings.")
        if not public_url or not public_url.startswith("https://"):
            return _tray("Instagram needs a public HTTPS video URL. Set POSTPILOT_PUBLIC_URL to your public domain.")
        meta = platform_copy(post, "instagram")
        caption = (meta["caption"] + "\n\n" + meta["hashtags"]).strip()[:2200]
        video_url = f"{public_url.rstrip('/')}/media/{post['media_file']}"
        try:
            r = httpx.post(
                f"{self.GRAPH}/{user_id}/media",
                data={"media_type": "REELS", "video_url": video_url, "caption": caption, "access_token": token},
                timeout=60,
            )
            if r.status_code >= 300:
                return _fail(f"Instagram container failed ({r.status_code}): {r.text[:300]}")
            creation_id = (r.json() or {}).get("id")
            if not creation_id:
                return _fail("Instagram did not return a creation ID.")
            for _ in range(20):
                s = httpx.get(f"{self.GRAPH}/{creation_id}", params={"fields": "status_code", "access_token": token}, timeout=20)
                code = ((s.json() or {}).get("status_code") or "") if s.status_code < 300 else ""
                if code == "FINISHED":
                    break
                if code == "ERROR":
                    return _fail("Instagram could not process the video.")
                time.sleep(4)
            p = httpx.post(
                f"{self.GRAPH}/{user_id}/media_publish",
                data={"creation_id": creation_id, "access_token": token},
                timeout=60,
            )
            if p.status_code >= 300:
                return _fail(f"Instagram publish failed ({p.status_code}): {p.text[:300]}")
            return _ok((p.json() or {}).get("id") or "")
        except Exception as exc:
            return _fail(f"Instagram error: {type(exc).__name__}: {exc}")

    def fetch_stats(self, post: dict, client: dict, settings: dict) -> dict | None:
        accounts = _accounts(client)
        token = cred(accounts, settings, "instagram_access_token")
        pid = post.get("platform_post_id")
        if not token or not pid:
            return None
        try:
            r = httpx.get(f"{self.GRAPH}/{pid}", params={"fields": "like_count,comments_count", "access_token": token}, timeout=15)
            if r.status_code >= 300:
                return None
            d = r.json()
            stats = {"views": 0, "likes": int(d.get("like_count") or 0), "comments": int(d.get("comments_count") or 0)}
            ins = httpx.get(f"{self.GRAPH}/{pid}/insights", params={"metric": "views", "access_token": token}, timeout=15)
            if ins.status_code < 300:
                data = (ins.json().get("data") or [])
                if data:
                    stats["views"] = int((data[0].get("values") or [{}])[0].get("value") or 0)
            return stats
        except Exception:
            return None


class TikTokAdapter:
    name = "tiktok"
    label = "TikTok"
    API = "https://open.tiktokapis.com/v2"

    def publish(self, post: dict, client: dict, settings: dict, media_path: Path, public_url: str) -> dict:
        accounts = _accounts(client)
        token = cred(accounts, settings, "tiktok_access_token")
        if not token:
            return _tray("TikTok is not connected. Add a TikTok access token in the client or Settings.")
        meta = platform_copy(post, "tiktok")
        title = (meta["caption"] + " " + meta["hashtags"]).strip()[:2200]
        try:
            size = media_path.stat().st_size
            r = httpx.post(
                f"{self.API}/post/publish/video/init/",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={
                    "post_info": {"title": title, "privacy_level": "PUBLIC_TO_EVERYONE",
                                  "disable_comment": False, "disable_duet": False, "disable_stitch": False},
                    "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size,
                                    "total_chunk_count": 1},
                },
                timeout=30,
            )
            data = r.json() if r.content else {}
            if r.status_code >= 300 or (data.get("error") or {}).get("code") not in (None, "ok"):
                return _fail(f"TikTok init failed ({r.status_code}): {r.text[:300]}")
            d = data.get("data") or {}
            upload_url, publish_id = d.get("upload_url"), d.get("publish_id")
            if not upload_url:
                return _fail("TikTok did not return an upload URL.")
            body = media_path.read_bytes()
            up = httpx.put(
                upload_url,
                headers={"Content-Type": "video/mp4", "Content-Range": f"bytes 0-{size - 1}/{size}",
                         "Content-Length": str(size)},
                content=body, timeout=300,
            )
            if up.status_code >= 300:
                return _fail(f"TikTok upload failed ({up.status_code}): {up.text[:300]}")
            return _ok(publish_id or "")
        except Exception as exc:
            return _fail(f"TikTok error: {type(exc).__name__}: {exc}")

    def fetch_stats(self, post: dict, client: dict, settings: dict) -> dict | None:
        accounts = _accounts(client)
        token = cred(accounts, settings, "tiktok_access_token")
        open_id = cred(accounts, settings, "tiktok_open_id")
        pid = post.get("platform_post_id")
        if not token or not open_id or not pid:
            return None
        try:
            r = httpx.post(
                f"{self.API}/video/list/?fields=id,view_count,like_count,comment_count",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"max_count": 20}, timeout=15,
            )
            if r.status_code >= 300:
                return None
            for v in ((r.json().get("data") or {}).get("videos") or []):
                if str(v.get("id")) == str(pid):
                    return {"views": int(v.get("view_count") or 0), "likes": int(v.get("like_count") or 0),
                            "comments": int(v.get("comment_count") or 0)}
            return None
        except Exception:
            return None


ADAPTERS: dict[str, object] = {
    "youtube": YouTubeAdapter(),
    "instagram": InstagramAdapter(),
    "tiktok": TikTokAdapter(),
}

SETTING_KEYS = [
    "youtube_api_key", "youtube_access_token", "instagram_access_token", "instagram_user_id",
    "tiktok_access_token", "tiktok_open_id", "meta_app_id", "tiktok_client_key",
]


def load_settings(conn, user: dict | None = None) -> dict:
    """Server-wide credentials. Token settings are only loaded for the owner.

    A normal user can still add tokens per client in the client editor, but
    the owner's server-wide social tokens are never used for their accounts.
    """
    is_owner = bool(user and user.get("is_owner"))
    settings = {}
    for key in SETTING_KEYS:
        if key in TOKEN_SETTING_KEYS and not is_owner:
            settings[key] = ""
        else:
            settings[key] = db.get_secret(key, conn)
    return settings


def public_url() -> str:
    return (os.environ.get("POSTPILOT_PUBLIC_URL") or "").strip().rstrip("/")


def connection_status(client: dict, settings: dict) -> dict:
    accounts = _accounts(client)
    return {
        "youtube": {"connected": bool(cred(accounts, settings, "youtube_access_token") or accounts.get("youtube_refresh_token")),
                    "oauth": bool(accounts.get("youtube_refresh_token")),
                    "connectable": youtube_oauth.configured(),
                    "needs": "YouTube access token"},
        "instagram": {"connected": bool(cred(accounts, settings, "instagram_access_token") and cred(accounts, settings, "instagram_user_id")),
                      "needs": "Instagram business account ID + access token"},
        "tiktok": {"connected": bool(cred(accounts, settings, "tiktok_access_token")),
                   "needs": "TikTok access token"},
    }


def publish(conn, post: dict, client: dict, user: dict | None = None) -> dict:
    platform = (post.get("platform") or "").lower()
    adapter = ADAPTERS.get(platform)
    if adapter is None:
        return _tray("Choose a platform before publishing. The post is in the tray.")
    if not post.get("media_file"):
        return _fail("This post has no video file yet. Make a video first.")
    if platform == "youtube":
        # Refresh the Google access token before each upload when signed in.
        client, refresh_error = youtube_oauth.refresh_client_token(conn, client)
        if refresh_error:
            return _fail(refresh_error)
    media_path = db.MEDIA_DIR / post["media_file"]
    temp_download: Path | None = None
    if not media_path.exists() and post.get("media_object_key") and storage.configured():
        temp_download = db.WORK_DIR / f"dl_{secrets.token_hex(4)}.mp4"
        if storage.download_object(post["media_object_key"], temp_download):
            media_path = temp_download
        else:
            temp_download = None
    if not media_path.exists():
        return _fail("The video file is missing on the server. Make the video again.")
    settings = load_settings(conn, user)
    try:
        return adapter.publish(post, client, settings, media_path, public_url())  # type: ignore[attr-defined]
    finally:
        if temp_download is not None:
            try:
                temp_download.unlink(missing_ok=True)
            except OSError:
                pass


def refresh_stats(conn, posts: list[dict], client: dict, user: dict | None = None) -> int:
    settings = load_settings(conn, user)
    updated = 0
    for post in posts:
        adapter = ADAPTERS.get((post.get("platform") or "").lower())
        if adapter is None or post.get("status") != "published":
            continue
        stats = adapter.fetch_stats(post, client, settings)  # type: ignore[attr-defined]
        if stats is not None:
            conn.execute("UPDATE posts SET stats=? WHERE id=?", (json.dumps(stats), post["id"]))
            updated += 1
    return updated
