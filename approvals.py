"""Approval links: read-only share pages with Approve / Request changes.

A token is 32 random bytes from secrets.token_urlsafe (about 43 characters).
It can be revoked (old link stops working) and replaced with a new token.
Public responses contain only the post preview and the answer, never account
details, API keys or the owner's other data.
"""
from __future__ import annotations

import json
import secrets

import db
import storage

ACTIONS = {
    "approve": "approved", "approved": "approved", "yes": "approved",
    "changes": "changes", "request_changes": "changes", "request-changes": "changes",
    "changes_requested": "changes", "no": "changes",
}


class ApprovalError(ValueError):
    pass


def new_token() -> str:
    return secrets.token_urlsafe(32)


def approval_summary(post: dict) -> dict:
    active = bool(post.get("approval_token") and not post.get("approval_revoked"))
    return {
        "link_active": active,
        "status": post.get("approval_status") or "none",
        "note": post.get("approval_note") or "",
        "decided_at": post.get("approval_decided_at"),
        "token": post.get("approval_token") if active else "",
    }


def public_approval(post: dict) -> dict:
    return {
        "link_active": bool(post.get("approval_token") and not post.get("approval_revoked")),
        "status": post.get("approval_status") or "pending",
        "note": post.get("approval_note") or "",
        "decided_at": post.get("approval_decided_at"),
    }


def _loads(raw, default):
    try:
        val = json.loads(raw) if raw else default
        return val if isinstance(val, type(default)) else default
    except (ValueError, TypeError):
        return default


def public_post(post: dict, client_name: str | None) -> dict:
    """Safe preview of a post for the no-login approval page."""
    media_url = None
    thumb_url = None
    if storage.configured():
        if post.get("media_object_key"):
            media_url = storage.presigned_get(post["media_object_key"]) or None
        if post.get("thumb_object_key"):
            thumb_url = storage.presigned_get(post["thumb_object_key"]) or None
    if not media_url and post.get("media_file"):
        media_url = f"/media/{post['media_file']}"
    if not thumb_url and post.get("thumb_file"):
        thumb_url = f"/thumbs/{post['thumb_file']}"
    return {
        "title": post.get("title") or "",
        "platform": post.get("platform") or "",
        "caption": post.get("caption") or "",
        "hashtags": post.get("hashtags") or "",
        "description": post.get("description") or "",
        "copy": _loads(post.get("copy_json"), {}),
        "media_url": media_url,
        "thumb_url": thumb_url,
        "duration": post.get("duration"),
        "status": post.get("status") or "",
        "scheduled_at": post.get("scheduled_at"),
        "published_at": post.get("published_at"),
        "client_name": client_name or "",
    }


def find_post(conn, token: str) -> tuple[dict, str]:
    """Find the post behind an active approval token."""
    raw = (token or "").strip()
    if not raw:
        raise ApprovalError("This approval link is not valid or was revoked.")
    row = conn.execute(
        "SELECT p.*, c.name AS client_name FROM posts p LEFT JOIN clients c ON c.id = p.client_id "
        "WHERE p.approval_token=? AND p.approval_revoked=0",
        (raw,),
    ).fetchone()
    if not row:
        raise ApprovalError("This approval link is not valid or was revoked.")
    data = dict(row)
    return data, data.get("client_name") or ""


def decide(conn, token: str, action: str, note: str = "") -> tuple[dict, str]:
    """Save the client's answer. Raises ApprovalError when token/action is bad."""
    status = ACTIONS.get((action or "").strip().lower())
    if not status:
        raise ApprovalError("Choose Approve or Request changes.")
    post, client_name = find_post(conn, token)
    clean_note = (note or "").strip()[:500]
    conn.execute(
        "UPDATE posts SET approval_status=?, approval_note=?, approval_decided_at=? WHERE id=?",
        (status, clean_note, db.now_iso(), post["id"]),
    )
    updated = dict(conn.execute(
        "SELECT p.*, c.name AS client_name FROM posts p LEFT JOIN clients c ON c.id = p.client_id WHERE p.id=?",
        (post["id"],),
    ).fetchone())
    return updated, client_name
