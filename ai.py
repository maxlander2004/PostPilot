"""AI script writer.

Uses the existing AI_* env vars as Gemini first, then GROQ_API_KEY, then the
plain template. Tracks a monthly per-user counter to enforce usage limits.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone

import httpx

import db
import plans
import templates

GEMINI_BASE_DEFAULT = "https://generativelanguage.googleapis.com/v1beta/openai"
GROQ_BASE = "https://api.groq.com/openai/v1"
GROQ_MODEL_DEFAULT = "llama-3.1-8b-instant"
AI_MODEL_DEFAULT = "gemini-2.0-flash"

SYSTEM_PROMPT = (
    "You write short vertical video scripts for a small business. "
    "Reply ONLY with JSON with this shape: "
    '{"hook":"...","script":"...","scenes":[{"title":"...","visual":"...","line":"..."}],'
    '"cta":"...","platforms":{"tiktok":{"caption":"...","hashtags":"#a #b"},'
    '"instagram":{"caption":"...","hashtags":"#a #b"},'
    '"youtube":{"title":"...","description":"...","hashtags":"#a #b"}}}. '
    "hook: one punchy opening line. script: the full spoken voiceover (40-90 words). "
    "scenes: exactly the requested number, each with a short title, a visual cue and the line spoken. "
    "cta: one short call to action. Captions short per platform."
)


def ai_available() -> bool:
    """True when an AI provider key is configured (Gemini or Groq)."""
    return bool(_gemini_creds() or _groq_creds())


def monthly_limit(user=None) -> int | None:
    """Monthly AI script limit for a user's plan. None means unlimited (owner)."""
    if isinstance(user, dict):
        lim = plans.plan_limits(user)
        return None if lim is None else lim["ai"]
    uid = _user_id(user)
    if uid:
        with db.dbc() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row:
            lim = plans.plan_limits(dict(row))
            return None if lim is None else lim["ai"]
    return plans.PLANS["free"]["ai"]


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def current_usage(user_id: int | None) -> int:
    if not user_id:
        return 0
    with db.dbc() as conn:
        row = conn.execute(
            "SELECT count FROM ai_usage WHERE user_id=? AND month=?", (user_id, _month_key())
        ).fetchone()
    return int(row["count"]) if row else 0


def increment_usage(user_id: int | None) -> int:
    if not user_id:
        return 0
    month = _month_key()
    with db.dbc() as conn:
        conn.execute(
            "INSERT INTO ai_usage(user_id, month, count) VALUES(?,?,1) "
            "ON CONFLICT(user_id, month) DO UPDATE SET count=count+1",
            (user_id, month),
        )
        row = conn.execute(
            "SELECT count FROM ai_usage WHERE user_id=? AND month=?", (user_id, month)
        ).fetchone()
    return int(row["count"]) if row else 0


def within_limit(user=None) -> bool:
    uid = _user_id(user)
    if not uid:
        return True
    limit = monthly_limit(user)
    if limit is None:
        return True
    return current_usage(uid) < limit


def _user_id(user) -> int | None:
    if user is None:
        return None
    if isinstance(user, dict):
        return user.get("id")
    try:
        return int(user)
    except (TypeError, ValueError):
        return None


def _gemini_creds() -> tuple[str, str, str] | None:
    key = db.get_secret("ai_api_key")
    if not key:
        return None
    base = (db.get_secret("ai_base_url") or GEMINI_BASE_DEFAULT).rstrip("/")
    model = db.get_secret("ai_model") or AI_MODEL_DEFAULT
    return key, base, model


def _groq_creds() -> tuple[str, str, str] | None:
    key = db.get_secret("groq_api_key")
    if not key:
        return None
    return key, GROQ_BASE, GROQ_MODEL_DEFAULT


def _call_openai(base: str, key: str, model: str, prompt: str) -> dict | None:
    try:
        r = httpx.post(
            base + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": prompt}],
                "temperature": 0.8,
                "response_format": {"type": "json_object"},
            },
            timeout=40,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
        data = json.loads(content)
        if not isinstance(data, dict):
            return None
        return data
    except Exception:
        return None


