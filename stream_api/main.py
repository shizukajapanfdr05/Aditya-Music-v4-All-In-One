"""
Stream API — bot ke andar bhi chalta hai (ek hi Render service mein) aur akela bhi.

Endpoints:
    GET /stream/audio/<video_id>?key=KEY   -> audio file
    GET /stream/video/<video_id>?key=KEY   -> MP4 file
    GET /health

Akela chalane ke liye:
    STREAM_API_KEYS=key1,key2 uvicorn stream_api.main:app --host 0.0.0.0 --port 8000
"""
import asyncio
import glob
import hmac
import logging
import os
import re
import shutil
import tempfile
import time

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from yt_dlp import YoutubeDL

from stream_api import keystore

LOG = logging.getLogger("stream_api")

CACHE_DIR = os.path.abspath(os.getenv("CACHE_DIR", "api_cache"))
CACHE_MAX_AGE = int(os.getenv("CACHE_MAX_AGE", str(3 * 3600)))
COOKIES_SRC = os.getenv("YT_COOKIES_FILE", "")             # cookies.txt (Netscape format), optional
MAX_DURATION = int(os.getenv("MAX_DURATION_SEC", "3600"))   # 1 ghante se lamba gaana reject
MAX_PARALLEL = int(os.getenv("MAX_PARALLEL", "1"))
VIDEO_MAX_HEIGHT = int(os.getenv("VIDEO_MAX_HEIGHT", "360"))
# AUDIO_MP3=1 karne par audio MP3 mein convert hota hai (CPU zyada lagta hai).
# Default: bina convert kiye seedha m4a/webm — free server par fast.
AUDIO_MP3 = os.getenv("AUDIO_MP3", "0") == "1"
# Video (merge + streaming) 512 MB free server ki memory bhar deta hai. Bade server par ENABLE_VIDEO=1 karo.
ENABLE_VIDEO = os.getenv("ENABLE_VIDEO", "0") == "1"

VALID_KEYS = {k.strip() for k in os.getenv("STREAM_API_KEYS", "").split(",") if k.strip()}
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
AUDIO_EXTS = (".m4a", ".webm", ".opus", ".ogg", ".mp3", ".aac")
AUDIO_MIME = {".m4a": "audio/mp4", ".webm": "audio/webm", ".opus": "audio/ogg",
              ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".aac": "audio/aac"}

os.makedirs(CACHE_DIR, exist_ok=True)
router = APIRouter()
_sem = asyncio.Semaphore(MAX_PARALLEL)
_locks: dict = {}


async def _authorize(key: str, kind: str):
    """Pehle master keys (STREAM_API_KEYS env), phir website wali keys (Redis)."""
    if not key:
        raise HTTPException(401, "API key missing")
    if any(hmac.compare_digest(key.encode(), k.encode()) for k in VALID_KEYS):
        return
    if not keystore.enabled():
        raise HTTPException(401, "Invalid API key")
    ok, code, msg = await keystore.check_and_count(key, kind)
    if not ok:
        raise HTTPException(code, msg)


MEM_GUARD_MB = int(os.getenv("MEM_GUARD_MB", "440"))


def _container_anon_mb():
    """Container ki non-reclaimable memory (MB). Padh na paye to None (guard band)."""
    for path, key in (("/sys/fs/cgroup/memory.stat", "anon "),
                      ("/sys/fs/cgroup/memory/memory.stat", "total_rss ")):
        try:
            with open(path) as f:
                for line in f:
                    if line.startswith(key):
                        return int(line.split()[1]) // (1024 * 1024)
        except (OSError, ValueError):
            continue
    return None


def _check_id(video_id: str):
    if not VIDEO_ID_RE.match(video_id):
        raise HTTPException(400, "Invalid video id")


def _cleanup():
    now = time.time()
    for name in os.listdir(CACHE_DIR):
        p = os.path.join(CACHE_DIR, name)
        try:
            if os.path.isfile(p) and now - os.path.getmtime(p) > CACHE_MAX_AGE:
                os.remove(p)
        except OSError:
            pass


def _cookies_path():
    """Render ki secret file read-only hoti hai; yt-dlp ko writable copy chahiye."""
    if COOKIES_SRC and os.path.isfile(COOKIES_SRC):
        dst = os.path.join(tempfile.gettempdir(), "yt_cookies.txt")
        try:
            if not os.path.isfile(dst) or os.path.getmtime(COOKIES_SRC) > os.path.getmtime(dst):
                shutil.copyfile(COOKIES_SRC, dst)
            return dst
        except OSError:
            return COOKIES_SRC
    return None


class _CaptureLogger:
    """yt-dlp ki warnings/errors pakadta hai, taaki asli wajah (jaise bot-check) dikh sake."""
    def __init__(self):
        self.msgs = []

    def debug(self, m):
        pass

    def info(self, m):
        pass

    def warning(self, m):
        self.msgs.append(str(m))

    def error(self, m):
        self.msgs.append(str(m))


def _clean(msg: str) -> str:
    msg = str(msg).split("; please report")[0]
    return msg.replace("ERROR: ", "").replace("WARNING: ", "").strip()


