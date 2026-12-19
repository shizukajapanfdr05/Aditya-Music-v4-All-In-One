import os
import re
import asyncio
import logging
import aiohttp
from urllib.parse import urlencode, urljoin
import time
import json

from Aditya.core import config
from Aditya.platform import ghworker

LOG = logging.getLogger("MusicBot")

DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

_YT_URL_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})")


def _fmt_duration(sec) -> str:
    """Seconds ko '3:33' ya '1:04:38' string mein badalta hai (bot isi format ko padhta hai)."""
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _track_dict(video_id: str, title: str = "Unknown", duration: str = "") -> dict:
    return {
        "id": video_id,
        "title": title or "Unknown",
        "duration": duration,
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }


def _legacy_search(query: str, n: int):
    """Purani library — sirf backup ke liye."""
    from youtube_search import YoutubeSearch
    out = []
    for r in YoutubeSearch(query, max_results=n).to_dict() or []:
        vid = r.get("id") or ""
        if len(vid) == 11:
            out.append(_track_dict(vid, r.get("title"), r.get("duration", "")))
    return out


async def _search(query: str, n: int):
    """Pehle yt-dlp (alag process mein), nahi mila to purani library."""
    try:
        from stream_api.main import search_videos
        rows = await search_videos(query, n)
        res = [_track_dict(r["id"], r.get("title"), _fmt_duration(r.get("duration"))) for r in rows]
        if res:
            return res
    except Exception as e:
        LOG.warning(f"yt-dlp search fail ({query!r}): {e!r}")
    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _legacy_search, query, n)
    except Exception as e:
        LOG.warning(f"backup search bhi fail ({query!r}): {e!r}")
    return []


