"""Optional external browser render worker behind BROWSER_RENDER_URL.

Free Render servers have 512 MB RAM and 0.1 CPU, so a headless browser will
not run there. When BROWSER_RENDER_URL is set, the app sends the render job to
that worker and waits for the MP4. When it is not set, the app uses its own
ffmpeg route. No browser package is installed on the main server.

Worker contract (POST multipart/form-data to BROWSER_RENDER_URL):
  file            input clip (video/mp4 or similar)
  title           title card text
  caption         caption text
  duration        seconds (15-30)
  bpm             beat tempo
  beat_cuts       "true" or "false"
  template        template name or empty
  voiceover_text  spoken text or empty
  voice           Kokoro voice name or empty
Response: 200 with the finished video/mp4 bytes in the body.
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx


class RenderWorkerError(RuntimeError):
    pass


def worker_url() -> str:
    return (os.environ.get("BROWSER_RENDER_URL") or "").strip().rstrip("/")


def available() -> bool:
    return bool(worker_url())


def mode() -> str:
    return "browser worker" if available() else "server ffmpeg"


def render_video(
    input_path: Path,
    title: str,
    caption: str,
    duration: float,
    bpm: int,
    beat_cuts: bool,
    template: str = "",
    voiceover_text: str = "",
    voice: str = "",
    timeout: int = 240,
) -> bytes:
    """Send the render job to the worker and return the MP4 bytes."""
    url = worker_url()
    if not url:
        raise RenderWorkerError("BROWSER_RENDER_URL is not set.")
    try:
        with open(input_path, "rb") as fh:
            r = httpx.post(
                url,
                data={
                    "title": title or "",
                    "caption": caption or "",
                    "duration": f"{float(duration or 20):.2f}",
                    "bpm": str(int(bpm or 120)),
                    "beat_cuts": "true" if beat_cuts else "false",
                    "template": template or "",
                    "voiceover_text": voiceover_text or "",
                    "voice": voice or "",
                },
                files={"file": (Path(input_path).name, fh, "video/mp4")},
                timeout=timeout,
            )
        if r.status_code >= 300:
            raise RenderWorkerError(f"Render worker failed ({r.status_code}).")
        data = r.content or b""
        if len(data) < 1024:
            raise RenderWorkerError("Render worker returned no video.")
        return data
    except RenderWorkerError:
        raise
    except Exception as exc:
        raise RenderWorkerError(f"Render worker error: {type(exc).__name__}.")