def _make_ydl(opts: dict):
    # Node.js runtime enable karo (YouTube ke signature solve karne ke liye zaroori)
    try:
        return YoutubeDL({**opts, "js_runtimes": {"node": {}}})
    except Exception:
        return YoutubeDL(opts)


def _base_opts():
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "outtmpl": os.path.join(CACHE_DIR, "%(id)s.%(ext)s"),
            "socket_timeout": 30, "retries": 3}
    ck = _cookies_path()
    if ck:
        opts["cookiefile"] = ck
    clients = os.getenv("YT_PLAYER_CLIENTS", "").strip()   # optional, jaise: tv,web_safari,mweb
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": [c.strip() for c in clients.split(",") if c.strip()]}}
    return opts


def _find_audio(video_id: str):
    for p in sorted(glob.glob(os.path.join(CACHE_DIR, f"{video_id}.*"))):
        if p.lower().endswith(AUDIO_EXTS) and os.path.getsize(p) > 20_000:
            return p
    return None


def _match_filter(info, *, incomplete=False):
    """Live ya bahut lambe video skip karo (extract ke saath hi, dobara extract nahi karna padta)."""
    if info.get("is_live"):
        return "live stream"
    d = info.get("duration")
    if d and d > MAX_DURATION:
        return "too long"
    return None


def _find_video(video_id: str):
    for p in sorted(glob.glob(os.path.join(CACHE_DIR, f"{video_id}_v.*"))):
        if p.lower().endswith((".mp4", ".mkv", ".webm")) and os.path.getsize(p) > 20_000:
            return p
    return None


def _download(video_id: str, kind: str) -> str:
    url = f"https://www.youtube.com/watch?v={video_id}"

    cached = _find_audio(video_id) if kind == "audio" else _find_video(video_id)
    if cached:
        os.utime(cached)
        return cached

    opts = _base_opts()
    cap = _CaptureLogger()
    opts["logger"] = cap
    opts["no_warnings"] = False
    opts["match_filter"] = _match_filter
    opts["concurrent_fragment_downloads"] = 4
    if kind == "audio":
        if AUDIO_MP3:
            opts.update({
                "format": "bestaudio/best",
                "postprocessors": [{"key": "FFmpegExtractAudio",
                                    "preferredcodec": "mp3", "preferredquality": "128"}],
            })
        else:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
    else:
        h = VIDEO_MAX_HEIGHT
        opts.update({
            # mp4+m4a pehle, nahi mile to koi bhi video+audio, aakhir mein best
            "format": (f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/bv*[height<={h}]+ba/"
                       f"b[height<={h}]/bv*+ba/b"),
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(CACHE_DIR, "%(id)s_v.%(ext)s"),
        })

    try:
        with _make_ydl(opts) as ydl:
            ydl.extract_info(url, download=True)   # ek hi baar extract + download (pehle do baar hota tha)
    except Exception as e:
        why = " | ".join(dict.fromkeys(_clean(m) for m in cap.msgs[-4:]))
        raise RuntimeError(f"{_clean(e)}" + (f" || {why}" if why else ""))

    result = _find_audio(video_id) if kind == "audio" else _find_video(video_id)
    if not result:
        raise HTTPException(413, "Video bahut lamba/live hai ya file ban nahi paayi")
    return result


async def _serve(video_id: str, key: str, kind: str):
    await _authorize(key, kind)
    _check_id(video_id)
    mem = _container_anon_mb()
    if mem is not None:
        LOG.warning("memory before %s download: %s MB (guard %s MB)", kind, mem, MEM_GUARD_MB)
        if mem > MEM_GUARD_MB and not _find_audio(video_id):
            raise HTTPException(503, "Server busy (low memory), try again in a minute")
    if kind == "video" and not ENABLE_VIDEO:
        raise HTTPException(403, "Video is disabled on this free server (low memory). Use /play for audio.")
    lock = _locks.setdefault(f"{kind}:{video_id}", asyncio.Lock())
    async with lock:
        async with _sem:
            try:
                path = await asyncio.get_event_loop().run_in_executor(
                    None, _download, video_id, kind)
            except HTTPException:
                raise
            except Exception as e:
                LOG.error("download fail %s %s: %s", kind, video_id, e)
                raise HTTPException(502, f"Download fail: {str(e)[:450]}")
    _cleanup()
    if kind == "audio":
        mime = AUDIO_MIME.get(os.path.splitext(path)[1].lower(), "audio/mpeg")
    else:
        mime = "video/mp4"
    return FileResponse(path, media_type=mime)


@router.get("/stream/audio/{video_id}")
async def stream_audio(video_id: str, key: str = Query("")):
    return await _serve(video_id, key, "audio")


@router.get("/stream/video/{video_id}")
async def stream_video(video_id: str, key: str = Query("")):
    return await _serve(video_id, key, "video")


@router.get("/health")
async def health():
    return {"status": "ok"}


# Akela chalane ke liye
app = FastAPI(title="Stream API")
app.include_router(router)
