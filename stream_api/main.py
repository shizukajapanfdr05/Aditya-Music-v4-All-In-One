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
import sys
import tempfile
import time

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

from stream_api import keystore

LOG = logging.getLogger("stream_api")

CACHE_DIR = os.path.abspath(os.getenv("CACHE_DIR", "api_cache"))
CACHE_MAX_AGE = int(os.getenv("CACHE_MAX_AGE", str(6 * 3600)))
COOKIES_SRC = os.getenv("YT_COOKIES_FILE", "")             # cookies.txt (Netscape format), optional
MAX_DURATION = int(os.getenv("MAX_DURATION_SEC", "172800"))  # default: 48 hours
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


# Download se pehle container ki memory is se zyada ho to naya download mana (crash se behtar)
MEM_GUARD_MB = int(os.getenv("MEM_GUARD_MB", "300"))
# Download ke dauran memory is se upar jaye to yt-dlp ko turant band kar do (container 512 MB par girta hai)
MEM_KILL_MB = int(os.getenv("MEM_KILL_MB", "440"))
DOWNLOAD_TIMEOUT = int(os.getenv("DOWNLOAD_TIMEOUT_SEC", "900"))
# Audio ke liye pehle HALKA tarika (android_vr client: JavaScript solver/Node nahi chalta, memory kam).
# Fail ho to normal tarika. Band karne ke liye LIGHT_FIRST=0.
LIGHT_FIRST = os.getenv("LIGHT_FIRST", "1") == "1"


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


def _clean(msg: str) -> str:
    msg = str(msg).split("; please report")[0]
    return msg.replace("ERROR: ", "").replace("WARNING: ", "").strip()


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


def _trim_memory():
    """Python ki khali ho chuki memory OS ko wapas do."""
    try:
        import ctypes
        import gc
        gc.collect()
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _drop_page_cache(path: str):
    """Download ki hui file ka page-cache chhodo (kuch hosts cache ko bhi memory ginte hain)."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)
    except Exception:
        pass


_search_sem = asyncio.Semaphore(1)


async def search_videos(query: str, n: int = 1):
    """YouTube search — yt-dlp ALAG process mein (bot ki memory mein yt-dlp load nahi hota).
    Return: [{"id","title","duration"(seconds)}]"""
    import json
    cmd = [sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--flat-playlist",
           "--dump-json", "--socket-timeout", "20", f"ytsearch{int(n)}:{query}"]
    ck = _cookies_path()
    if ck:
        cmd[3:3] = ["--cookies", ck]
    async with _search_sem:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            raise RuntimeError("search timeout")
    rows = []
    for line in out.decode(errors="ignore").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        vid = str(d.get("id") or "")
        if VIDEO_ID_RE.match(vid):
            rows.append({"id": vid, "title": d.get("title"), "duration": d.get("duration")})
    _trim_memory()
    return rows


def _ytdlp_cmd(video_id: str, kind: str, with_js_flag: bool = True, light: bool = False):
    """yt-dlp ko ALAG process mein chalane ka command. Process khatam hote hi uski poori memory wapas."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    fragments = max(1, min(8, int(os.getenv("YT_CONCURRENT_FRAGMENTS", "4"))))
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--quiet", "--no-progress",
           "--socket-timeout", "45", "--retries", "5", "--fragment-retries", "5",
           "--retry-sleep", "http:exp=1:10", "--retry-sleep", "fragment:exp=1:10",
           "--concurrent-fragments", str(fragments),
           "--match-filters", f"!is_live & duration<=?{MAX_DURATION}"]
    if light:
        # android_vr: na cookies, na JS solver — sabse kam memory
        cmd += ["--extractor-args", "youtube:player_client=android_vr"]
    else:
        if with_js_flag:
            cmd += ["--js-runtimes", "node"]
        ck = _cookies_path()
        if ck:
            cmd += ["--cookies", ck]
        clients = os.getenv("YT_PLAYER_CLIENTS", "").strip()
        if clients:
            cmd += ["--extractor-args", f"youtube:player_client={clients}"]
    if kind == "audio":
        if AUDIO_MP3:
            cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "128K"]
        else:
            cmd += ["-f", "bestaudio[ext=m4a]/bestaudio/best"]
        cmd += ["-o", os.path.join(CACHE_DIR, "%(id)s.%(ext)s")]
    else:
        h = VIDEO_MAX_HEIGHT
        cmd += ["-f", (f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/bv*[height<={h}]+ba/"
                       f"b[height<={h}]/bv*+ba/b"),
                "--merge-output-format", "mp4",
                "-o", os.path.join(CACHE_DIR, "%(id)s_v.%(ext)s")]
    cmd.append(url)
    return cmd


