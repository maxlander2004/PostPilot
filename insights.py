"""Calendar and weekly report helpers.

Both are light database reads (no AI, no external calls) so they stay cheap on
the free server. All dates are UTC.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import db

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def month_bounds(month: str) -> tuple[str, str]:
    """Return (start_iso, end_iso) for YYYY-MM. Raise ValueError when bad."""
    text = (month or "").strip()
    if not MONTH_RE.match(text):
        raise ValueError("Use a month like 2026-12.")
    year, mon = map(int, text.split("-"))
    start = datetime(year, mon, 1, tzinfo=timezone.utc)
    if mon == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, mon + 1, 1, tzinfo=timezone.utc)
    return _fmt(start), _fmt(end)


def calendar(conn, user_id: int, client_id: int | None = None, month: str = "") -> dict:
    """Group scheduled, posted and failed posts by day for one month."""
    chosen = (month or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m")
    start, end = month_bounds(chosen)  # validates
    sql = (
        "SELECT p.*, c.name AS client_name FROM posts p "
        "LEFT JOIN clients c ON c.id = p.client_id "
        "WHERE p.user_id=? AND p.status IN ('scheduled','due','published','posted_manual','failed')"
    )
    args: list = [user_id]
    if client_id is not None:
        sql += " AND p.client_id=?"
        args.append(client_id)
    rows = conn.execute(sql, args).fetchall()
    days: dict[str, list[dict]] = {}
    for row in rows:
        p = dict(row)
        status = p.get("status") or ""
        if status in ("scheduled", "due"):
            when = p.get("scheduled_at") or p.get("created_at")
            bucket = "scheduled"
        elif status in ("published", "posted_manual"):
            when = p.get("published_at") or p.get("created_at")
            bucket = "posted"
        else:
            when = p.get("scheduled_at") or p.get("created_at")
            bucket = "failed"
        if not when or when[:7] != chosen:
            continue
        day = when[:10]
        days.setdefault(day, []).append({
            "id": p["id"],
            "client_id": p["client_id"],
            "client_name": p.get("client_name") or "",
            "title": p.get("title") or "",
            "platform": p.get("platform") or "",
            "status": status,
            "bucket": bucket,
            "at": when,
            "error": p.get("error") or "",
        })
    for items in days.values():
        items.sort(key=lambda x: (x.get("at") or "", x.get("id") or 0))
    return {
        "month": chosen,
        "days": days,
        "total": sum(len(v) for v in days.values()),
        "start": start,
        "end": end,
    }


def _loads(raw, default):
    try:
        val = json.loads(raw) if raw else default
        return val if isinstance(val, type(default)) else default
    except (ValueError, TypeError):
        return default


def _parse_start(start: str) -> datetime:
    text = (start or "").strip()
    if not text:
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        return today - timedelta(days=6)
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("Use a week start date like 2026-12-07.")


def weekly_report(conn, user_id: int, client: dict, start: str = "") -> dict:
    """Simple 7-day report for one client."""
    start_dt = _parse_start(start)
    end_dt = start_dt + timedelta(days=7)
    start_iso, end_iso = _fmt(start_dt), _fmt(end_dt)
    rows = conn.execute(
        "SELECT * FROM posts WHERE user_id=? AND client_id=?", (user_id, client["id"])
    ).fetchall()
    posts = [dict(r) for r in rows]

    def in_week(value) -> bool:
        return bool(value) and start_iso <= str(value) < end_iso

    week_posts = [p for p in posts if in_week(p.get("created_at"))]
    posts_made = len(week_posts)
    videos_made = sum(1 for p in week_posts if p.get("media_file") or p.get("media_object_key"))
    posts_failed = sum(1 for p in week_posts if (p.get("status") or "") == "failed")

    top = None
    top_views = 0
    for p in posts:
        if (p.get("status") or "") not in ("published", "posted_manual"):
            continue
        if not (in_week(p.get("published_at")) or in_week(p.get("created_at"))):
            continue
        stats = _loads(p.get("stats"), {})
        try:
            views = int(stats.get("views") or 0)
        except (TypeError, ValueError):
            views = 0
        if views > top_views:
            top_views = views
            top = {
                "id": p["id"],
                "title": p.get("title") or "",
                "platform": p.get("platform") or "",
                "views": views,
                "likes": int(stats.get("likes") or 0),
                "comments": int(stats.get("comments") or 0),
                "published_at": p.get("published_at") or p.get("created_at"),
            }

    name = client.get("name") or "this client"
    if posts_made == 0:
        summary = f"No posts were made for {name} this week."
    else:
        summary = (
            f"{name}: {posts_made} post{'s' if posts_made != 1 else ''} made, "
            f"{videos_made} video{'s' if videos_made != 1 else ''} made, "
            f"{posts_failed} failed."
        )
    if top:
        summary += f" Top post: \"{top['title']}\" with {top['views']:,} views."
    else:
        summary += " Views data is not available yet. Connect an account and tap Refresh stats to see the top post."

    return {
        "client_id": client["id"],
        "client_name": name,
        "start": start_dt.strftime("%Y-%m-%d"),
        "end": (end_dt - timedelta(days=1)).strftime("%Y-%m-%d"),
        "posts_made": posts_made,
        "videos_made": videos_made,
        "posts_failed": posts_failed,
        "top_post": top,
        "summary": summary,
    }
