"""Phase 3 automation tests: YouTube sign-in, cron auto publish with retries,
Backblaze B2 object storage and optional browser render worker.

Run with pytest on SQLite (default) and Postgres (DATABASE_URL).
"""
import hashlib
import json
import os
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import browser_render
import crypto
import db
import main
import maker
import publish_jobs
import social
import storage
import youtube_oauth
from conftest import SESSION_KEY, make_owner, signup

ENV_NAMES = (
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "CRON_SECRET", "B2_KEY_ID", "B2_APP_KEY",
    "B2_BUCKET", "B2_ENDPOINT", "B2_REGION", "BROWSER_RENDER_URL", "POSTPILOT_PUBLIC_URL",
)


def uid(prefix="p3"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.test"


@pytest.fixture(autouse=True)
def clean_phase3_state(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    with db.dbc() as conn:
        conn.execute("DELETE FROM posts")
        conn.execute("DELETE FROM oauth_states")
    yield


def setup_client(api, monkeypatch, prefix="c"):
    owner = make_owner(api, monkeypatch, uid(prefix))
    r = api.post("/api/clients", json={"name": "Client " + prefix, "platforms": ["youtube"]})
    assert r.status_code == 201, r.text
    return owner, r.json()["client"]


def make_post(user_id, client_id, status="scheduled", scheduled_at="2000-01-01T00:00:00Z",
              media_file="cron_test.mp4"):
    with db.dbc() as conn:
        row = conn.execute(
            "INSERT INTO posts(user_id, client_id, title, platform, caption, hashtags, description, "
            "copy_json, trend, media_file, status, scheduled_at, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *",
            (user_id, client_id, "Cron post", "youtube", "Cap", "", "Desc", "{}", "", media_file,
             status, scheduled_at, db.now_iso()),
        ).fetchone()
        return dict(row)


def post_row(post_id):
    with db.dbc() as conn:
        return dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())


# ------------------------------------------------------------ YouTube sign-in

def test_youtube_signin_hidden_without_google_env(api, monkeypatch):
    assert youtube_oauth.configured() is False
    assert api.get("/api/meta").json()["youtube_oauth"] is False
    owner, c = setup_client(api, monkeypatch, "ytoff")
    r = api.get(f"/api/oauth/youtube/start?client_id={c['id']}", follow_redirects=False)
    assert r.status_code == 404
    got = api.get(f"/api/clients/{c['id']}").json()["client"]
    assert got["connections"]["youtube"]["connectable"] is False

    # With Google env but no encryption key the feature stays off.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)
    assert youtube_oauth.configured() is False
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", SESSION_KEY)
    assert youtube_oauth.configured() is True
    assert api.get("/api/meta").json()["youtube_oauth"] is True


def test_youtube_oauth_flow_refresh_and_disconnect(api, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("POSTPILOT_PUBLIC_URL", "https://postpilot.example.test")
    owner, c = setup_client(api, monkeypatch, "yton")
    cid = c["id"]

    # Start redirects to Google with the right params and a state token.
    r = api.get(f"/api/oauth/youtube/start?client_id={cid}", follow_redirects=False)
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    q = parse_qs(urlparse(loc).query)
    assert q["client_id"] == ["test-client-id.apps.googleusercontent.com"]
    assert q["redirect_uri"] == ["https://postpilot.example.test/api/oauth/youtube/callback"]
    assert q["response_type"] == ["code"]
    assert q["access_type"] == ["offline"]
    assert "https://www.googleapis.com/auth/youtube.upload" in q["scope"][0]
    state = q["state"][0]
    assert len(state) > 20

    # Bad state is refused before any token exchange.
    called = {}

    def fake_exchange(code, redirect):
        called["code"] = code
        called["redirect"] = redirect
        return {"access_token": "ya29.test-access", "refresh_token": "1//test-refresh-token", "expires_in": 3600}

    monkeypatch.setattr(youtube_oauth, "exchange_code", fake_exchange)
    r = api.get("/api/oauth/youtube/callback", params={"code": "abc", "state": "wrong-state"},
                follow_redirects=False)
    assert r.status_code == 400
    assert "code" not in called

    # Good callback stores the tokens and redirects back to the app.
    r = api.get("/api/oauth/youtube/callback", params={"code": "good-code", "state": state},
                follow_redirects=False)
    assert r.status_code == 302, r.text
    assert r.headers["location"] == f"/app?youtube=connected#/client/{cid}/trends"
    assert called["code"] == "good-code"
    assert called["redirect"] == "https://postpilot.example.test/api/oauth/youtube/callback"

    # The state token works only once.
    r = api.get("/api/oauth/youtube/callback", params={"code": "good-code", "state": state},
                follow_redirects=False)
    assert r.status_code == 400

    # Tokens are encrypted at rest and the refresh token is not sent to the browser.
    with db.dbc() as conn:
        raw = conn.execute("SELECT accounts FROM clients WHERE id=?", (cid,)).fetchone()["accounts"]
    assert "1//test-refresh-token" not in raw
    assert "ya29.test-access" not in raw
    stored = json.loads(raw)
    assert stored["youtube_refresh_token"].startswith("enc:v1:")
    assert stored["youtube_access_token"].startswith("enc:v1:")
    assert crypto.decrypt(stored["youtube_refresh_token"]) == "1//test-refresh-token"

    got = api.get(f"/api/clients/{cid}").json()["client"]
    assert "youtube_refresh_token" not in got["accounts"]
    assert got["connections"]["youtube"]["connected"] is True
    assert got["connections"]["youtube"]["oauth"] is True
    assert got["connections"]["youtube"]["connectable"] is True

    # Refreshing before an upload uses the stored refresh token and new access token.
    refreshed = {}

    def fake_refresh(refresh_token):
        refreshed["rt"] = refresh_token
        return {"access_token": "ya29.fresh-token", "refresh_token": refresh_token, "expires_in": 3600}

    monkeypatch.setattr(youtube_oauth, "refresh_access_token", fake_refresh)
    seen = {}

    def fake_adapter_publish(post, client, settings, media_path, public_url):
        seen["token"] = social._accounts(client).get("youtube_access_token")
        return {"ok": True, "tray": False, "post_id": "vid-123", "error": None}

    monkeypatch.setattr(social.ADAPTERS["youtube"], "publish", fake_adapter_publish)
    media = db.MEDIA_DIR / "yt_oauth_test.mp4"
    media.write_bytes(b"fake")
    try:
        with db.dbc() as conn:
            c_row = dict(conn.execute("SELECT * FROM clients WHERE id=?", (cid,)).fetchone())
            res = social.publish(conn, {"id": 0, "platform": "youtube", "title": "T", "caption": "C",
                                        "hashtags": "", "description": "", "copy_json": "{}",
                                        "media_file": media.name}, c_row, owner)
            raw_after = conn.execute("SELECT accounts FROM clients WHERE id=?", (cid,)).fetchone()["accounts"]
    finally:
        media.unlink(missing_ok=True)
    assert res["ok"] is True
    assert refreshed["rt"] == "1//test-refresh-token"
    assert seen["token"] == "ya29.fresh-token"
    assert "ya29.fresh-token" not in raw_after
    assert crypto.decrypt(json.loads(raw_after)["youtube_access_token"]) == "ya29.fresh-token"

    # Another account cannot start or disconnect this client's YouTube.
    other = TestClient(main.app)
    make_owner(other, monkeypatch, uid("ytother"))
    assert other.get(f"/api/oauth/youtube/start?client_id={cid}", follow_redirects=False).status_code == 404
    assert other.post("/api/oauth/youtube/disconnect", json={"client_id": cid}).status_code == 404

    # Disconnect removes the stored YouTube tokens.
    r = api.post("/api/oauth/youtube/disconnect", json={"client_id": cid})
    assert r.status_code == 200, r.text
    body = r.json()["client"]
    assert body["connections"]["youtube"]["connected"] is False
    assert body["connections"]["youtube"]["oauth"] is False
    with db.dbc() as conn:
        raw = conn.execute("SELECT accounts FROM clients WHERE id=?", (cid,)).fetchone()["accounts"]
    stored = json.loads(raw)
    assert "youtube_refresh_token" not in stored
    assert "youtube_access_token" not in stored


def test_youtube_callback_rejects_unconfigured(api):
    r = api.get("/api/oauth/youtube/callback", params={"code": "x", "state": "y"}, follow_redirects=False)
    assert r.status_code == 404


# ------------------------------------------------------------ cron auto publish

CRON_AUTH = {"Authorization": "Bearer cron-secret-abc-123"}


def test_cron_requires_secret_and_never_leaks_it(api, monkeypatch):
    owner, c = setup_client(api, monkeypatch, "cr1")
    p = make_post(owner["id"], c["id"])

    # No CRON_SECRET: endpoint is off.
    r = api.post("/api/cron/publish")
    assert r.status_code == 503
    monkeypatch.setenv("CRON_SECRET", "cron-secret-abc-123")
    assert api.get("/api/meta").json()["cron_configured"] is True

    # Missing or wrong secret is refused and does not change the post.
    assert api.post("/api/cron/publish").status_code == 401
    assert api.post("/api/cron/publish", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert api.post("/api/cron/publish", headers={"X-Cron-Secret": "wrong"}).status_code == 401
    assert post_row(p["id"])["status"] == "scheduled"

    calls = []

    def fake_publish(conn, post, client, user):
        calls.append(post["id"])
        return {"ok": True, "tray": False, "post_id": "vid-1", "error": None}

    monkeypatch.setattr(social, "publish", fake_publish)
    r = api.post("/api/cron/publish", headers=CRON_AUTH)
    assert r.status_code == 200, r.text
    assert calls == [p["id"]]
    assert "cron-secret-abc-123" not in r.text
    assert post_row(p["id"])["status"] == "published"

    # X-Cron-Secret also works.
    p2 = make_post(owner["id"], c["id"])
    r = api.post("/api/cron/publish", headers={"X-Cron-Secret": "cron-secret-abc-123"})
    assert r.status_code == 200, r.text
    assert post_row(p2["id"])["status"] == "published"


def test_cron_publishes_due_once_and_skips_future(api, monkeypatch):
    owner, c = setup_client(api, monkeypatch, "cr2")
    due1 = make_post(owner["id"], c["id"], status="scheduled")
    due2 = make_post(owner["id"], c["id"], status="due")
    future = make_post(owner["id"], c["id"], status="scheduled", scheduled_at="2099-01-01T00:00:00Z")
    monkeypatch.setenv("CRON_SECRET", "cron-secret-abc-123")
    calls = []

    def fake_publish(conn, post, client, user):
        calls.append(post["id"])
        return {"ok": True, "tray": False, "post_id": f"vid-{post['id']}", "error": None}

    monkeypatch.setattr(social, "publish", fake_publish)
    r = api.post("/api/cron/publish", headers=CRON_AUTH)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["processed"] == 2, data
    assert data["published"] == 2
    assert set(calls) == {due1["id"], due2["id"]}
    assert future["id"] not in calls
    for pid in (due1["id"], due2["id"]):
        row = post_row(pid)
        assert row["status"] == "published"
        assert row["platform_post_id"] == f"vid-{pid}"
        assert row["error"] is None
        assert row["attempts"] == 1
        assert row["published_at"]
        assert row["next_attempt_at"] is None
        assert row["claimed_at"] is None
    assert post_row(future["id"])["status"] == "scheduled"

    # Calling again (for example QStash retry) must not post again.
    first_published_at = post_row(due1["id"])["published_at"]
    r2 = api.post("/api/cron/publish", headers=CRON_AUTH)
    assert r2.status_code == 200
    assert r2.json()["processed"] == 0
    assert len(calls) == 2
    assert post_row(due1["id"])["published_at"] == first_published_at


def test_cron_retries_with_backoff_then_fails(api, monkeypatch):
    owner, c = setup_client(api, monkeypatch, "cr3")
    monkeypatch.setenv("CRON_SECRET", "cron-secret-abc-123")
    p = make_post(owner["id"], c["id"], status="due")
    tries = {"n": 0}

    def always_fail(conn, post, client, user):
        tries["n"] += 1
        return {"ok": False, "tray": False, "post_id": None, "error": f"Boom {tries['n']}"}

    monkeypatch.setattr(social, "publish", always_fail)

    r = api.post("/api/cron/publish", headers=CRON_AUTH)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["retrying"] == 1
    row = post_row(p["id"])
    assert row["status"] == "due"
    assert row["attempts"] == 1
    assert row["error"] == "Boom 1"
    assert row["next_attempt_at"] and row["next_attempt_at"] > db.now_iso()
    assert row["claimed_at"] is None

    # Before the backoff time passes, the post is skipped.
    r2 = api.post("/api/cron/publish", headers=CRON_AUTH)
    assert r2.json()["processed"] == 0
    assert tries["n"] == 1

    # Next attempts run when their wait time has passed.
    for expected in (2, 3):
        with db.dbc() as conn:
            conn.execute("UPDATE posts SET next_attempt_at='2000-01-01T00:00:00Z' WHERE id=?", (p["id"],))
        res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
        assert res["retrying"] == 1
        row = post_row(p["id"])
        assert row["attempts"] == expected
        assert row["status"] == "due"
        assert row["error"] == f"Boom {expected}"
        assert row["next_attempt_at"] > db.now_iso()

    # Final attempt marks the post failed and keeps the error.
    with db.dbc() as conn:
        conn.execute("UPDATE posts SET next_attempt_at='2000-01-01T00:00:00Z' WHERE id=?", (p["id"],))
    res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
    assert res["failed"] == 1
    row = post_row(p["id"])
    assert row["status"] == "failed"
    assert row["attempts"] == publish_jobs.MAX_ATTEMPTS
    assert row["error"] == f"Boom {publish_jobs.MAX_ATTEMPTS}"
    assert row["next_attempt_at"] is None
    assert row["claimed_at"] is None

    # Failed posts are not retried forever.
    res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
    assert res["processed"] == 0
    assert tries["n"] == publish_jobs.MAX_ATTEMPTS


def test_cron_success_after_retry_and_tray_behavior(api, monkeypatch):
    owner, c = setup_client(api, monkeypatch, "cr4")
    monkeypatch.setenv("CRON_SECRET", "cron-secret-abc-123")
    p = make_post(owner["id"], c["id"], status="due")
    state = {"mode": "fail"}

    def flaky(conn, post, client, user):
        if state["mode"] == "fail":
            return {"ok": False, "tray": False, "post_id": None, "error": "Temporary error"}
        if state["mode"] == "tray":
            return {"ok": False, "tray": True, "post_id": None, "error": "YouTube is not connected."}
        return {"ok": True, "tray": False, "post_id": "ok-id", "error": None}

    monkeypatch.setattr(social, "publish", flaky)
    assert api.post("/api/cron/publish", headers=CRON_AUTH).json()["retrying"] == 1
    assert post_row(p["id"])["error"] == "Temporary error"
    state["mode"] = "ok"
    with db.dbc() as conn:
        conn.execute("UPDATE posts SET next_attempt_at='2000-01-01T00:00:00Z' WHERE id=?", (p["id"],))
    res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
    assert res["published"] == 1
    row = post_row(p["id"])
    assert row["status"] == "published"
    assert row["platform_post_id"] == "ok-id"
    assert row["error"] is None
    assert row["attempts"] == 2
    assert row["next_attempt_at"] is None

    # A post that needs a manual tray is not retried.
    state["mode"] = "tray"
    p2 = make_post(owner["id"], c["id"], status="due")
    res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
    assert res["tray"] == 1
    row = post_row(p2["id"])
    assert row["status"] == "ready_to_post"
    assert row["error"] == "YouTube is not connected."
    assert row["next_attempt_at"] is None
    res = api.post("/api/cron/publish", headers=CRON_AUTH).json()
    assert res["processed"] == 0


# ------------------------------------------------------------ object storage

def test_storage_off_keeps_local_disk(api, monkeypatch):
    assert storage.configured() is False
    assert storage.put_object("media/x.mp4", b"x") is False
    assert storage.presigned_get("media/x.mp4") == ""
    owner, c = setup_client(api, monkeypatch, "st0")
    p = make_post(owner["id"], c["id"], status="ready", scheduled_at=None, media_file="local_only.mp4")
    got = api.get(f"/api/posts/{p['id']}").json()["post"]
    assert got["media_url"] == "/media/local_only.mp4"
    assert got["storage"] == "local"
    assert got["download_url"] == f"/api/posts/{p['id']}/download"


def test_storage_b2_upload_signs_requests_and_serializes_urls(api, monkeypatch, tmp_path):
    monkeypatch.setenv("B2_KEY_ID", "key-id-123")
    monkeypatch.setenv("B2_APP_KEY", "app-secret-xyz")
    monkeypatch.setenv("B2_BUCKET", "postpilot-bucket")
    monkeypatch.setenv("B2_ENDPOINT", "https://s3.us-west-004.backblazeb2.com")
    monkeypatch.setenv("B2_REGION", "us-west-004")
    assert storage.configured() is True
    assert storage.region() == "us-west-004"
    assert api.get("/api/meta").json()["storage"] == {"configured": True, "provider": "b2"}

    calls = []

    class OkResp:
        status_code = 200
        content = b""

    def fake_put(url, headers=None, content=None, timeout=None):
        calls.append({"url": url, "headers": dict(headers or {}), "content": content})
        return OkResp()

    monkeypatch.setattr(storage.httpx, "put", fake_put)
    assert storage.put_object("media/test.mp4", b"video-bytes", "video/mp4") is True
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://s3.us-west-004.backblazeb2.com/postpilot-bucket/media/test.mp4"
    assert call["content"] == b"video-bytes"
    auth_header = call["headers"]["Authorization"]
    assert auth_header.startswith("AWS4-HMAC-SHA256 Credential=key-id-123/")
    assert "/us-west-004/s3/aws4_request" in auth_header
    assert "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date" in auth_header
    assert call["headers"]["x-amz-content-sha256"] == hashlib.sha256(b"video-bytes").hexdigest()
    assert call["headers"]["Content-Type"] == "video/mp4"
    assert "app-secret-xyz" not in json.dumps(call["headers"])

    # Presigned GET link works without exposing the app key.
    link = storage.presigned_get("media/test.mp4")
    assert link.startswith("https://s3.us-west-004.backblazeb2.com/postpilot-bucket/media/test.mp4?")
    assert "X-Amz-Signature=" in link
    assert "X-Amz-Credential=key-id-123" in link
    assert "app-secret-xyz" not in link

    # Upload a finished video + thumbnail.
    media = tmp_path / "post_run1.mp4"
    thumb = tmp_path / "post_run1.jpg"
    media.write_bytes(b"video-data")
    thumb.write_bytes(b"thumb-data")
    keys = storage.upload_post_media("run1", media, thumb)
    assert keys == {"media_object_key": "media/post_run1.mp4", "thumb_object_key": "thumbs/post_run1.jpg"}
    assert calls[-2]["url"].endswith("/postpilot-bucket/media/post_run1.mp4")
    assert calls[-1]["url"].endswith("/postpilot-bucket/thumbs/post_run1.jpg")
    assert calls[-1]["headers"]["Content-Type"] == "image/jpeg"

    # A failed upload returns no keys, so the post keeps working from local disk.
    class FailResp:
        status_code = 500

    monkeypatch.setattr(storage.httpx, "put", lambda *a, **kw: FailResp())
    assert storage.upload_post_media("run2", media, thumb) == {}

    # The post API returns signed B2 links when object keys are saved.
    owner, c = setup_client(api, monkeypatch, "st2")
    p = make_post(owner["id"], c["id"], status="ready", scheduled_at=None, media_file="post_run1.mp4")
    with db.dbc() as conn:
        conn.execute("UPDATE posts SET media_object_key=?, thumb_object_key=? WHERE id=?",
                     ("media/post_run1.mp4", "thumbs/post_run1.jpg", p["id"]))
    got = api.get(f"/api/posts/{p['id']}").json()["post"]
    assert got["storage"] == "b2"
    assert got["media_url"].startswith("https://s3.us-west-004.backblazeb2.com/postpilot-bucket/media/post_run1.mp4?")
    assert "X-Amz-Signature=" in got["media_url"]
    assert got["thumb_url"].startswith("https://s3.us-west-004.backblazeb2.com/postpilot-bucket/thumbs/post_run1.jpg?")
    assert "app-secret-xyz" not in json.dumps(got)

    # Download redirects to the signed link when the local file is gone.
    r = api.get(f"/api/posts/{p['id']}/download", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("https://s3.us-west-004.backblazeb2.com/")


# ------------------------------------------------------------ browser render worker

def test_browser_render_meta_and_worker_request(api, monkeypatch, tmp_path):
    meta = api.get("/api/meta").json()["render"]
    assert meta["browser_worker"] is False
    assert "ffmpeg" in meta["mode"]
    assert "BROWSER_RENDER_URL is not set" in meta["note"]

    monkeypatch.setenv("BROWSER_RENDER_URL", "https://render.example.test/job")
    meta = api.get("/api/meta").json()["render"]
    assert meta["browser_worker"] is True
    assert meta["mode"] == "browser worker"

    src = tmp_path / "in.mp4"
    src.write_bytes(b"input-video")
    seen = {}

    class OkResp:
        status_code = 200
        content = b"x" * 4096

    def fake_post(url, data=None, files=None, timeout=None):
        seen["url"] = url
        seen["data"] = data
        seen["files"] = files
        seen["timeout"] = timeout
        return OkResp()

    monkeypatch.setattr(browser_render.httpx, "post", fake_post)
    out = browser_render.render_video(src, "Title", "Caption", 20, 120, True, "salon", "hello", "af_heart")
    assert out == b"x" * 4096
    assert seen["url"] == "https://render.example.test/job"
    assert seen["data"]["title"] == "Title"
    assert seen["data"]["duration"] == "20.00"
    assert seen["data"]["beat_cuts"] == "true"
    assert seen["data"]["template"] == "salon"
    assert "file" in seen["files"]

    class BadResp:
        status_code = 500
        content = b""

    monkeypatch.setattr(browser_render.httpx, "post", lambda *a, **kw: BadResp())
    with pytest.raises(browser_render.RenderWorkerError):
        browser_render.render_video(src, "T", "C", 20, 120, True)


def test_maker_route_uses_worker_then_falls_back(api, monkeypatch):
    owner, c = setup_client(api, monkeypatch, "render")
    calls = {}

    def fake_browser(input_path, out_path, thumb_path, *a, **kw):
        calls["browser"] = calls.get("browser", 0) + 1
        out_path.write_bytes(b"video")
        thumb_path.write_bytes(b"thumb")
        return {"duration": 20, "bpm": 120, "music": "browser render", "beat_cuts": True,
                "size_bytes": 5, "word_timings": [], "voice": "", "renderer": "browser"}

    def fake_ffmpeg(input_path, out_path, thumb_path, *a, **kw):
        calls["ffmpeg"] = calls.get("ffmpeg", 0) + 1
        out_path.write_bytes(b"video")
        thumb_path.write_bytes(b"thumb")
        return {"duration": 20, "bpm": 120, "music": "built-in beat 120 BPM", "beat_cuts": True,
                "size_bytes": 5, "word_timings": [], "voice": "", "renderer": "ffmpeg"}

    monkeypatch.setattr(maker, "make_video_browser", fake_browser)
    monkeypatch.setattr(maker, "make_video", fake_ffmpeg)

    def upload(client):
        return client.post(
            "/api/maker",
            data={"client_id": str(c["id"]), "title": "Render test", "caption": "Cap",
                  "duration": "20", "source": "upload"},
            files={"file": ("clip.mp4", b"fake-clip", "video/mp4")},
        )

    # BROWSER_RENDER_URL is not set: server ffmpeg route and the UI is told so.
    r = upload(api)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["renderer"] == "ffmpeg"
    assert "BROWSER_RENDER_URL is not set" in body["render_note"]
    assert calls.get("ffmpeg") == 1 and "browser" not in calls

    # BROWSER_RENDER_URL is set: job goes to the worker.
    monkeypatch.setenv("BROWSER_RENDER_URL", "https://render.example.test/job")
    r = upload(api)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["renderer"] == "browser"
    assert body["render_note"] == "browser render worker"
    assert calls.get("browser") == 1

    # Worker failure falls back to ffmpeg; the ffmpeg route still works.
    def broken(*a, **kw):
        raise maker.MakerError("worker down")

    monkeypatch.setattr(maker, "make_video_browser", broken)
    before = calls.get("ffmpeg", 0)
    r = upload(api)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["renderer"] == "ffmpeg"
    assert "browser worker failed" in body["render_note"]
    assert calls.get("ffmpeg") == before + 1