async def probe_duration(path: str) -> str:
    """Search se length na mili ho to ffprobe se file ki length nikalo ('3:33' format)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        return _fmt_duration(float(out.decode().strip()))
    except Exception:
        return ""


async def search_track(query: str):
    """Gaana dhoondta hai (naam ya YouTube link) — id/title/duration/thumbnail/url deta hai."""
    query = (query or "").strip()
    if not query:
        return None

    m = _YT_URL_ID_RE.search(query)
    if m:  # seedha YouTube link diya hai
        vid = m.group(1)
        for t in await _search(vid, 3):
            if t["id"] == vid:
                return t
        return _track_dict(vid, "YouTube Track")  # metadata na mile tab bhi gaana chalega

    results = await _search(query, 1)
    return results[0] if results else None


async def search_related_track(seed_title: str, exclude_ids=None):
    """Autoplay ke liye: seed title se search karke pehla aisa track jo exclude_ids mein na ho."""
    exclude_ids = exclude_ids or set()
    for t in await _search(seed_title, 6):
        if t["id"] not in exclude_ids:
            return t
    return None


_URL_KEYS = (
    "download_url", "downloadUrl", "download", "stream_url", "streamUrl",
    "audio_url", "audioUrl", "url", "link", "file", "result", "data",
)


def _find_url(obj):
    """JSON response ke andar se pehla http(s) link dhoondta hai."""
    if isinstance(obj, str):
        if obj.startswith(("http://", "https://")):
            return obj
        if obj.startswith("/") and obj.lower().endswith((".mp3", ".m4a", ".webm", ".opus", ".ogg", ".mp4")):
            return obj
        return None
    if isinstance(obj, dict):
        for k in _URL_KEYS:
            if k in obj:
                found = _find_url(obj[k])
                if found:
                    return found
        for v in obj.values():
            found = _find_url(v)
            if found:
                return found
    if isinstance(obj, list):
        for v in obj:
            found = _find_url(v)
            if found:
                return found
    return None


async def _resolve_link(video_id: str) -> str:
    """
    Nexor streaming API se audio link banata hai:
    {STREAM_API_BASE}/stream/audio/<video_id>?key=<STREAM_API_KEY>
    (STREAM_API_BASE fixed hai, sirf STREAM_API_KEY config/env se aata hai.)

    - Agar API seedha audio file/stream deta hai -> final URL (redirect ke baad)
      hi pytgcalls ko de dete hain.
    - Agar API JSON deta hai -> usme se download/stream link nikal lete hain.
    - "processing" jaisa status aaye to 3 baar retry karta hai.
    """
    params = urlencode({"key": config.STREAM_API_KEY})
    api_url = f"{config.STREAM_API_BASE.rstrip('/')}/stream/audio/{video_id}?{params}"

    last_err = "unknown error"
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    api_url,
                    timeout=aiohttp.ClientTimeout(total=40),
                    allow_redirects=True,
                ) as resp:
                    if resp.status >= 400:
                        last_err = f"API ne status {resp.status} diya: {(await resp.text())[:200]}"
                        await asyncio.sleep(10 if resp.status == 503 else 2)
                        continue

                    ctype = (resp.headers.get("Content-Type") or "").lower()

                    # Seedha audio/binary stream -> body padhe bina URL return
                    if ctype.startswith(("audio/", "video/")) or "octet-stream" in ctype:
                        return str(resp.url)

                    body = await resp.text()
                    try:
                        data = json.loads(body)
                    except ValueError:
                        last_err = "API ka response samajh nahi aaya"
                        await asyncio.sleep(2)
                        continue

                    link = _find_url(data)
                    if link:
                        return urljoin(api_url, link)  # relative path ho to bhi chalega

                    last_err = f"API ne link nahi diya: {str(data)[:150]}"
                    await asyncio.sleep(3)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            last_err = f"API tak pahunch nahi paaye: {e}"
            await asyncio.sleep(2)

    raise Exception(last_err)



async def _resolve_video_link(video_id: str) -> str:
    """Nexor API se video endpoint ka direct ya JSON media URL resolve karta hai."""
    params = urlencode({"key": config.STREAM_API_KEY})
    api_url = f"{config.STREAM_API_BASE.rstrip('/')}/stream/video/{video_id}?{params}"
    last_err = "unknown error"
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(api_url, timeout=aiohttp.ClientTimeout(total=60), allow_redirects=True) as resp:
                    if resp.status >= 400:
                        last_err = f"Video API status {resp.status}: {(await resp.text())[:200]}"
                        await asyncio.sleep(2)
                        continue
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if ctype.startswith(("video/", "audio/")) or "octet-stream" in ctype:
                        return str(resp.url)
                    body = await resp.text()
                    try:
                        data = json.loads(body)
                    except ValueError:
                        last_err = "Video API response JSON ya media stream nahi hai"
                        await asyncio.sleep(2)
                        continue
                    link = _find_url(data)
                    if link:
                        return urljoin(api_url, link)
                    last_err = f"Video API ne link nahi diya: {str(data)[:150]}"
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            last_err = str(e)
        await asyncio.sleep(2)
    raise Exception(last_err)


async def get_video_file(video_id: str) -> str:
    """Video endpoint se MP4 download karke local file path return karta hai."""
    safe_id = "".join(ch for ch in str(video_id) if ch.isalnum() or ch in "-_")
    final_path = os.path.abspath(os.path.join(DOWNLOAD_DIR, f"{safe_id}.mp4"))
    if os.path.isfile(final_path) and os.path.getsize(final_path) > 50_000:
        return final_path

    _cleanup_old_files()
    link = await _resolve_video_link(video_id)
    tmp_path = final_path + ".part"
    last_err = "video download failed"
    for attempt in range(4):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(link, timeout=aiohttp.ClientTimeout(total=300)) as resp:
                    if resp.status >= 400:
                        last_err = f"video download status {resp.status}"
                        await asyncio.sleep(2)
                        continue
                    with open(tmp_path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(128 * 1024):
                            f.write(chunk)
            with open(tmp_path, "rb") as f:
                head = f.read(16).lstrip()
            if os.path.getsize(tmp_path) < 50_000 or head.startswith((b"<", b"{")):
                last_err = "API ne valid video file nahi di (error/JSON response mila)"
                await asyncio.sleep(2)
                continue
            os.replace(tmp_path, final_path)
            return final_path
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            last_err = f"video download error: {e}"
            await asyncio.sleep(2)
    try:
        os.remove(tmp_path)
    except OSError:
        pass
    raise Exception(last_err)


def _cleanup_old_files(max_age_sec: int = 6 * 3600):
    now = time.time()
    try:
        for name in os.listdir(DOWNLOAD_DIR):
            path = os.path.join(DOWNLOAD_DIR, name)
            if os.path.isfile(path) and now - os.path.getmtime(path) > max_age_sec:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError:
        pass


async def _local_audio(video_id: str) -> str:
    """Bot ke andar hi download (alag process mein yt-dlp) — file ka path milta hai. 3 koshish."""
    from stream_api.main import local_audio_file
    last = "download fail"
    for _ in range(3):
        try:
            return await local_audio_file(video_id)
        except Exception as e:
            last = str(e) or repr(e)
            await asyncio.sleep(10 if "busy" in last.lower() else 3)
    raise Exception(last)


def release_track_files(video_id: str):
    """Gaana khatam/skip/stop hone par uski files hata do (disk + memory khali)."""
    safe_id = "".join(ch for ch in str(video_id) if ch.isalnum() or ch in "-_")
    if not safe_id:
        return
    try:
        from stream_api.main import release
        release(safe_id)
    except Exception:
        pass
    try:
        for name in os.listdir(DOWNLOAD_DIR):
            if name.startswith(safe_id + "."):
                try:
                    os.remove(os.path.join(DOWNLOAD_DIR, name))
                except OSError:
                    pass
    except OSError:
        pass


async def get_stream_url(video_id: str) -> str:
    """
    API se link lekar audio ko LOCAL file mein download karta hai aur us file
    ka path return karta hai. (pytgcalls ko http link dene par 'No such file
    or directory' error aa raha tha, local file se woh problem nahi aati.)
    Pehle se downloaded file ho to wahi reuse hoti hai.
    """
    if ghworker.enabled():
        # GitHub Actions par download — Render ki memory par koi bojh nahi
        return await ghworker.fetch_audio(video_id, DOWNLOAD_DIR)
    if config.LOCAL_STREAM:
        return await _local_audio(video_id)

    safe_id = "".join(ch for ch in str(video_id) if ch.isalnum() or ch in "-_")
    final_path = os.path.abspath(os.path.join(DOWNLOAD_DIR, f"{safe_id}.mp3"))

    if os.path.isfile(final_path) and os.path.getsize(final_path) > 20_000:
        return final_path

    _cleanup_old_files()
    link = await _resolve_link(video_id)
    tmp_path = final_path + ".part"

    last_err = "download fail"
    for attempt in range(6):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(link, timeout=aiohttp.ClientTimeout(total=180)) as resp:
                    if resp.status >= 400:
                        last_err = f"file download status {resp.status}"
                        await asyncio.sleep(3)  # file shayad abhi ban rahi hai
                        continue
                    with open(tmp_path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(64 * 1024):
                            f.write(chunk)
            with open(tmp_path, "rb") as f:
                head = f.read(16).lstrip()
            if os.path.getsize(tmp_path) < 20_000 or head[:1] in (b"<", b"{"):
                last_err = "downloaded file audio nahi hai (error page/JSON mila)"
                await asyncio.sleep(3)
                continue
            os.replace(tmp_path, final_path)
            return final_path
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            last_err = f"download error: {e}"
            await asyncio.sleep(2)

    try:
        os.remove(tmp_path)
    except OSError:
        pass
    raise Exception(last_err)
