"""Turns a script (scenes with a picture prompt and narration) into an MP4 using ffmpeg.
Needs ffmpeg on the server plus one image model and one voice (TTS) model in models.json."""
import asyncio
import base64
import os
import shutil
import tempfile
import uuid

import httpx

import store
from providers import load_models

MAX_SCENES = 8
_tasks: set[asyncio.Task] = set()   # keeps background renders from being garbage-collected


def _pick(kind: str, gender: str | None = None):
    """First model of this kind; for voices, prefer the one marked female/male when asked."""
    found = [m for m in load_models().values() if m.cfg.get("kind") == kind]
    want = {"महिला": "female", "पुरुष": "male"}.get(gender or "", gender)
    return next((m for m in found if want and m.cfg.get("gender") == want), found[0] if found else None)


def pick(kind: str, gender: str | None = None):
    return _pick(kind, gender)


def readiness() -> dict:
    return {"ffmpeg": bool(shutil.which("ffmpeg")), "image_model": bool(_pick("image")), "tts_model": bool(_pick("tts"))}


async def _image_bytes(src: str) -> bytes:
    if src.startswith("data:"):
        return base64.b64decode(src.split(",", 1)[1])
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.get(src)
        resp.raise_for_status()
        return resp.content


async def _ffmpeg(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-y", "-loglevel", "error", *args, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode:
        raise RuntimeError(err.decode(errors="replace")[-300:])


async def _render(vid: str, scenes: list[dict]) -> None:
    work = tempfile.mkdtemp(prefix="render_")
    try:
        images = _pick("image")
        clips = []
        for i, scene in enumerate(scenes, 1):
            store.set_video(vid, "rendering", f"दृश्य {i}/{len(scenes)}")
            png, mp3, clip = (os.path.join(work, f"{i}.{ext}") for ext in ("png", "mp3", "mp4"))
            with open(png, "wb") as f:
                f.write(await _image_bytes(await images.generate(scene["image_prompt"])))
            with open(mp3, "wb") as f:
                f.write(await _pick("tts", scene.get("voice")).speak(scene["narration"]))
            await _ffmpeg("-loop", "1", "-i", png, "-i", mp3, "-vf",
                          "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                          "-c:v", "libx264", "-tune", "stillimage", "-r", "25", "-c:a", "aac", "-b:a", "128k",
                          "-ar", "44100", "-ac", "2", "-shortest", clip)
            clips.append(clip)
        listing = os.path.join(work, "list.txt")
        with open(listing, "w") as f:
            f.write("".join(f"file '{c}'\n" for c in clips))
        out_dir = os.path.join("data", "videos", store.current_user.get())
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, vid + ".mp4")
        await _ffmpeg("-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", out)
        store.set_video(vid, "done", "तैयार", out)
    except Exception as exc:
        store.set_video(vid, "failed", str(exc)[:300])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def start(title: str, scenes: list) -> str:
    """Queues a render and returns its id straight away; the work continues in the background."""
    ready = readiness()
    if not ready["ffmpeg"]:
        raise ValueError("सर्वर पर ffmpeg इंस्टॉल नहीं है")
    if not (ready["image_model"] and ready["tts_model"]):
        raise ValueError('models.json में "kind": "image" और "kind": "tts" वाले मॉडल चाहिए')
    try:
        clean = [{"image_prompt": str(s["image_prompt"])[:500], "narration": str(s["narration"])[:600],
                  "voice": str(s.get("voice", ""))[:10]} for s in scenes[:MAX_SCENES]]
    except (KeyError, TypeError):
        raise ValueError("हर दृश्य में image_prompt और narration चाहिए")
    if not clean:
        raise ValueError("कम से कम एक दृश्य चाहिए")
    vid = uuid.uuid4().hex[:10]
    store.add_video(vid, (title or "वीडियो")[:100])
    task = asyncio.create_task(_render(vid, clean))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return vid


async def thumbnail_jpeg(image: str) -> bytes:
    """Any image (data URL or link) -> a 1280x720 JPEG, small enough for YouTube's 2 MB limit."""
    if not shutil.which("ffmpeg"):
        raise ValueError("सर्वर पर ffmpeg इंस्टॉल नहीं है")
    work = tempfile.mkdtemp(prefix="thumb_")
    try:
        src, out = os.path.join(work, "in"), os.path.join(work, "out.jpg")
        with open(src, "wb") as f:
            f.write(await _image_bytes(image))
        await _ffmpeg("-i", src, "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2",
                      "-frames:v", "1", "-q:v", "3", out)
        with open(out, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(work, ignore_errors=True)
