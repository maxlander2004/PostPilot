"""Pexels stock footage search.

Stays off unless PEXELS_API_KEY is set. Never scrapes; uses the official API.
"""
from __future__ import annotations

import httpx

import db

PEXELS_VIDEO_SEARCH = "https://api.pexels.com/videos/search"


def api_key() -> str:
    return db.get_secret("pexels_api_key")


def available() -> bool:
    return bool(api_key())


def search_videos(query: str, per_page: int = 6) -> list[dict]:
    key = api_key()
    if not key or not query:
        return []
    try:
        r = httpx.get(
            PEXELS_VIDEO_SEARCH,
            params={"query": query, "per_page": per_page, "orientation": "portrait"},
            headers={"Authorization": key, "User-Agent": "PostPilot/1.0"},
            timeout=15,
        )
        r.raise_for_status()
        data = r.json() or {}
    except Exception:
        return []
    out = []
    for v in (data.get("videos") or []):
        files = v.get("video_files") or []
        # pick smallest HD-ish mp4
        pick = None
        for f in files:
            if (f.get("file_type") or "").startswith("video") and f.get("link"):
                if pick is None or (f.get("width") or 0) <= (pick.get("width") or 9999):
                    pick = f
        if not pick:
            continue
        out.append({
            "id": v.get("id"),
            "url": pick.get("link"),
            "width": pick.get("width"),
            "height": pick.get("height"),
            "duration": v.get("duration"),
            "user": (v.get("user") or {}).get("name"),
            "page": v.get("url"),
            "credit": "Footage from Pexels",
        })
    return out


def search_for_template(template_name: str, extra: str = "") -> list[dict]:
    import templates

    t = templates.get_template(template_name)
    words = list(t.get("search_words") or [])
    if extra:
        words = [extra] + words
    results = []
    seen = set()
    for w in words:
        for v in search_videos(w):
            if v["url"] in seen:
                continue
            seen.add(v["url"])
            results.append(v)
            if len(results) >= 8:
                return results
    return results