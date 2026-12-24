"""PostPilot - social media management for many clients.

Run:  uvicorn main:app --host 0.0.0.0 --port 3000
All paid checks, credentials and platform API calls live on the server.
"""
import asyncio
import hmac
import json
import os
import re
import secrets
import traceback
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import auth
import billing
import ai
import approvals
import insights
import limits
import plans
import browser_render
import copywriter
import crypto
import pexels
import publish_jobs
import storage
import templates
import db
import maker
import net
import social
import trends
import youtube_oauth

BASE_DIR = Path(__file__).resolve().parent


# Load .env and env vars before the database is opened or any secret is read.
db.load_dotenv()
db.init_db()
db.ensure_dirs()


def _migrate_tokens() -> None:
    """Encrypt plaintext social tokens once when TOKEN_ENCRYPTION_KEY is set."""
    try:
        with db.dbc() as conn:
            moved = crypto.migrate_plaintext_tokens(conn)
        if moved:
            print(f"[PostPilot] Encrypted {moved} stored token row(s).", flush=True)
    except crypto.CryptoError as exc:
        print(f"[PostPilot] Token encryption skipped: {exc}", flush=True)


_migrate_tokens()

app = FastAPI(title="PostPilot", docs_url="/api/docs", redoc_url=None)
pages = Jinja2Templates(directory=str(BASE_DIR / "static"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/media", StaticFiles(directory=str(db.MEDIA_DIR)), name="media")
app.mount("/thumbs", StaticFiles(directory=str(db.THUMB_DIR)), name="thumbs")

PLATFORMS = ("tiktok", "instagram", "youtube")
ACCOUNT_KEYS = (
    "youtube_channel_id", "youtube_access_token", "youtube_refresh_token",
    "youtube_token_expires_at", "youtube_oauth",
    "instagram_user_id", "instagram_access_token",
    "tiktok_open_id", "tiktok_access_token",
)
TOKEN_ACCOUNT_KEYS = {"youtube_access_token", "youtube_refresh_token", "instagram_access_token", "tiktok_access_token"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SAMPLE_CLIP = BASE_DIR / "static" / "samples" / "sample-big-buck-bunny.mp4"
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MASK = "\u2022\u2022\u2022\u2022"


# ------------------------------------------------------------------ helpers

def get_user_optional(request: Request) -> dict | None:
    token = request.cookies.get("pp_session")
    if not token:
        return None
    with db.dbc() as conn:
        return auth.user_from_token(conn, token)


def require_user(user: dict | None = Depends(get_user_optional)) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="Please log in.")
    return user


def require_owner(user: dict = Depends(require_user)) -> dict:
    if not user.get("is_owner"):
        raise HTTPException(status_code=403, detail="Only the owner can change server credentials.")
    return user


def own_client(conn, user: dict, client_id: int) -> dict:
    row = conn.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_id, user["id"])).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Client not found.")
    return dict(row)


def own_post(conn, user: dict, post_id: int) -> dict:
    row = conn.execute("SELECT * FROM posts WHERE id=? AND user_id=?", (post_id, user["id"])).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Post not found.")
    return dict(row)


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        "pp_session", token, max_age=auth.SESSION_DAYS * 86400, httponly=True,
        samesite="lax", secure=os.environ.get("POSTPILOT_SECURE_COOKIES") == "1", path="/",
    )


def _loads(raw, default):
    try:
        val = json.loads(raw) if raw else default
        return val if isinstance(val, type(default)) else default
    except (ValueError, TypeError):
        return default


def clean_times(raw: str) -> str:
    out = []
    for part in re.split(r"[,\s]+", raw or ""):
        m = re.match(r"^(\d{1,2}):(\d{2})$", part.strip())
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
            if 0 <= h <= 23 and 0 <= mi <= 59:
                out.append(f"{h:02d}:{mi:02d}")
    return ",".join(dict.fromkeys(out)) or "09:00,18:00"


def clean_platforms(raw) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    out = [p for p in PLATFORMS if p in (raw or [])]
    return out or list(PLATFORMS)


def cron_secret() -> str:
    return (os.environ.get("CRON_SECRET") or "").strip()


def check_cron(request: Request) -> None:
    """Allow only callers that know CRON_SECRET. The secret is never logged."""
    secret = cron_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="Auto publish is not set up. Set CRON_SECRET on the server.")
    supplied = ""
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        supplied = auth_header[7:].strip()
    if not supplied:
        supplied = (request.headers.get("x-cron-secret") or "").strip()
    if not supplied or not hmac.compare_digest(supplied, secret):
        raise HTTPException(status_code=401, detail="Invalid cron secret.")


def mask_accounts(accounts: dict) -> dict:
    out = {}
    for k, v in (accounts or {}).items():
        if k == "youtube_refresh_token":
            continue  # never send the refresh token to the browser
        v = str(v or "")
        if k in TOKEN_ACCOUNT_KEYS and v:
            out[k] = MASK + v[-4:] if len(v) > 4 else MASK
        else:
            out[k] = v
    return out


def serialize_client(client: dict, user: dict | None = None, conn=None) -> dict:
    accounts = crypto.decrypt_accounts(_loads(client.get("accounts"), {}))
    settings = social.load_settings(conn, user)
    return {
        "id": client["id"],
        "name": client["name"],
        "business_desc": client["business_desc"],
        "niche": client["niche"],
        "style": client["style"],
        "timezone": client["timezone"],
        "country": client["country"],
        "posting_times": client["posting_times"],
        "platforms": _loads(client.get("platforms"), list(PLATFORMS)),
        "accounts": mask_accounts(accounts),
        "connections": social.connection_status(client, settings),
        "created_at": client["created_at"],
        "updated_at": client["updated_at"],
    }


