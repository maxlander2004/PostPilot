"""Caption / title / hashtag writer per platform.

A plain template always works. If an OpenAI-compatible AI key is set in
Settings, the template result is improved by the model; any AI error falls
back to the template silently.
"""
import hashlib
import json
import re

import httpx

import db
import ai
import templates
from trends import _tokens

SYSTEM_PROMPT = (
    "You write short-video social media copy for a small business. "
    "Reply ONLY with JSON with this shape: "
    '{"tiktok":{"caption":"...","hashtags":"#a #b"},"instagram":{"caption":"...","hashtags":"#a #b"},'
    '"youtube":{"title":"...","description":"...","hashtags":"#a #b"}}. '
    "Captions must fit the brand voice, mention the topic, include a call to action, "
    "and stay short: TikTok under 200 characters, Instagram under 400 characters, "
    "YouTube title under 90 characters, description under 400 characters. "
    "Hashtags: 4-6 relevant tags per platform as one space-separated string."
)


def _hashtags(client: dict, platform: str) -> str:
    niche = (client.get("niche") or "").strip()
    toks = _tokens(niche) or (["business"] if not niche else [])
    joined = "".join(toks[:3]) or "business"
    tags = [f"#{joined}", f"#{toks[0]}tips" if toks else "#smallbusiness"]
    if len(toks) > 1:
        tags.append(f"#{toks[1]}")
    name_tag = re.sub(r"[^a-z0-9]", "", (client.get("name") or "").lower())
    if name_tag:
        tags.append(f"#{name_tag}")
    tags.append({"tiktok": "#fyp", "instagram": "#reels", "youtube": "#shorts"}.get(platform, "#video"))
    tags.append("#smallbusiness")
    out, seen = [], set()
    for t in tags:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return " ".join(out[:6])


def _hook(style: str) -> str:
    s = (style or "").lower()
    if any(w in s for w in ("fun", "humor", "humour", "casual", "playful", "friendly")):
        return "Okay, this is worth 20 seconds:"
    if any(w in s for w in ("bold", "punchy", "hype", "energy", "confident")):
        return "Stop scrolling. This one matters:"
    if any(w in s for w in ("calm", "gentle", "warm", "caring")):
        return "Here is a small tip that helps:"
    if any(w in s for w in ("expert", "professional", "formal", "technical", "authoritative")):
        return "Here is what most people miss:"
    return "Quick tip:"


def _trim(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",.;:") + "..."


def template_copy(client: dict, trend_title: str, title: str, video_idea: str = "") -> dict:
    niche = (client.get("niche") or "").strip() or "your topic"
    brand = client.get("name") or "our business"
    sells = _trim(client.get("business_desc") or "", 90)
    hook = _hook(client.get("style") or "")
    topic = title or trend_title or f"{niche} tips"
    idea = _trim(video_idea or trend_title or topic, 120)
    cta_tiktok = "Follow for more."
    cta_ig = "Save this for later and follow for more."
    cta_yt = "Subscribe for more short videos."

    sell_line = f" {sells}" if sells else ""
    tt = _trim(f"{hook} {topic}. {idea}{sell_line} {cta_tiktok}", 190)
    ig = f"{hook} {topic}.\n\n{idea}{sell_line}\n\n{cta_ig}"
    yt_title = _trim(f"{topic} | {brand}", 90)
    yt_desc = f"{idea}\n\n{sell_line.strip()}\n\n{cta_yt}"

    return {
        "title": title or topic,
        "trend": trend_title or topic,
        "platforms": {
            "tiktok": {"caption": tt, "hashtags": _hashtags(client, "tiktok")},
            "instagram": {"caption": ig, "hashtags": _hashtags(client, "instagram")},
            "youtube": {"title": yt_title, "caption": _trim(idea, 180), "description": yt_desc,
                        "hashtags": _hashtags(client, "youtube")},
        },
        "source": "template",
    }


def _ai_copy_disabled(client: dict, trend_title: str, title: str, video_idea: str) -> dict | None:
    key = db.get_secret("ai_api_key")
    if not key:
        return None
    base = (db.get_secret("ai_base_url") or "https://api.openai.com/v1").rstrip("/")
    model = db.get_secret("ai_model") or "gpt-4o-mini"
    prompt = (
        f"Business: {client.get('name')}\nSells: {client.get('business_desc')}\n"
        f"Topic/niche: {client.get('niche')}\nWriting style and voice: {client.get('style')}\n"
        f"Trend being used: {trend_title}\nVideo title: {title}\nVideo idea: {video_idea}\n"
        "Write platform copy now."
    )
    try:
        r = httpx.post(
            base + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                "temperature": 0.8,
                "response_format": {"type": "json_object"},
            },
            timeout=35,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
        data = json.loads(content)
        out = template_copy(client, trend_title, title, video_idea)  # start from template, then overlay AI
        for platform in ("tiktok", "instagram", "youtube"):
            got = data.get(platform) or {}
            if not isinstance(got, dict):
                continue
            for field in ("title", "caption", "description", "hashtags"):
                val = got.get(field)
                if isinstance(val, str) and val.strip():
                    out["platforms"][platform][field] = val.strip()
        out["source"] = f"ai:{model}"
        return out
    except Exception:
        return None


def write_copy(client: dict, trend_title: str = "", title: str = "", video_idea: str = "",
               template_name: str | None = None, user=None) -> dict:
    try:
        result = ai.generate_script(client, trend_title, title, video_idea,
                                    template_name=template_name, user=user)
        if result:
            return result
    except Exception:
        pass
    tmpl = templates.pick_template(client, template_name)
    return template_copy(client, trend_title, title, video_idea)