async def _run_ytdlp(cmd):
    """Return (returncode, stderr, killed_for_memory, peak_mb)."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    state = {"killed": False, "peak": 0}

    async def watchdog():
        while proc.returncode is None:
            await asyncio.sleep(0.5)
            mb = _container_anon_mb()
            if mb is None:
                return
            state["peak"] = max(state["peak"], mb)
            if mb > MEM_KILL_MB:
                state["killed"] = True
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                return

    task = asyncio.create_task(watchdog())
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=DOWNLOAD_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise RuntimeError("Download timeout (server bahut slow ya YouTube ne roka)")
    finally:
        task.cancel()
    return proc.returncode, (err or b"").decode(errors="ignore"), state["killed"], state["peak"]


def _stderr_reason(err: str) -> str:
    lines = [l.strip() for l in err.splitlines() if l.strip().startswith(("ERROR", "WARNING"))]
    return " | ".join(dict.fromkeys(_clean(l) for l in lines[-4:]))


async def _download_async(video_id: str, kind: str) -> str:
    cached = _find_audio(video_id) if kind == "audio" else _find_video(video_id)
    if cached:
        os.utime(cached)
        return cached

    # Stage 1 (sirf audio): halka tarika
    if kind == "audio" and LIGHT_FIRST and not os.getenv("YT_PLAYER_CLIENTS", "").strip():
        rc, err, killed, peak = await _run_ytdlp(_ytdlp_cmd(video_id, kind, light=True))
        LOG.warning("audio LIGHT download %s: rc=%s peak=%s MB killed=%s", video_id, rc, peak or "?", killed)
        _trim_memory()
        if killed:
            raise HTTPException(503, "Server busy (low memory), try again in a minute")
        result = _find_audio(video_id)
        if result:
            _drop_page_cache(result)
            return result
        if rc == 0:   # filter ne roka (bahut lamba/live) — dusre tarike se bhi wahi hoga
            raise HTTPException(413, "Video bahut lamba/live hai ya file ban nahi paayi")
        LOG.warning("light fail (%s) -> normal tarika", _stderr_reason(err)[:160])

    rc, err, killed, peak = await _run_ytdlp(_ytdlp_cmd(video_id, kind))
    # Purana yt-dlp --js-runtimes na samjhe to us flag ke bina ek baar aur koshish
    if rc not in (0, None) and not killed and "js-runtimes" in err and (
            "no such option" in err.lower() or "unrecognized" in err.lower()):
        rc, err, killed, peak = await _run_ytdlp(_ytdlp_cmd(video_id, kind, with_js_flag=False))

    LOG.warning("%s download %s: rc=%s peak=%s MB killed=%s", kind, video_id, rc, peak or "?", killed)
    _trim_memory()

    if killed:
        raise HTTPException(503, "Server busy (low memory), try again in a minute")

    result = _find_audio(video_id) if kind == "audio" else _find_video(video_id)
    if result:
        _drop_page_cache(result)
        return result
    reason = _stderr_reason(err)
    if rc not in (0, None) or reason:
        raise RuntimeError(reason or f"yt-dlp exit code {rc}")
    raise HTTPException(413, "Video bahut lamba/live hai ya file ban nahi paayi")


async def _acquire_file(video_id: str, kind: str) -> str:
    """Lock + ek-ek download + memory guard ke saath file taiyar karke path deta hai."""
    lock = _locks.setdefault(f"{kind}:{video_id}", asyncio.Lock())
    async with lock:
        async with _sem:
            cached = _find_audio(video_id) if kind == "audio" else _find_video(video_id)
            if not cached:
                mem = _container_anon_mb()
                if mem is not None and mem > MEM_GUARD_MB:
                    _trim_memory()
                    mem = _container_anon_mb()
                LOG.warning("memory before %s download: %s MB (guard %s MB)", kind, mem, MEM_GUARD_MB)
                if mem is not None and mem > MEM_GUARD_MB:
                    raise HTTPException(503, "Server busy (low memory), try again in a minute")
            try:
                return await _download_async(video_id, kind)
            except HTTPException:
                raise
            except Exception as e:
                LOG.error("download fail %s %s: %s", kind, video_id, e)
                raise HTTPException(502, f"Download fail: {str(e)[:450]}")


async def _serve(video_id: str, key: str, kind: str):
    await _authorize(key, kind)
    _check_id(video_id)
    if kind == "video" and not ENABLE_VIDEO:
        raise HTTPException(403, "Video is disabled on this free server (low memory). Use /play for audio.")
    path = await _acquire_file(video_id, kind)
    _cleanup()
    if kind == "audio":
        mime = AUDIO_MIME.get(os.path.splitext(path)[1].lower(), "audio/mpeg")
    else:
        mime = "video/mp4"
    return FileResponse(path, media_type=mime)


async def local_audio_file(video_id: str) -> str:
    """Bot ke andar se seedha (HTTP ke bina) audio file ka path. Error par RuntimeError."""
    try:
        _check_id(video_id)
        path = await _acquire_file(video_id, "audio")
    except HTTPException as e:
        raise RuntimeError(f"{e.status_code}: {e.detail}")
    _cleanup()
    return path


def release(video_id: str):
    """Gaana khatam hone par uski cache files hata do aur memory OS ko wapas do."""
    if not VIDEO_ID_RE.match(str(video_id)):
        return
    for pat in (f"{video_id}.*", f"{video_id}_v.*"):
        for path in glob.glob(os.path.join(CACHE_DIR, pat)):
            try:
                os.remove(path)
            except OSError:
                pass
    _locks.pop(f"audio:{video_id}", None)
    _locks.pop(f"video:{video_id}", None)
    _trim_memory()


# Start par purani bachi hui cache files hata do (Render restart ke baad disk waise bhi khali hoti hai)
for _f in glob.glob(os.path.join(CACHE_DIR, "*")):
    try:
        os.remove(_f)
    except OSError:
        pass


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