def serialize_post(post: dict, client_name: str | None = None) -> dict:
    remote_media = ""
    remote_thumb = ""
    if storage.configured():
        if post.get("media_object_key"):
            remote_media = storage.presigned_get(post["media_object_key"])
        if post.get("thumb_object_key"):
            remote_thumb = storage.presigned_get(post["thumb_object_key"])
    media_url = remote_media or (f"/media/{post['media_file']}" if post.get("media_file") else None)
    thumb_url = remote_thumb or (f"/thumbs/{post['thumb_file']}" if post.get("thumb_file") else None)
    data = {
        "id": post["id"],
        "client_id": post["client_id"],
        "client_name": client_name,
        "title": post["title"],
        "platform": post["platform"],
        "caption": post["caption"],
        "hashtags": post["hashtags"],
        "description": post["description"],
        "copy": _loads(post.get("copy_json"), {}),
        "trend": post["trend"],
        "media_file": post.get("media_file"),
        "media_url": media_url,
        "thumb_url": thumb_url,
        "download_url": f"/api/posts/{post['id']}/download" if (post.get("media_file") or post.get("media_object_key")) else None,
        "storage": "b2" if post.get("media_object_key") else "local",
        "duration": post.get("duration"),
        "bpm": post.get("bpm"),
        "music": post.get("music"),
        "status": post["status"],
        "scheduled_at": post.get("scheduled_at"),
        "published_at": post.get("published_at"),
        "platform_post_id": post.get("platform_post_id"),
        "stats": _loads(post.get("stats"), {}),
        "error": post.get("error"),
        "attempts": post.get("attempts") or 0,
        "next_attempt_at": post.get("next_attempt_at"),
        "approval": approvals.approval_summary(post),
        "created_at": post["created_at"],
    }
    return data


# ------------------------------------------------------------------ models

class SignupIn(BaseModel):
    email: str
    password: str
    name: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


class ClientIn(BaseModel):
    name: str = ""
    business_desc: str = ""
    niche: str = ""
    style: str = ""
    timezone: str = "Africa/Lagos"
    country: str = "NG"
    posting_times: str = "09:00,18:00"
    platforms: list[str] = list(PLATFORMS)
    accounts: dict[str, str] = {}


class CopyIn(BaseModel):
    client_id: int
    trend: str = ""
    title: str = ""
    video_idea: str = ""
    template: str = ""


class ScheduleIn(BaseModel):
    scheduled_at: str
    platform: str | None = None


class PublishIn(BaseModel):
    platform: str | None = None


class CheckoutIn(BaseModel):
    currency: str = "NGN"
    plan: str = "creator"


class ApproveIn(BaseModel):
    action: str = ""
    note: str = ""


class DeleteAccountIn(BaseModel):
    password: str = ""
    confirm: str = ""


class MasterCodeIn(BaseModel):
    code: str


class OAuthClientIn(BaseModel):
    client_id: int


# ------------------------------------------------------------------ pages

@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    return pages.TemplateResponse(
        name="landing.html", request=request,
        context={"pricing": billing.prices(), "plans": plans.public_plans(),
                 "test_mode": billing.test_mode(), "simulate": billing.simulate_enabled()},
    )


@app.get("/app")
def app_page():
    return FileResponse(BASE_DIR / "static" / "app.html")


@app.get("/terms")
def terms_page():
    return FileResponse(BASE_DIR / "static" / "terms.html")


@app.get("/privacy")
def privacy_page():
    return FileResponse(BASE_DIR / "static" / "privacy.html")


@app.get("/data-deletion")
def data_deletion_page():
    return FileResponse(BASE_DIR / "static" / "data-deletion.html")


@app.get("/approve/{token}")
def approve_page(token: str):
    return FileResponse(BASE_DIR / "static" / "approve.html")


@app.get("/api/health")
def health():
    return {"ok": True, "app": "PostPilot", "test_mode": billing.test_mode()}


@app.get("/api/meta")
def meta():
    return {
        "app": "PostPilot",
        "billing": billing.public_config(),
        "public_url_set": bool(social.public_url()),
        "platforms": list(PLATFORMS),
        "youtube_oauth": youtube_oauth.configured(),
        "cron_configured": bool(cron_secret()),
        "storage": {"configured": storage.configured(), "provider": "b2" if storage.configured() else "local"},
        "render": {
            "browser_worker": browser_render.available(),
            "mode": browser_render.mode(),
            "note": ("browser worker" if browser_render.available()
                     else "server ffmpeg (BROWSER_RENDER_URL is not set)"),
        },
    }


# ------------------------------------------------------------------ auth

def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def too_many(wait: int) -> HTTPException:
    minutes = max(1, (wait + 59) // 60)
    return HTTPException(
        status_code=429,
        detail=f"Too many attempts. Try again in {minutes} minute(s).",
        headers={"Retry-After": str(wait)},
    )


@app.post("/api/auth/signup")
def signup(body: SignupIn, response: Response):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")
    with db.dbc() as conn:
        if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="That email is already registered. Log in instead.")
        # No account becomes owner at signup. Only the master code grants owner.
        user = dict(conn.execute(
            "INSERT INTO users(email, password_hash, name, plan, plan_tier, is_owner, unlimited, created_at) "
            "VALUES(?,?,?,?,?,?,?,?) RETURNING *",
            (email, auth.hash_password(body.password), body.name.strip()[:80], "locked", "free", 0, 0, db.now_iso()),
        ).fetchone())
        token = auth.create_session(conn, user["id"])
    set_cookie(response, token)
    return {"user": auth.public_user(user), "message": "Welcome to PostPilot."}


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    email = body.email.strip().lower()
    key = f"login:{client_ip(request)}:{email}"
    wait = 0
    user = None
    token = ""
    with db.dbc() as conn:
        wait = db.rate_limit(conn, key, auth.LOGIN_LIMIT, auth.LOGIN_WINDOW)
        if not wait:
            row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if row and auth.verify_password(body.password, row["password_hash"]):
                user = dict(row)
                db.rate_clear(conn, key)
                token = auth.create_session(conn, user["id"])
    if wait:
        raise too_many(wait)
    if not user:
        raise HTTPException(status_code=401, detail="Wrong email or password.")
    set_cookie(response, token)
    return {"user": auth.public_user(user), "message": "Logged in."}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get("pp_session")
    if token:
        with db.dbc() as conn:
            conn.execute("DELETE FROM sessions WHERE token=?", (token,))
    response.delete_cookie("pp_session", path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict | None = Depends(get_user_optional)):
    if not user:
        raise HTTPException(status_code=401, detail="Not logged in.")
    with db.dbc() as conn:
        return {"user": auth.public_user(user), "plan": limits.public_plan(conn, user)}


