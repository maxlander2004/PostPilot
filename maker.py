"""Vertical short-video maker: ffmpeg trim/crop to 1080x1920, title card,
caption overlay, beat-synced cuts and free music (built-in beat or a downloaded track).

ffmpeg is found from PATH or the static binary shipped by imageio-ffmpeg.
Text overlays are rendered to PNG with Pillow so no system fonts are needed.
"""
import array
import math
import os
import re
import shutil
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import db

W, H, FPS = 1080, 1920, 30
FFMPEG_CACHE: str | None = None


class MakerError(RuntimeError):
    pass


def find_ffmpeg() -> str:
    global FFMPEG_CACHE
    if FFMPEG_CACHE and Path(FFMPEG_CACHE).exists():
        return FFMPEG_CACHE
    cand = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg")
    if cand and Path(cand).exists():
        FFMPEG_CACHE = cand
        return cand
    try:
        import imageio_ffmpeg
        cand = imageio_ffmpeg.get_ffmpeg_exe()
        if cand and Path(cand).exists():
            FFMPEG_CACHE = cand
            return cand
    except Exception:
        pass
    raise MakerError("ffmpeg is not available. Install ffmpeg or `pip install imageio-ffmpeg`.")


def run_ffmpeg(args: list[str], timeout: int = 240) -> subprocess.CompletedProcess:
    cmd = [find_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-4:]
        raise MakerError("ffmpeg failed: " + " | ".join(tail))
    return proc