def _template_script(client, trend_title, title, video_idea, tmpl) -> dict:
    niche = (client.get("niche") or "").strip() or "your topic"
    brand = client.get("name") or "our business"
    hook_style = tmpl.get("hook_style", "expert")
    hook = templates.hook_for(hook_style)
    topic = title or trend_title or f"{niche} tips"
    idea = (video_idea or trend_title or topic).strip()
    scenes = []
    for i in range(int(tmpl.get("scene_count", 4))):
        scenes.append({
            "title": f"Scene {i + 1}",
            "visual": tmpl.get("search_words", [""])[i % max(1, len(tmpl.get("search_words", [""])))] if tmpl.get("search_words") else "visual",
            "line": idea if i == 0 else f"Tip {i}: {topic}",
        })
    cta = "Follow for more."
    script = f"{hook} {topic}. {idea}. {cta}"
    # platform copy via copywriter template style
    import copywriter

    base = copywriter.template_copy(client, trend_title, title, video_idea)
    base["hook"] = hook
    base["script"] = script
    base["scenes"] = scenes
    base["cta"] = cta
    base["template"] = tmpl.get("name")
    base["voice"] = tmpl.get("voice")
    base["source"] = "template"
    return base


def generate_script(client, trend_title="", title="", video_idea="", template_name=None, user=None) -> dict:
    client = client or {}
    tmpl = templates.pick_template(client, template_name)
    uid = _user_id(user)

    # Usage cap: if over the plan limit, skip AI entirely.
    ai_allowed = within_limit(user if isinstance(user, dict) else uid)

    trend_title = trend_title or ""
    title = title or ""
    video_idea = video_idea or ""

    prompt = (
        f"Business: {client.get('name')}\nSells: {client.get('business_desc')}\n"
        f"Topic/niche: {client.get('niche')}\nWriting style and voice: {client.get('style')}\n"
        f"Trend being used: {trend_title}\nVideo title: {title}\nVideo idea: {video_idea}\n"
        f"Template: {tmpl.get('label')} ({tmpl.get('hook_style')} hook, {tmpl.get('scene_count')} scenes)\n"
        f"Hook style: {tmpl.get('hook_style')}\nScene count: {tmpl.get('scene_count')}\n"
        "Write the script now."
    )

    data = None
    source = None
    if ai_allowed:
        # Gemini first
        creds = _gemini_creds()
        if creds:
            key, base, model = creds
            data = _call_openai(base, key, model, prompt)
            if data is not None:
                source = f"gemini:{model}"
        # Groq fallback
        if data is None:
            creds = _groq_creds()
            if creds:
                key, base, model = creds
                data = _call_openai(base, key, model, prompt)
                if data is not None:
                    source = f"groq:{model}"

    if data is not None:
        # normalize
        import copywriter

        out = copywriter.template_copy(client, trend_title, title, video_idea)
        hook = data.get("hook")
        if isinstance(hook, str) and hook.strip():
            out["hook"] = hook.strip()
        script = data.get("script")
        if isinstance(script, str) and script.strip():
            out["script"] = script.strip()
        scenes = data.get("scenes")
        if isinstance(scenes, list):
            norm = []
            for s in scenes:
                if isinstance(s, dict):
                    norm.append({
                        "title": str(s.get("title") or "").strip(),
                        "visual": str(s.get("visual") or "").strip(),
                        "line": str(s.get("line") or s.get("text") or "").strip(),
                    })
                elif isinstance(s, str):
                    norm.append({"title": "", "visual": "", "line": s.strip()})
            if norm:
                out["scenes"] = norm[: int(tmpl.get("scene_count", len(norm)))]
        cta = data.get("cta")
        if isinstance(cta, str) and cta.strip():
            out["cta"] = cta.strip()
        for platform in ("tiktok", "instagram", "youtube"):
            got = data.get("platforms", {}).get(platform) if isinstance(data.get("platforms"), dict) else data.get(platform)
            if isinstance(got, dict):
                for field in ("title", "caption", "description", "hashtags"):
                    val = got.get(field)
                    if isinstance(val, str) and val.strip():
                        out["platforms"][platform][field] = val.strip()
        out["template"] = tmpl.get("name")
        out["voice"] = tmpl.get("voice")
        out["source"] = source
        if uid and source:
            increment_usage(uid)
        if not out.get("hook"):
            out["hook"] = templates.hook_for(tmpl.get("hook_style", "expert"))
        if not out.get("script"):
            out["script"] = (out.get("hook", "") + " " + (title or trend_title)).strip()
        if not out.get("cta"):
            out["cta"] = "Follow for more."
        if not out.get("scenes"):
            out["scenes"] = []
        return out

    # Template fallback
    result = _template_script(client, trend_title, title, video_idea, tmpl)
    if uid and not ai_allowed:
        result["limit_reached"] = True
    return result


# Back-compat alias used by copywriter
def write_script(*a, **kw):
    return generate_script(*a, **kw)