@app.get("/api/plan")
def get_plan(user: dict = Depends(require_user)):
    with db.dbc() as conn:
        plan = limits.public_plan(conn, user)
    cfg = billing.public_config()
    cfg["plan"] = plan
    return cfg


# ------------------------------------------------------------------ YouTube sign-in

def oauth_page(message: str, status_code: int = 400) -> HTMLResponse:
    html = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>PostPilot</title></head>"
        "<body style='font-family:system-ui,sans-serif;padding:24px;line-height:1.5'>"
        f"<h1>PostPilot</h1><p>{message}</p>"
        "<p><a href='/app#/clients'>Back to the app</a></p></body></html>"
    )
    return HTMLResponse(html, status_code=status_code)


@app.get("/api/oauth/youtube/start")
def youtube_oauth_start(client_id: int, request: Request, user: dict = Depends(require_user)):
    if not youtube_oauth.configured():
        raise HTTPException(status_code=404, detail="YouTube sign-in is not set up on this server.")
    with db.dbc() as conn:
        own_client(conn, user, client_id)
        state = youtube_oauth.create_state(conn, user["id"], client_id)
    redirect = youtube_oauth.redirect_uri(str(request.base_url))
    return RedirectResponse(youtube_oauth.authorize_url(redirect, state), status_code=302)


@app.get("/api/oauth/youtube/callback")
def youtube_oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if not youtube_oauth.configured():
        raise HTTPException(status_code=404, detail="YouTube sign-in is not set up on this server.")
    if error:
        return RedirectResponse("/app?youtube=denied#/clients", status_code=302)
    with db.dbc() as conn:
        saved = youtube_oauth.consume_state(conn, state)
    if not saved:
        return oauth_page("This YouTube sign-in link is old or already used. Open the app and press Connect YouTube again.")
    client_pk = saved.get("client_id")
    user_id = saved.get("user_id")
    if not code:
        return oauth_page("Google did not send a sign-in code. Try again from the app.")
    redirect = youtube_oauth.redirect_uri(str(request.base_url))
    tokens = youtube_oauth.exchange_code(code, redirect)
    if not tokens:
        return RedirectResponse(f"/app?youtube=error#/client/{client_pk}/trends", status_code=302)
    try:
        with db.dbc() as conn:
            row = conn.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_pk, user_id)).fetchone()
            if not row:
                return oauth_page("That client no longer exists.", status_code=404)
            youtube_oauth.connect_client(conn, dict(row), tokens)
    except crypto.CryptoError:
        return RedirectResponse(f"/app?youtube=error#/client/{client_pk}/trends", status_code=302)
    return RedirectResponse(f"/app?youtube=connected#/client/{client_pk}/trends", status_code=302)


@app.post("/api/oauth/youtube/disconnect")
def youtube_oauth_disconnect(body: OAuthClientIn, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, body.client_id)
        youtube_oauth.disconnect_client(conn, c)
        c = dict(conn.execute("SELECT * FROM clients WHERE id=?", (c["id"],)).fetchone())
        return {"client": serialize_client(c, user, conn), "message": "YouTube disconnected."}


# ------------------------------------------------------------------ clients

@app.get("/api/clients")
def list_clients(user: dict = Depends(require_user)):
    with db.dbc() as conn:
        rows = conn.execute("SELECT * FROM clients WHERE user_id=? ORDER BY id DESC", (user["id"],)).fetchall()
        out = []
        for r in rows:
            c = dict(r)
            counts = conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN status IN ('scheduled','due') THEN 1 ELSE 0 END) AS pending "
                "FROM posts WHERE client_id=?", (c["id"],)).fetchone()
            item = serialize_client(c, user, conn)
            item["post_count"] = counts["total"] or 0
            item["pending_count"] = counts["pending"] or 0
            out.append(item)
        plan = limits.public_plan(conn, user)
    return {"clients": out, "access": auth.has_access(user), "plan": plan}