def probe(path: Path) -> dict:
    cmd = [find_ffmpeg(), "-hide_banner", "-i", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    text = proc.stderr or ""
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    duration = 0.0
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return {
        "duration": duration,
        "has_audio": "Audio:" in text,
        "has_video": "Video:" in text,
    }


# ---------------------------------------------------------------- text PNGs

def _font(size: int):
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    lines: list[str] = []
    for para in (text or "").splitlines() or [""]:
        cur = ""
        for word in para.split():
            trial = (cur + " " + word).strip()
            if not cur or draw.textlength(trial, font=font) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return [ln for ln in lines if ln] or [""]


def _vgrad(stops) -> Image.Image:
    """Vertical alpha gradient (1 px wide, scaled to full frame)."""
    col = Image.new("L", (1, H))
    col.putdata([max(0, min(255, int(stops(y)))) for y in range(H)])
    return col.resize((W, H))


def make_title_png(title: str, out_path: Path) -> None:
    title = (title or "PostPilot").strip()[:140]
    img = Image.new("RGBA", (W, H), (13, 10, 43, 255))
    alpha = _vgrad(lambda y: 235 - 80 * abs((y / H) - 0.42))
    img.putalpha(alpha)
    d = ImageDraw.Draw(img)
    size = 64
    lines: list[str] = []
    for size in (132, 120, 108, 96, 86, 76, 68, 60, 52):
        font = _font(size)
        lines = _wrap(d, title.upper(), font, 920)
        lh = int(size * 1.14)
        if len(lines) <= 5 and len(lines) * lh <= 820:
            break
    lh = int(size * 1.14)
    total = len(lines) * lh
    top = 820 - total // 2
    # accent bar
    d.rounded_rectangle([W // 2 - 78, top - 74, W // 2 + 78, top - 62], radius=6, fill=(139, 92, 246, 255))
    for i, line in enumerate(lines):
        w = d.textlength(line, font=font)
        d.text(((W - w) / 2, top + i * lh), line, font=font, fill=(255, 255, 255, 255),
               stroke_width=max(2, size // 40), stroke_fill=(13, 10, 43, 255))
    img.save(out_path)


def make_caption_png(text: str, out_path: Path) -> None:
    text = (text or "").strip()[:260]
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    alpha = _vgrad(lambda y: 0 if y < 1080 else 215 * ((y - 1080) / (H - 1080)) ** 1.25)
    img.putalpha(alpha)
    if not text:
        img.save(out_path)
        return
    d = ImageDraw.Draw(img)
    font = _font(52)
    lines: list[str] = []
    for size in (68, 62, 56, 50, 46, 42, 38):
        font = _font(size)
        lines = _wrap(d, text, font, 930)
        lh = int(size * 1.2)
        if len(lines) <= 5 and len(lines) * lh <= 540:
            break
    lh = int(size * 1.2)
    bottom = 1700
    top = bottom - len(lines) * lh
    for i, line in enumerate(lines):
        w = d.textlength(line, font=font)
        d.text(((W - w) / 2, top + i * lh), line, font=font, fill=(255, 255, 255, 255),
               stroke_width=3, stroke_fill=(0, 0, 0, 235))
    img.save(out_path)


# ---------------------------------------------------------------- voiceover (Kokoro)

def kokoro_available() -> bool:
    try:
        import kokoro  # noqa: F401
        return True
    except Exception:
        return False


def make_voiceover(text: str, voice: str = "af_heart", out_path: Path | None = None,
                   work_dir: Path | None = None) -> dict:
    """Generate a voiceover WAV and word timings with Kokoro. Returns ok=False on failure."""
    text = (text or "").strip()
    if not text:
        return {"ok": False, "audio_path": None, "duration": 0.0, "timings": [], "error": "empty text"}
    if not kokoro_available():
        return {"ok": False, "audio_path": None, "duration": 0.0, "timings": [], "error": "kokoro not available"}
    work_dir = work_dir or db.WORK_DIR
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_path or (work_dir / "voiceover.wav")
    voice = voice or "af_heart"
    try:
        import numpy as np
        import wave as _wave
        from kokoro import KPipeline

        lang = "a" if voice[:2] in ("af", "am") else "a"
        pipe = KPipeline(lang_code=lang)
        timings = []
        audio_chunks = []
        cursor = 0.0
        # Generate per sentence-ish chunks to capture timings; Kokoro yields (graphemes, phonemes, audio).
        generator = pipe(text, voice=voice, speed=1.0)
        sr = 24000
        for _g, _p, audio in generator:
            arr = np.asarray(audio)
            audio_chunks.append(arr)
            # Kokoro does not always give word timings; approximate by splitting text.
        if not audio_chunks:
            return {"ok": False, "audio_path": None, "duration": 0.0, "timings": [], "error": "no audio"}
        full = np.concatenate(audio_chunks)
        # Write WAV with stdlib wave (no soundfile dependency).
        pcm = np.clip(full, -1.0, 1.0)
        pcm = (pcm * 32767.0).astype("<i2")
        with _wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        duration = len(full) / sr
        # Approximate word timings by distributing duration across words.
        words = text.split()
        if words:
            per = duration / len(words)
            for i, w in enumerate(words):
                timings.append({"word": w, "start": round(i * per, 3), "end": round((i + 1) * per, 3)})
        return {"ok": True, "audio_path": out_path, "duration": duration, "timings": timings, "voice": voice}
    except Exception as exc:
        return {"ok": False, "audio_path": None, "duration": 0.0, "timings": [], "error": str(exc)}


# ---------------------------------------------------------------- audio

def make_beat(bpm: int, seconds: float, out_path: Path) -> None:
    """Generate a simple free beat (kick + hi-hat) as a WAV file."""
    sr = 44100
    n = int(sr * seconds)
    buf = [0.0] * n
    beat_len = 60.0 / max(60, min(180, bpm))
    kick_n = int(0.16 * sr)
    hat_n = int(0.05 * sr)
    t_kick = [i / sr for i in range(kick_n)]
    for k in range(kick_n):
        t = t_kick[k]
        env = math.exp(-t * 22)
        freq = 55 + 110 * math.exp(-t * 35)
        buf[k] = 0.9 * env * math.sin(2 * math.pi * freq * t)
    t_hat = [i / sr for i in range(hat_n)]
    for k in range(hat_n):
        t = t_hat[k]
        noise = math.sin(k * 12.9898) * 43758.5453
        noise = (noise - math.floor(noise)) * 2 - 1
        buf[k] += 0.12 * math.exp(-t * 70) * noise

    step = int(beat_len * sr)
    idx = 0
    b = 0
    while idx < n:
        if b % 2 == 1:  # pitch-down kick on off-beats for a little groove
            for k in range(kick_n):
                if idx + k < n:
                    t = t_kick[k]
                    buf[idx + k] = 0.45 * math.exp(-t * 30) * math.sin(2 * math.pi * (45 + 60 * math.exp(-t * 30)) * t)
        idx += step
        b += 1
    off = int(step / 2)
    while off < n:
        for k in range(hat_n):
            if off + k < n:
                t = t_hat[k]
                noise = math.sin(k * 78.233) * 31517.123
                noise = (noise - math.floor(noise)) * 2 - 1
                buf[off + k] += 0.22 * math.exp(-t * 70) * noise
        off += step

    peak = max(1e-6, max(abs(x) for x in buf))
    gain = 0.85 / peak
    samples = array.array("h", [int(max(-1, min(1, x * gain)) * 32767) for x in buf])
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


def download_music(url: str, out_path: Path) -> bool:
    """Download music from a public URL. Redirects are checked one by one."""
    import httpx

    import net

    max_bytes = 20 * 1024 * 1024
    try:
        current = net.validate_public_url(url)
    except net.UnsafeURLError:
        return False
    if not current:
        return False
    try:
        with httpx.Client(timeout=25, follow_redirects=False,
                          headers={"User-Agent": "PostPilot/1.0"}) as client:
            for _ in range(5):
                r = client.get(current)
                if r.status_code in (301, 302, 303, 307, 308):
                    location = r.headers.get("location")
                    if not location:
                        return False
                    current = net.validate_public_url(str(r.url.join(location)))
                    continue
                if r.status_code == 200 and 5000 < len(r.content) <= max_bytes:
                    out_path.write_bytes(r.content)
                    return True
                return False
    except Exception:
        return False
    return False


# ---------------------------------------------------------------- sample clip

def make_sample_clip(out_path: Path, seconds: float = 24) -> None:
    """Build a free sample source clip locally (no external downloads)."""
    try:
        run_ffmpeg([
            "-f", "lavfi", "-i",
            f"gradients=s=720x1280:r=30:c0=0x1e1b4b:c1=0x7c3aed:c2=0xf472b6:c3=0x0ea5e9:n=4:speed=0.015:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=196:duration={seconds}:sample_rate=44100",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", str(out_path),
        ])
        if probe(out_path)["duration"] >= 1:
            return
    except Exception:
        pass
    run_ffmpeg([
        "-f", "lavfi", "-i", f"testsrc2=s=720x1280:r=30:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=196:duration={seconds}:sample_rate=44100",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", str(out_path),
    ])


# ---------------------------------------------------------------- main render

def make_video(input_path: Path, out_path: Path, thumb_path: Path, title: str, caption: str,
               duration: float = 20.0, bpm: int = 120, beat_cuts: bool = True,
               music_url: str | None = None, music_mode: str = "auto",
               work_dir: Path | None = None, voiceover_text: str = "",
               voice: str = "", word_timings: list | None = None,
               template: str = "") -> dict:
    duration = max(15.0, min(30.0, float(duration or 20.0)))
    info = probe(input_path)
    if not info["has_video"]:
        raise MakerError("The uploaded file is not a video.")
    if info["duration"] < 0.5:
        raise MakerError("The video is too short.")

    work_dir = work_dir or db.WORK_DIR
    work_dir.mkdir(parents=True, exist_ok=True)
    stem = out_path.stem
    title_png = work_dir / f"{stem}_title.png"
    cap_png = work_dir / f"{stem}_caption.png"
    make_title_png(title, title_png)
    make_caption_png(caption, cap_png)

    use_original = music_mode == "original" and info["has_audio"]
    music_path: Path | None = None
    music_note = "original audio"
    vo_timings = list(word_timings or [])
    vo_audio: Path | None = None
    if voiceover_text and not use_original:
        vr = make_voiceover(voiceover_text, voice or "af_heart",
                            work_dir / f"{stem}_voice.wav", work_dir)
        if vr.get("ok"):
            vo_audio = vr["audio_path"]
            if not vo_timings:
                vo_timings = vr.get("timings") or []
            music_note = "voiceover"
    if not use_original and vo_audio is None:
        if music_url and music_mode == "auto":
            candidate = work_dir / f"{stem}_music.bin"
            if download_music(music_url, candidate):
                music_path = candidate
                music_note = "downloaded free music"
        if music_path is None:
            music_path = work_dir / f"{stem}_beat.wav"
            make_beat(int(bpm or 120), duration + 0.5, music_path)
            music_note = f"built-in beat {int(bpm or 120)} BPM"
    if vo_audio is not None:
        music_path = vo_audio
        # mix a quiet beat underneath if possible
        beat_path = work_dir / f"{stem}_beat.wav"
        try:
            make_beat(int(bpm or 120), duration + 0.5, beat_path)
        except Exception:
            beat_path = None
        if beat_path and beat_path.exists():
            # combine voice + beat into one wav using ffmpeg amix
            mixed = work_dir / f"{stem}_mixed.wav"
            try:
                run_ffmpeg([
                    "-i", str(vo_audio), "-i", str(beat_path),
                    "-filter_complex", "[1:a]volume=0.18[beat];[0:a][beat]amix=inputs=2:duration=first:dropout_transition=0[aout]",
                    "-map", "[aout]", "-t", f"{duration:.2f}", str(mixed),
                ])
                if mixed.exists():
                    music_path = mixed
            except Exception:
                music_path = vo_audio

    D = f"{duration:.2f}"
    beat = 60.0 / max(60, min(180, int(bpm or 120)))
    fade = max(0.5, duration - 1.5)
    title_secs = 2.6

    # Build caption overlay inputs: static caption png, or per-word pngs when timings exist.
    word_pngs: list[tuple[Path, float, float]] = []
    use_word_captions = bool(vo_timings)
    if use_word_captions:
        for i, tw in enumerate(vo_timings[:80]):
            w = str(tw.get("word") or "").strip()
            if not w:
                continue
            png = work_dir / f"{stem}_word_{i}.png"
            make_caption_png(w, png)
            word_pngs.append((png, float(tw.get("start", 0.0)), float(tw.get("end", 0.0))))

    graph = (
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS},"
        f"trim=duration={D},setpts=PTS-STARTPTS[bg];"
        f"[bg][1:v]overlay=0:0:enable='lt(t,{title_secs})'[t1];"
    )
    # caption layer
    if use_word_captions and word_pngs:
        # chain overlays for each word with enable between(start,end)
        prev = "t1"
        for idx, (_png, st, en) in enumerate(word_pngs):
            label = f"w{idx}"
            en = max(en, st + 0.05)
            graph += f"[{prev}][{2 + idx}:v]overlay=0:0:enable='between(t,{st:.3f},{en:.3f})'[{label}];"
            prev = label
        graph += f"[{prev}]null[t2];"
    else:
        graph += f"[t1][2:v]overlay=0:0:enable='gte(t,{title_secs})'[t2];"
    if beat_cuts:
        graph += (
            f"[t2]eq=brightness='if(lt(mod(t,{beat:.4f}),0.10),0.16,0)':saturation=1.06[vout];"
        )
    else:
        graph += "[t2]null[vout];"
    if use_original:
        graph += f"[0:a]atrim=duration={D},asetpts=PTS-STARTPTS,volume=1.0,afade=t=out:st={fade:.2f}:d=1.5[aout]"
    else:
        graph += (f"[3:a]atrim=duration={D},asetpts=PTS-STARTPTS,volume=0.9,"
                  f"afade=t=out:st={fade:.2f}:d=1.5[aout]")

    args = [
        "-stream_loop", "-1", "-i", str(input_path),
        "-loop", "1", "-framerate", str(FPS), "-t", D, "-i", str(title_png),
    ]
    if use_word_captions and word_pngs:
        for png, _st, _en in word_pngs:
            args += ["-loop", "1", "-framerate", str(FPS), "-t", D, "-i", str(png)]
    else:
        args += ["-loop", "1", "-framerate", str(FPS), "-t", D, "-i", str(cap_png)]
    if not use_original:
        args += ["-stream_loop", "-1", "-i", str(music_path)]
    args += [
        "-filter_complex", graph,
        "-map", "[vout]", "-map", "[aout]",
        "-t", D, "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart", str(out_path),
    ]
    run_ffmpeg(args)

    thumb_at = min(1.2, info["duration"], duration / 2)
    run_ffmpeg(["-ss", f"{thumb_at:.2f}", "-i", str(out_path), "-frames:v", "1",
                "-vf", "scale=540:960", "-q:v", "3", str(thumb_path)])

    # Clean work files (keep the downloaded/beat audio only if small; delete all).
    for p in (title_png, cap_png, music_path):
        try:
            if p and p.exists():
                p.unlink()
        except OSError:
            pass

    return {"duration": duration, "bpm": int(bpm or 120), "music": music_note,
            "beat_cuts": bool(beat_cuts), "size_bytes": out_path.stat().st_size,
            "word_timings": vo_timings, "voice": voice or "", "renderer": "ffmpeg"}


def make_video_browser(input_path: Path, out_path: Path, thumb_path: Path, title: str, caption: str,
                       duration: float = 20.0, bpm: int = 120, beat_cuts: bool = True,
                       template: str = "", voiceover_text: str = "", voice: str = "") -> dict:
    """Optional route: send the render job to BROWSER_RENDER_URL and save its MP4."""
    import browser_render

    data = browser_render.render_video(
        input_path, title, caption, duration, bpm, beat_cuts, template, voiceover_text, voice
    )
    out_path.write_bytes(data)
    info = probe(out_path)
    if not info.get("has_video"):
        raise MakerError("The render worker did not return a video.")
    duration = max(15.0, min(30.0, float(duration or 20.0)))
    thumb_at = min(1.2, max(0.1, info.get("duration") or 1.0), duration / 2)
    try:
        run_ffmpeg(["-ss", f"{thumb_at:.2f}", "-i", str(out_path), "-frames:v", "1",
                    "-vf", "scale=540:960", "-q:v", "3", str(thumb_path)])
    except Exception:
        pass
    return {"duration": duration, "bpm": int(bpm or 120), "music": "browser render",
            "beat_cuts": bool(beat_cuts), "size_bytes": out_path.stat().st_size,
            "word_timings": [], "voice": voice or "", "renderer": "browser"}
