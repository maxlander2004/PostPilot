"""Auto publish due posts with retry and backoff.

Called by POST /api/cron/publish (protected by CRON_SECRET). Safe to call
every minute: each due post is claimed with one atomic UPDATE, so two calls
cannot publish the same post twice. A failed post is retried with growing
wait times and the error is saved on the post row.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import db
import social

MAX_ATTEMPTS = 4  # first try + 3 retries
BACKOFF_SECONDS = (60, 300, 900)  # wait after attempt 1, 2, 3


def _iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_failure(conn, post_id: int, attempts: int, error: str, retry: bool = True) -> dict:
    new_attempts = attempts + 1
    err = (error or "Publish failed.")[:500]
    if not retry or new_attempts >= MAX_ATTEMPTS:
        conn.execute(
            "UPDATE posts SET status='failed', error=?, attempts=?, next_attempt_at=NULL, claimed_at=NULL WHERE id=?",
            (err, new_attempts, post_id),
        )
        return {"id": post_id, "status": "failed", "error": err, "attempts": new_attempts}
    delay = BACKOFF_SECONDS[min(new_attempts - 1, len(BACKOFF_SECONDS) - 1)]
    next_at = _iso(delay)
    conn.execute(
        "UPDATE posts SET status='due', error=?, attempts=?, next_attempt_at=?, claimed_at=NULL WHERE id=?",
        (err, new_attempts, next_at, post_id),
    )
    return {"id": post_id, "status": "retrying", "error": err, "attempts": new_attempts,
            "next_attempt_at": next_at}


def _publish_one(post_id: int) -> dict:
    with db.dbc() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not row:
            return {"id": post_id, "status": "failed", "error": "Post not found.", "attempts": 0}
        post = dict(row)
        attempts = int(post.get("attempts") or 0)
        c_row = conn.execute("SELECT * FROM clients WHERE id=?", (post["client_id"],)).fetchone()
        u_row = conn.execute("SELECT * FROM users WHERE id=?", (post["user_id"],)).fetchone()
        if not c_row or not u_row:
            return _record_failure(conn, post_id, attempts, "Client or owner account is missing.", retry=False)
        try:
            res = social.publish(conn, post, dict(c_row), dict(u_row))
        except Exception as exc:
            res = {"ok": False, "tray": False, "post_id": None,
                   "error": f"Publish error: {type(exc).__name__}: {exc}"}
        if res.get("ok"):
            conn.execute(
                "UPDATE posts SET status='published', published_at=?, platform_post_id=?, error=NULL, "
                "attempts=attempts+1, next_attempt_at=NULL, claimed_at=NULL WHERE id=?",
                (db.now_iso(), res.get("post_id") or "", post_id),
            )
            return {"id": post_id, "status": "published", "error": None, "attempts": attempts + 1}
        if res.get("tray"):
            err = (res.get("error") or "Moved to the Ready to post tray.")[:500]
            conn.execute(
                "UPDATE posts SET status='ready_to_post', error=?, published_at=NULL, "
                "next_attempt_at=NULL, claimed_at=NULL WHERE id=?",
                (err, post_id),
            )
            return {"id": post_id, "status": "ready_to_post", "error": err, "attempts": attempts}
        return _record_failure(conn, post_id, attempts, res.get("error") or "Publish failed.")


def run() -> dict:
    """Publish every due post once. Returns a small summary without secrets."""
    now = db.now_iso()
    with db.dbc() as conn:
        rows = conn.execute(
            "SELECT id FROM posts WHERE status IN ('scheduled','due') "
            "AND scheduled_at IS NOT NULL AND scheduled_at <= ? "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "ORDER BY scheduled_at ASC, id ASC",
            (now, now),
        ).fetchall()
        ids = [r["id"] for r in rows]

    summary = {"ok": True, "processed": 0, "published": 0, "retrying": 0, "failed": 0, "tray": 0,
               "details": []}
    counts = {"published": "published", "retrying": "retrying", "failed": "failed", "ready_to_post": "tray"}
    for post_id in ids:
        claimed = False
        with db.dbc() as conn:
            cur = conn.execute(
                "UPDATE posts SET status='publishing', claimed_at=? "
                "WHERE id=? AND status IN ('scheduled','due') "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?)",
                (db.now_iso(), post_id, db.now_iso()),
            )
            claimed = cur.rowcount == 1
        if not claimed:
            continue  # another call got it first
        summary["processed"] += 1
        result = _publish_one(post_id)
        key = counts.get(result.get("status"))
        if key:
            summary[key] += 1
        summary["details"].append(result)
    return summary