@app.post("/api/clients", status_code=201)
def create_client(body: ClientIn, user: dict = Depends(require_user)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Business name is required.")
    accounts = {k: str(v).strip() for k, v in (body.accounts or {}).items() if k in ACCOUNT_KEYS and str(v).strip()}
    try:
        accounts = crypto.encrypt_accounts(accounts)
    except crypto.CryptoError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    now = db.now_iso()
    with db.dbc() as conn:
        blocked = limits.check_client(conn, user)
        if blocked:
            raise HTTPException(status_code=402, detail=blocked)
        c = dict(conn.execute(
            "INSERT INTO clients(user_id, name, business_desc, niche, style, timezone, country, posting_times, "
            "platforms, accounts, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *",
            (user["id"], name[:100], body.business_desc.strip()[:800], body.niche.strip()[:120],
             body.style.strip()[:600], body.timezone.strip() or "Africa/Lagos",
             (body.country.strip().upper() or "NG")[:2], clean_times(body.posting_times),
             json.dumps(clean_platforms(body.platforms)), json.dumps(accounts), now, now),
        ).fetchone())
        return {"client": serialize_client(c, user, conn)}


@app.get("/api/clients/{client_id}")
def get_client(client_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
        return {"client": serialize_client(c, user, conn)}


@app.put("/api/clients/{client_id}")
def update_client(client_id: int, body: ClientIn, user: dict = Depends(require_user)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Business name is required.")
    with db.dbc() as conn:
        existing = own_client(conn, user, client_id)
        accounts = _loads(existing.get("accounts"), {})
        for k, v in (body.accounts or {}).items():
            if k not in ACCOUNT_KEYS:
                continue
            v = str(v).strip()
            if not v or v.startswith(MASK):
                continue  # unchanged masked token
            if v == "-":
                accounts.pop(k, None)
            else:
                if k in crypto.TOKEN_ACCOUNT_KEYS:
                    try:
                        v = crypto.encrypt(v)
                    except crypto.CryptoError as exc:
                        raise HTTPException(status_code=503, detail=str(exc))
                accounts[k] = v
        conn.execute(
            "UPDATE clients SET name=?, business_desc=?, niche=?, style=?, timezone=?, country=?, posting_times=?, "
            "platforms=?, accounts=?, updated_at=? WHERE id=? AND user_id=?",
            (name[:100], body.business_desc.strip()[:800], body.niche.strip()[:120], body.style.strip()[:600],
             body.timezone.strip() or "Africa/Lagos", (body.country.strip().upper() or "NG")[:2],
             clean_times(body.posting_times), json.dumps(clean_platforms(body.platforms)),
             json.dumps(accounts), db.now_iso(), client_id, user["id"]),
        )
        c = dict(conn.execute("SELECT * FROM clients WHERE id=?", (client_id,)).fetchone())
        return {"client": serialize_client(c, user, conn)}


@app.delete("/api/clients/{client_id}")
def delete_client(client_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        own_client(conn, user, client_id)
        posts = conn.execute(
            "SELECT media_file, thumb_file, media_object_key, thumb_object_key FROM posts "
            "WHERE client_id=? AND user_id=?", (client_id, user["id"])).fetchall()
        conn.execute("DELETE FROM posts WHERE client_id=? AND user_id=?", (client_id, user["id"]))
        conn.execute("DELETE FROM clients WHERE id=? AND user_id=?", (client_id, user["id"]))
    for p in posts:
        for folder, f in ((db.MEDIA_DIR, p["media_file"]), (db.THUMB_DIR, p["thumb_file"])):
            if f:
                try:
                    (folder / f).unlink(missing_ok=True)
                except OSError:
                    pass
        for key in (p["media_object_key"], p["thumb_object_key"]):
            if key:
                storage.delete_object(key)
    return {"ok": True}


# ------------------------------------------------------------------ trends

@app.get("/api/clients/{client_id}/trends")
async def client_trends(client_id: int, refresh: int = 0, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
    data = await run_in_threadpool(trends.gather_trends, c, bool(refresh))
    return data


# ------------------------------------------------------------------ copywriter

@app.post("/api/copy")
async def write_copy(body: CopyIn, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, body.client_id)
        if ai.ai_available():
            blocked = limits.check_ai(conn, user)
            if blocked:
                raise HTTPException(status_code=402, detail=blocked)
    result = await run_in_threadpool(copywriter.write_copy, c, body.trend, body.title, body.video_idea,
                                    body.template, user)
    return result


# ------------------------------------------------------------------ templates & stock footage

@app.get("/api/templates")
def list_templates(user: dict = Depends(require_user)):
    return {"templates": templates.list_templates()}


@app.get("/api/pexels/search")
def pexels_search(q: str = "", template: str = "", user: dict = Depends(require_user)):
    if not pexels.available():
        return {"available": False, "videos": [], "credit": "Footage from Pexels"}
    if template:
        vids = pexels.search_for_template(template, q)
    else:
        vids = pexels.search_videos(q or "background")
    return {"available": True, "videos": vids, "credit": "Footage from Pexels"}


# ------------------------------------------------------------------ maker

@app.post("/api/maker")
async def make_video(
    client_id: int = Form(...),
    title: str = Form(""),
    caption: str = Form(""),
    duration: float = Form(20),
    beat_cuts: str = Form("true"),
    music_mode: str = Form("auto"),
    music_url: str = Form(""),
    bpm: int = Form(120),
    trend: str = Form(""),
    copy_json: str = Form(""),
    source: str = Form("upload"),
    template: str = Form(""),
    voiceover: str = Form("false"),
    voiceover_text: str = Form(""),
    voice: str = Form(""),
    file: UploadFile | None = File(None),
    user: dict = Depends(require_user),
):
    title = title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Add a video title first.")
    if not caption.strip():
        caption = title
    if music_url.strip():
        try:
            net.validate_public_url(music_url.strip())
        except net.UnsafeURLError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
        blocked = limits.check_video(conn, user)
        if blocked:
            raise HTTPException(status_code=402, detail=blocked)

    run_id = secrets.token_hex(6)
    upload_path = db.UPLOAD_DIR / f"src_{run_id}.mp4"
    if source == "sample" or file is None:
        if SAMPLE_CLIP.exists():
            upload_path.write_bytes(SAMPLE_CLIP.read_bytes())
        else:
            # No bundled clip (for example a small deploy): make a free gradient clip.
            fallback = db.WORK_DIR / f"sample_{run_id}.mp4"
            await run_in_threadpool(maker.make_sample_clip, fallback, 24)
            upload_path.write_bytes(fallback.read_bytes())
            fallback.unlink(missing_ok=True)
    else:
        size = 0
        with open(upload_path, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    out.close()
                    upload_path.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail="Video is too large. Use a clip under 200 MB.")
                out.write(chunk)
        if size == 0:
            upload_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")

    out_name = f"post_{run_id}.mp4"
    thumb_name = f"post_{run_id}.jpg"
    out_path = db.MEDIA_DIR / out_name
    thumb_path = db.THUMB_DIR / thumb_name
    renderer = "ffmpeg"
    render_note = "server ffmpeg (BROWSER_RENDER_URL is not set)"
    try:
        vo_text = voiceover_text.strip()
        if voiceover.lower() in ("1", "true", "on", "yes") and not vo_text:
            vo_text = caption.strip() or title
        beats = beat_cuts.lower() in ("1", "true", "on", "yes")
        render = None
        if browser_render.available():
            try:
                render = await run_in_threadpool(
                    maker.make_video_browser, upload_path, out_path, thumb_path, title, caption.strip(),
                    duration, int(bpm or 120), beats, (template or "").strip(), vo_text, voice.strip(),
                )
                renderer = "browser"
                render_note = "browser render worker"
            except Exception:
                render = None  # fall back to the local ffmpeg route
        if render is None:
            render = await run_in_threadpool(
                maker.make_video, upload_path, out_path, thumb_path, title, caption.strip(),
                duration, int(bpm or 120), beats,
                music_url.strip() or None, (music_mode or "auto").strip(), db.WORK_DIR,
                vo_text, voice.strip(), None, (template or "").strip(),
            )
            renderer = "ffmpeg"
            render_note = ("browser worker failed; used server ffmpeg" if browser_render.available()
                           else "server ffmpeg (BROWSER_RENDER_URL is not set)")
    except maker.MakerError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        upload_path.unlink(missing_ok=True)

    object_keys = await run_in_threadpool(storage.upload_post_media, run_id, out_path, thumb_path)
    plain_copy = _loads(copy_json, {})
    platforms = _loads(c.get("platforms"), list(PLATFORMS))
    default_platform = platforms[0] if platforms else "tiktok"
    if not plain_copy.get("platforms"):
        # Always keep per-platform captions for the tray, even without an AI key.
        plain_copy = copywriter.template_copy(c, trend.strip(), title, "")
    copies = plain_copy.get("platforms") or {}
    pc = copies.get(default_platform) or {}
    caption_text = pc.get("caption") or caption.strip()
    hashtags = pc.get("hashtags") or ""
    description = pc.get("description") or ""
    with db.dbc() as conn:
        post = dict(conn.execute(
            "INSERT INTO posts(user_id, client_id, title, platform, caption, hashtags, description, copy_json, trend, "
            "media_file, thumb_file, media_object_key, thumb_object_key, duration, bpm, music, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *",
            (user["id"], client_id, title[:200], default_platform, caption_text[:2000], hashtags[:500],
             description[:4000], json.dumps(plain_copy), trend.strip()[:300], out_name, thumb_name,
             object_keys.get("media_object_key"), object_keys.get("thumb_object_key"),
             render["duration"], render["bpm"], render["music"], "ready", db.now_iso()),
        ).fetchone())
    if plans.plan_limits(user) is not None:
        limits.record_video(user["id"])
    return {"post": serialize_post(post, c["name"]), "renderer": renderer, "render_note": render_note}


# ------------------------------------------------------------------ posts

def client_names(conn, user_id: int) -> dict:
    return {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM clients WHERE user_id=?", (user_id,)).fetchall()}


@app.get("/api/posts")
def list_posts(client_id: int | None = None, status: str | None = None, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        names = client_names(conn, user["id"])
        sql = "SELECT * FROM posts WHERE user_id=?"
        args: list = [user["id"]]
        if client_id:
            sql += " AND client_id=?"
            args.append(client_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY id DESC"
        rows = conn.execute(sql, args).fetchall()
    return {"posts": [serialize_post(dict(r), names.get(r["client_id"])) for r in rows]}


@app.get("/api/posts/{post_id}")
def get_post(post_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        p = own_post(conn, user, post_id)
        c = conn.execute("SELECT name FROM clients WHERE id=?", (p["client_id"],)).fetchone()
    return {"post": serialize_post(p, c["name"] if c else None)}


@app.delete("/api/posts/{post_id}")
def delete_post(post_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        p = own_post(conn, user, post_id)
        conn.execute("DELETE FROM posts WHERE id=? AND user_id=?", (post_id, user["id"]))
    for folder, f in ((db.MEDIA_DIR, p.get("media_file")), (db.THUMB_DIR, p.get("thumb_file"))):
        if f:
            try:
                (folder / f).unlink(missing_ok=True)
            except OSError:
                pass
    for key in (p.get("media_object_key"), p.get("thumb_object_key")):
        if key:
            storage.delete_object(key)
    return {"ok": True}


# ------------------------------------------------------------------ approval links

@app.post("/api/posts/{post_id}/approval-link")
def create_approval_link(post_id: int, request: Request, user: dict = Depends(require_user)):
    """Create a fresh random approval token (replaces and revokes any old link)."""
    token = approvals.new_token()
    with db.dbc() as conn:
        own_post(conn, user, post_id)
        conn.execute(
            "UPDATE posts SET approval_token=?, approval_status='', approval_note='', "
            "approval_decided_at=NULL, approval_revoked=0 WHERE id=? AND user_id=?",
            (token, post_id, user["id"]),
        )
        p = dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
    base = (social.public_url() or str(request.base_url)).rstrip("/")
    link = base + "/approve/" + token
    return {"post": serialize_post(p), "link": link,
            "message": "Approval link ready. Share it with the client. No login is needed."}


@app.delete("/api/posts/{post_id}/approval-link")
def revoke_approval_link(post_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        own_post(conn, user, post_id)
        conn.execute("UPDATE posts SET approval_revoked=1 WHERE id=? AND user_id=?", (post_id, user["id"]))
        p = dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
    return {"post": serialize_post(p), "link": "", "message": "Approval link revoked. The old link no longer works."}


@app.get("/api/approve/{token}")
def public_approval_get(token: str):
    with db.dbc() as conn:
        try:
            post, client_name = approvals.find_post(conn, token)
        except approvals.ApprovalError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    return {"post": approvals.public_post(post, client_name), "approval": approvals.public_approval(post)}


@app.post("/api/approve/{token}")
def public_approval_post(token: str, body: ApproveIn):
    with db.dbc() as conn:
        try:
            approvals.find_post(conn, token)
        except approvals.ApprovalError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        try:
            post, client_name = approvals.decide(conn, token, body.action, body.note)
        except approvals.ApprovalError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    status = post.get("approval_status") or ""
    msg = "Approved. Thank you." if status == "approved" else "Changes requested. Thank you."
    return {"post": approvals.public_post(post, client_name),
            "approval": approvals.public_approval(post), "message": msg}


@app.get("/api/posts/{post_id}/download")
def download_post(post_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        p = own_post(conn, user, post_id)
    if not p.get("media_file") and not p.get("media_object_key"):
        raise HTTPException(status_code=404, detail="No video for this post.")
    path = db.MEDIA_DIR / p["media_file"] if p.get("media_file") else None
    if path is None or not path.exists():
        if p.get("media_object_key") and storage.configured():
            url = storage.presigned_get(p["media_object_key"])
            if url:
                return RedirectResponse(url, status_code=302)
        raise HTTPException(status_code=404, detail="Video file missing.")
    slug = re.sub(r"[^a-z0-9]+", "-", (p["title"] or "postpilot-video").lower()).strip("-")[:40] or "postpilot-video"
    return FileResponse(path, media_type="video/mp4", filename=f"{slug}-{p['id']}.mp4")


@app.post("/api/posts/{post_id}/schedule")
def schedule_post(post_id: int, body: ScheduleIn, user: dict = Depends(require_user)):
    when = body.scheduled_at.strip()
    if not when:
        raise HTTPException(status_code=400, detail="Choose a date and time.")
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        when_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date/time format.")
    with db.dbc() as conn:
        p = own_post(conn, user, post_id)
        platform = (body.platform or p["platform"] or "tiktok").lower()
        if platform not in PLATFORMS:
            raise HTTPException(status_code=400, detail="Pick TikTok, Instagram or YouTube.")
        conn.execute("UPDATE posts SET scheduled_at=?, platform=?, status='scheduled', error=NULL, "
                     "attempts=0, next_attempt_at=NULL, claimed_at=NULL WHERE id=? AND user_id=?",
                     (when_utc, platform, post_id, user["id"]))
        p = dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
        c = conn.execute("SELECT name FROM clients WHERE id=?", (p["client_id"],)).fetchone()
    return {"post": serialize_post(p, c["name"] if c else None)}


@app.post("/api/posts/{post_id}/publish")
async def publish_post(post_id: int, body: PublishIn | None = None, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        p = own_post(conn, user, post_id)
        if body and body.platform:
            platform = body.platform.lower()
            if platform not in PLATFORMS:
                raise HTTPException(status_code=400, detail="Pick TikTok, Instagram or YouTube.")
            conn.execute("UPDATE posts SET platform=? WHERE id=?", (platform, post_id))
            p["platform"] = platform
        c = dict(conn.execute("SELECT * FROM clients WHERE id=?", (p["client_id"],)).fetchone())
        res = await run_in_threadpool(social.publish, conn, p, c, user)
        now = db.now_iso()
        if res["ok"]:
            conn.execute(
                "UPDATE posts SET status='published', published_at=?, platform_post_id=?, error=NULL, "
                "attempts=attempts+1, next_attempt_at=NULL, claimed_at=NULL WHERE id=?",
                (now, res["post_id"] or "", post_id),
            )
            msg = "Published to " + platform_label(p["platform"]) + "."
        elif res["tray"]:
            conn.execute("UPDATE posts SET status='ready_to_post', error=?, published_at=NULL, "
                         "next_attempt_at=NULL, claimed_at=NULL WHERE id=?", (res["error"], post_id))
            msg = res["error"] or "Moved to the Ready to post tray."
        else:
            conn.execute("UPDATE posts SET status='failed', error=?, next_attempt_at=NULL, claimed_at=NULL WHERE id=?",
                         (res["error"], post_id))
            msg = res["error"] or "Publish failed."
        updated = dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
    return {"post": serialize_post(updated, c["name"]), "tray": bool(res["tray"]), "ok": bool(res["ok"]), "message": msg}


def platform_label(p: str) -> str:
    return {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube"}.get(p, p.title())


@app.post("/api/posts/{post_id}/mark-posted")
def mark_posted(post_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        own_post(conn, user, post_id)
        conn.execute("UPDATE posts SET status='posted_manual', published_at=? WHERE id=? AND user_id=?",
                     (db.now_iso(), post_id, user["id"]))
        p = dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())
        c = conn.execute("SELECT name FROM clients WHERE id=?", (p["client_id"],)).fetchone()
    return {"post": serialize_post(p, c["name"] if c else None)}


# ------------------------------------------------------------------ tray & results

@app.get("/api/tray")
def tray(user: dict = Depends(require_user)):
    with db.dbc() as conn:
        names = client_names(conn, user["id"])
        rows = conn.execute(
            "SELECT * FROM posts WHERE user_id=? AND status='ready_to_post' ORDER BY id DESC", (user["id"],)).fetchall()
    return {"posts": [serialize_post(dict(r), names.get(r["client_id"])) for r in rows]}


@app.get("/api/clients/{client_id}/report")
def client_report(client_id: int, start: str = "", user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
        try:
            return insights.weekly_report(conn, user["id"], c, start)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/calendar")
def get_calendar(client_id: int | None = None, month: str = "", user: dict = Depends(require_user)):
    with db.dbc() as conn:
        if client_id is not None:
            own_client(conn, user, client_id)
        try:
            return insights.calendar(conn, user["id"], client_id, month)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/clients/{client_id}/results")
def client_results(client_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
        rows = conn.execute("SELECT * FROM posts WHERE client_id=? AND user_id=? ORDER BY id DESC",
                            (client_id, user["id"])).fetchall()
    posts = [serialize_post(dict(r), c["name"]) for r in rows]
    summary = {"total": len(posts), "published": 0, "scheduled": 0, "due": 0, "tray": 0, "ready": 0,
               "views": 0, "likes": 0, "comments": 0}
    for p in posts:
        st = p["status"]
        key = {"published": "published", "posted_manual": "published", "scheduled": "scheduled", "due": "due",
               "ready_to_post": "tray", "ready": "ready"}.get(st)
        if key:
            summary[key] += 1
        if st in ("published", "posted_manual"):
            summary["views"] += int(p["stats"].get("views") or 0)
            summary["likes"] += int(p["stats"].get("likes") or 0)
            summary["comments"] += int(p["stats"].get("comments") or 0)
    with db.dbc() as conn:
        return {"client": serialize_client(c, user, conn), "summary": summary, "posts": posts,
                "connections": social.connection_status(c, social.load_settings(conn, user))}


@app.post("/api/clients/{client_id}/results/refresh")
async def refresh_results(client_id: int, user: dict = Depends(require_user)):
    with db.dbc() as conn:
        c = own_client(conn, user, client_id)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM posts WHERE client_id=? AND user_id=? AND status='published'", (client_id, user["id"])).fetchall()]

        def _refresh():
            with db.dbc() as inner:
                return social.refresh_stats(inner, rows, c, user)
        updated = await run_in_threadpool(_refresh)
    return {"updated": updated, "message": f"Stats refreshed for {updated} post(s)." if updated else "No new stats from the platforms. Connect an account with stats access first."}


# ------------------------------------------------------------------ scheduler

def scheduler_tick() -> int:
    with db.dbc() as conn:
        cur = conn.execute(
            "UPDATE posts SET status='due' WHERE status='scheduled' AND scheduled_at IS NOT NULL AND scheduled_at <= ?",
            (db.now_iso(),),
        )
        return cur.rowcount


@app.post("/api/scheduler/run")
def scheduler_run(user: dict = Depends(require_user)):
    marked = scheduler_tick()
    return {"marked_due": marked}


@app.post("/api/cron/publish")
async def cron_publish(request: Request):
    """Publish every due post. Called by QStash or any cron with CRON_SECRET."""
    check_cron(request)
    return await run_in_threadpool(publish_jobs.run)


async def scheduler_loop() -> None:
    while True:
        try:
            scheduler_tick()
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(20)


@app.on_event("startup")
async def on_startup() -> None:
    with db.dbc() as conn:
        db.get_master_code(conn)  # make sure a code exists; never print the value
    _migrate_tokens()
    print(f"[PostPilot] Billing test mode: {billing.test_mode()}", flush=True)
    print("[PostPilot] Master backup code is set. Enter it in the app (Settings) to unlock owner access.", flush=True)
    print(f"[PostPilot] YouTube sign-in: {'on' if youtube_oauth.configured() else 'off'}; "
          f"auto publish cron: {'on' if cron_secret() else 'off'}; "
          f"video storage: {'B2' if storage.configured() else 'local disk'}; "
          f"renderer: {browser_render.mode()}.", flush=True)
    asyncio.create_task(scheduler_loop())


# ------------------------------------------------------------------ settings

SHOW_VALUE_KEYS = {"price_ngn", "price_usd", "ai_base_url", "ai_model"}
SETTINGS_KEYS = list(db.ENV_MAP.keys())


@app.get("/api/settings")
def get_settings(user: dict = Depends(require_user)):
    with db.dbc() as conn:
        owner_row = conn.execute(
            "SELECT 1 FROM users WHERE is_owner=1 OR unlimited=1 OR plan='owner' LIMIT 1"
        ).fetchone()
    has_owner = owner_row is not None
    base = {
        "master_code_set": True,
        "is_owner": bool(user.get("is_owner")),
        "owner_exists": has_owner,
        # First-time setup: before any owner exists, the operator can enter the master code.
        # Once an owner exists, normal users never see the master code area.
        "allow_master_entry": (not has_owner) or bool(user.get("is_owner")),
    }
    if not user.get("is_owner"):
        return base
    with db.dbc() as conn:
        fields = {}
        for key in SETTINGS_KEYS:
            val = db.get_secret(key, conn)
            source = db.setting_source(key, conn)
            if key in SHOW_VALUE_KEYS:
                shown = val
            elif val:
                shown = MASK + val[-4:] if len(val) > 4 else MASK
            else:
                shown = ""
            fields[key] = {"set": bool(val), "source": source, "from_env": source == "env", "value": shown}
    base["fields"] = fields
    base["test_mode"] = billing.test_mode()
    return base


@app.put("/api/settings")
def put_settings(body: dict, user: dict = Depends(require_owner)):
    saved = []
    with db.dbc() as conn:
        for key, value in (body or {}).items():
            if key not in db.ENV_MAP:
                continue
            val = str(value if value is not None else "").strip()
            if not val or val.startswith(MASK):
                continue  # empty or masked value was not edited
            if val == "-":
                val = ""  # a single dash clears the stored value
            try:
                db.set_setting(conn, key, val)
            except crypto.CryptoError as exc:
                raise HTTPException(status_code=503, detail=str(exc))
            saved.append(key)
    return {"ok": True, "saved": saved, "test_mode": billing.test_mode()}


@app.post("/api/account/delete")
def delete_account(body: DeleteAccountIn, response: Response, user: dict = Depends(require_user)):
    """Delete the account and its data after password and typed confirmation.

    Billing and payment records stay for accounting and tax. Everything else is removed.
    """
    if (body.confirm or "").strip().upper() != "DELETE":
        raise HTTPException(status_code=400, detail="Type DELETE to confirm.")
    with db.dbc() as conn:
        wait = db.rate_limit(conn, f"delete:{user['id']}", 5, 15 * 60)
        if wait:
            raise too_many(wait)
        if not auth.verify_password(body.password, user["password_hash"]):
            raise HTTPException(status_code=403, detail="Wrong password.")
        db.rate_clear(conn, f"delete:{user['id']}")
        posts = conn.execute(
            "SELECT media_file, thumb_file, media_object_key, thumb_object_key FROM posts WHERE user_id=?",
            (user["id"],)).fetchall()
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM posts WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM clients WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM ai_usage WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM video_usage WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM oauth_states WHERE user_id=?", (user["id"],))
        conn.execute("DELETE FROM users WHERE id=?", (user["id"],))
    for p in posts:
        for folder, f in ((db.MEDIA_DIR, p["media_file"]), (db.THUMB_DIR, p["thumb_file"])):
            if f:
                try:
                    (folder / f).unlink(missing_ok=True)
                except OSError:
                    pass
        for key in (p["media_object_key"], p["thumb_object_key"]):
            if key:
                storage.delete_object(key)
    response.delete_cookie("pp_session", path="/")
    return {"ok": True, "deleted": True,
            "kept": ["Billing and payment records (for accounting and tax)"],
            "message": "Your account and data are deleted. Billing records stay for accounting and tax."}


@app.post("/api/settings/master-code")
def apply_master_code(body: MasterCodeIn, request: Request, user: dict = Depends(require_user)):
    code = body.code.strip()
    if not code:
        raise HTTPException(status_code=400, detail="Enter the master code.")
    key = f"master:{user['id']}:{client_ip(request)}"
    wait = 0
    ok = False
    updated = None
    with db.dbc() as conn:
        wait = db.rate_limit(conn, key, auth.MASTER_LIMIT, auth.MASTER_WINDOW)
        if not wait:
            real = db.get_master_code(conn)
            import hmac as _hmac
            if real and _hmac.compare_digest(code, real):
                ok = True
                db.rate_clear(conn, key)
                conn.execute("UPDATE users SET is_owner=1, unlimited=1, plan='owner' WHERE id=?", (user["id"],))
                updated = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
    if wait:
        raise too_many(wait)
    if not ok:
        raise HTTPException(status_code=403, detail="That master code is not correct.")
    return {"user": auth.public_user(updated), "message": "Master code accepted. This account is now the owner with unlimited access."}


# ------------------------------------------------------------------ billing

@app.get("/api/billing/status")
def billing_status(user: dict = Depends(require_user)):
    cfg = billing.public_config()
    cfg["user"] = auth.public_user(user)
    return cfg


@app.post("/api/billing/checkout")
async def billing_checkout(body: CheckoutIn, request: Request, user: dict = Depends(require_user)):
    currency = body.currency.upper()
    plan_slug = (body.plan or "creator").strip().lower()
    if plan_slug not in plans.PAID_PLANS:
        raise HTTPException(status_code=400, detail="Choose the Creator or Business plan.")
    if currency not in ("NGN", "USD"):
        raise HTTPException(status_code=400, detail="Paystack supports NGN and USD. GBP/EUR via Paddle is coming soon.")
    if auth.is_unlimited(user):
        return {"already_unlimited": True, "message": "This account already has unlimited access."}
    plan_name = plans.PLANS[plan_slug]["name"]
    amount = billing.plan_price(plan_slug, currency)
    if billing.test_mode():
        msg = ("Test mode: Paystack keys are not set. Use 'Simulate payment' to test the paid flow."
               if billing.simulate_enabled() else
               "Paystack keys are not set on this server yet. Payments are not available right now.")
        return {"test_mode": True, "currency": currency, "amount": amount, "plan": plan_slug, "message": msg}
    provider: billing.PaystackProvider = billing.PROVIDERS["paystack"]  # type: ignore[assignment]
    base_url = str(request.base_url).rstrip("/")
    try:
        data = await run_in_threadpool(provider.create_checkout, user, currency, base_url, plan_slug)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    with db.dbc() as conn:
        conn.execute(
            "INSERT INTO payments(user_id, provider, reference, currency, amount, status, plan, created_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (user["id"], "paystack", data["reference"], currency, data["amount"], "pending", plan_slug, db.now_iso()),
        )
    return {"test_mode": False, "plan_name": plan_name, **data}


@app.post("/api/billing/simulate")
def billing_simulate(body: CheckoutIn, user: dict = Depends(require_user)):
    plan_slug = (body.plan or "creator").strip().lower()
    if plan_slug not in plans.PAID_PLANS:
        raise HTTPException(status_code=400, detail="Choose the Creator or Business plan.")
    try:
        with db.dbc() as conn:
            updated = billing.simulate_payment(conn, user, body.currency, plan_tier=plan_slug)
    except RuntimeError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=400, detail="Could not activate the account.")
    name = plans.plan_name(updated)
    return {"user": auth.public_user(updated), "message": f"Test payment accepted. {name} plan is active for 30 days."}


@app.get("/api/billing/verify")
def billing_verify(reference: str, user: dict = Depends(require_user)):
    if billing.test_mode():
        raise HTTPException(status_code=400, detail="Test mode: no real payment to verify.")
    with db.dbc() as conn:
        updated = billing.verify_and_activate(conn, reference.strip())
        if not updated:
            raise HTTPException(status_code=400, detail="Payment could not be verified. If you were charged, contact support.")
        if updated["id"] != user["id"]:
            # The reference belongs to another account; do not leak its state.
            current = dict(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
            return {"user": auth.public_user(current), "message": "Payment verified for its account."}
    name = plans.plan_name(updated)
    return {"user": auth.public_user(updated), "message": f"Payment verified. {name} plan is active."}


@app.post("/api/billing/webhook")
async def billing_webhook(request: Request):
    raw = await request.body()
    signature = request.headers.get("x-paystack-signature")
    if billing.test_mode():
        return JSONResponse({"ok": True, "note": "test mode: webhook ignored"}, status_code=200)
    with db.dbc() as conn:
        code, msg = billing.handle_webhook(conn, raw, signature)
    return JSONResponse({"ok": code == 200, "message": msg}, status_code=code)
