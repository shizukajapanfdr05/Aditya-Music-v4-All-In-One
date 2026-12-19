"""
GitHub Actions ko download-worker banane ke liye.

Flow:
  1. Bot GitHub par workflow (fetch.yml) trigger karta hai: video_id + request_id.
  2. Workflow GitHub ke bade server par yt-dlp se audio nikalta hai aur ek Release (r-<request_id>) mein asset ki tarah daalta hai.
     Fail ho to Release ke notes mein "FAILED: <wajah>" likhta hai.
  3. Bot Release ko poll karta hai, chhoti audio file download karta hai, aur Release hata deta hai.
Isse Render ki memory mein yt-dlp / Node.js ka bojh nahi aata.

Env: GH_TOKEN, GH_REPO (owner/repo), GH_WORKFLOW (default fetch.yml), GH_REF (khali = default branch),
     GH_WAIT_SEC (default 300), GH_MAX_PARALLEL (default 4)
"""
import asyncio
import logging
import os
import time

import aiohttp

LOG = logging.getLogger("MusicBot")
API = "https://api.github.com"
AUDIO_EXTS = (".m4a", ".webm", ".opus", ".ogg", ".mp3", ".aac")

_sem = asyncio.Semaphore(int(os.getenv("GH_MAX_PARALLEL", "4")))
_locks: dict = {}


class WorkerFailed(RuntimeError):
    """Worker ne bataya ki download fail (YouTube error, timeout...) — dobara koshish bekaar."""


def enabled() -> bool:
    return bool(os.getenv("GH_TOKEN", "").strip() and os.getenv("GH_REPO", "").strip())


def _cfg():
    return {
        "token": os.getenv("GH_TOKEN", "").strip(),
        "repo": os.getenv("GH_REPO", "").strip(),
        "wf": os.getenv("GH_WORKFLOW", "fetch.yml").strip(),
        "ref": os.getenv("GH_REF", "").strip(),          # khali = repo ki default branch apne aap
        "wait": int(os.getenv("GH_WAIT_SEC", "300")),
    }


def _headers(token: str):
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "music-bot-worker",
    }


def _cached(video_id: str, download_dir: str):
    try:
        for name in os.listdir(download_dir):
            if name.startswith(video_id + ".") and name.lower().endswith(AUDIO_EXTS):
                p = os.path.join(download_dir, name)
                if os.path.getsize(p) > 20_000:
                    os.utime(p)
                    return os.path.abspath(p)
    except OSError:
        pass
    return None


async def _download_asset(s, c, asset: dict, dest: str):
    url = f"{API}/repos/{c['repo']}/releases/assets/{asset['id']}"
    loc = None
    async with s.get(url, headers={"Accept": "application/octet-stream"}, allow_redirects=False) as r:
        if r.status in (301, 302, 303, 307, 308):
            loc = r.headers.get("Location")
        elif r.status == 200:
            with open(dest + ".part", "wb") as f:
                async for chunk in r.content.iter_chunked(64 * 1024):
                    f.write(chunk)
        else:
            raise RuntimeError(f"asset download status {r.status}")
    if loc:
        # redirect ke baad GitHub ka token doosre host ko nahi bhejna — naya session (bina auth)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3600, sock_read=90)) as s2:
            async with s2.get(loc) as r2:
                if r2.status != 200:
                    raise RuntimeError(f"asset blob status {r2.status}")
                with open(dest + ".part", "wb") as f:
                    async for chunk in r2.content.iter_chunked(256 * 1024):
                        f.write(chunk)
    if not os.path.isfile(dest + ".part") or os.path.getsize(dest + ".part") < 20_000:
        try:
            os.remove(dest + ".part")
        except OSError:
            pass
        raise WorkerFailed("downloaded audio file bahut chhoti/khali hai")
    os.replace(dest + ".part", dest)


async def _download_asset_retry(s, c, asset: dict, dest: str):
    """Sirf file download dobara try karo (poora workflow dobara nahi — GitHub minutes bachte hain)."""
    last = None
    for i in range(3):
        try:
            return await _download_asset(s, c, asset, dest)
        except WorkerFailed:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as e:
            last = e
            LOG.warning("asset download retry %d/3: %r", i + 1, e)
            await asyncio.sleep(2 + 2 * i)
    raise RuntimeError(f"asset download fail: {last}")


async def _delete_release(s, c, release_id, tag: str):
    """Release + tag hata do (copyrighted gaana repo mein na rahe). Fail ho to ignore."""
    try:
        async with s.delete(f"{API}/repos/{c['repo']}/releases/{release_id}") as r:
            pass
        async with s.delete(f"{API}/repos/{c['repo']}/git/refs/tags/{tag}") as r:
            pass
    except Exception as e:
        LOG.warning("GitHub release cleanup fail: %r", e)



_wf_cache = {"wf": None, "ref": None}


async def _default_branch(s, c) -> str:
    if c["ref"]:
        return c["ref"]
    if _wf_cache["ref"]:
        return _wf_cache["ref"]
    try:
        async with s.get(f"{API}/repos/{c['repo']}") as r:
            if r.status == 200:
                _wf_cache["ref"] = (await r.json()).get("default_branch") or "main"
                return _wf_cache["ref"]
    except Exception:
        pass
    return "main"


async def _candidate_workflows(s, c) -> list:
    """Repo ke saare workflows mein se 'fetch-audio' wala dhoondo (file ka naam kuch bhi ho sakta hai)."""
    try:
        async with s.get(f"{API}/repos/{c['repo']}/actions/workflows?per_page=100") as r:
            if r.status != 200:
                return []
            rows = (await r.json()).get("workflows", [])
    except Exception:
        return []
    out = []
    for w in rows:
        if w.get("state") != "active":
            continue
        name = (w.get("name") or "").lower()
        path = (w.get("path") or "").lower()
        if name == "fetch-audio" or any(k in path for k in ("fetch", "worker", "audio", "shizuka")):
            out.append(w)
    out.sort(key=lambda w: 0 if (w.get("name") or "").lower() == "fetch-audio" else 1)
    return out


async def _dispatch(s, c, video_id: str, rid: str):
    """Workflow trigger. GH_WORKFLOW galat/purana ho to khud sahi workflow dhoondh leta hai."""
    ref = await _default_branch(s, c)
    body = {"ref": ref, "inputs": {"video_id": video_id, "request_id": rid}}
    ids = [_wf_cache["wf"] or c["wf"]]
    tried = set()
    last_status, last_txt = None, ""
    for attempt in range(2):
        for wf in ids:
            tried.add(wf)
            async with s.post(f"{API}/repos/{c['repo']}/actions/workflows/{wf}/dispatches", json=body) as r:
                if r.status == 204:
                    if _wf_cache["wf"] != wf:
                        LOG.warning("GitHub worker: workflow '%s' mil gaya aur chal gaya", wf)
                    _wf_cache["wf"] = wf
                    return
                last_status, last_txt = r.status, (await r.text())[:200]
                if r.status >= 500:
                    raise RuntimeError(f"GitHub dispatch {r.status}")
                if r.status in (401, 403):
                    raise WorkerFailed(f"GitHub token/permission galat ({r.status}): Actions + Contents = Read and write do. {last_txt}")
        if attempt == 0:
            _wf_cache["wf"] = None
            cands = await _candidate_workflows(s, c)
            ids = []
            for w in cands:
                fname = (w.get("path") or "").split("/")[-1]
                if str(w["id"]) not in tried and fname not in tried:
                    ids.append(str(w["id"]))
            if not ids:
                break
    raise WorkerFailed(
        f"GitHub dispatch fail {last_status}: {last_txt} | Check: workflow file repo mein "
        f".github/workflows/ folder ke andar honi chahiye (branch: {ref}) aur usme workflow_dispatch hona chahiye"
    )


async def _fetch_once(video_id: str, download_dir: str) -> str:
    c = _cfg()
    rid = f"{video_id}-{int(time.time())}"
    tag = f"r-{rid}"
    t0 = time.time()
    async with aiohttp.ClientSession(headers=_headers(c["token"]),
                                     timeout=aiohttp.ClientTimeout(total=60)) as s:
        # 1) workflow trigger
        await _dispatch(s, c, video_id, rid)

        # 2) release ka intezaar
        deadline = time.time() + c["wait"]
        delay = 4
        data = None
        asset = None
        while time.time() < deadline:
            await asyncio.sleep(delay)
            delay = 2
            async with s.get(f"{API}/repos/{c['repo']}/releases/tags/{tag}") as rr:
                if rr.status == 404:
                    continue
                if rr.status != 200:
                    raise RuntimeError(f"GitHub poll status {rr.status}")
                data = await rr.json()
            note = (data.get("body") or "").strip()
            if note.startswith("FAILED"):
                await _delete_release(s, c, data.get("id"), tag)
                raise WorkerFailed(note[:300])
            assets = [a for a in data.get("assets", [])
                      if a.get("state") == "uploaded" and str(a.get("name", "")).lower().endswith(AUDIO_EXTS)]
            if assets:
                asset = assets[0]
                break
        if not asset:
            raise WorkerFailed(f"GitHub worker timeout ({c['wait']}s) — workflow chala nahi ya bahut slow hai")

        # 3) file download + safai
        ext = os.path.splitext(asset["name"])[1].lower()
        os.makedirs(download_dir, exist_ok=True)
        dest = os.path.abspath(os.path.join(download_dir, f"{video_id}{ext}"))
        await _download_asset_retry(s, c, asset, dest)
        await _delete_release(s, c, data.get("id"), tag)
    LOG.warning("GitHub worker: %s ready in %.0fs (%d KB)", video_id, time.time() - t0, os.path.getsize(dest) // 1024)
    return dest


# In errors par naya run alag runner/IP par chal sakta hai -> retry. (Lamba/live/private video par retry nahi.)
_TRANSIENT = ("sign in", "not a bot", "403", "429", "player response", "unable to download",
              "timed out", "timeout", "temporar", "unexpected", "no audio file produced")


async def fetch_audio(video_id: str, download_dir: str) -> str:
    cached = _cached(video_id, download_dir)
    if cached:
        return cached
    lock = _locks.setdefault(video_id, asyncio.Lock())
    async with lock:
        cached = _cached(video_id, download_dir)
        if cached:
            return cached
        async with _sem:
            last = None
            for attempt in range(3):
                try:
                    return await _fetch_once(video_id, download_dir)
                except WorkerFailed as e:
                    # YouTube ka bot-check/403 aksar sirf us runner ke IP par hota hai —
                    # naya run alag runner par chalta hai, isliye dobara koshish.
                    if attempt < 2 and any(k in str(e).lower() for k in _TRANSIENT):
                        LOG.warning("GitHub worker failed (%s) -> dobara koshish %d/2", str(e)[:120], attempt + 1)
                        await asyncio.sleep(2)
                        continue
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as e:
                    last = e
                    LOG.warning("GitHub worker network/API error, retry: %r", e)
                    await asyncio.sleep(3)
            raise RuntimeError(f"GitHub worker error: {last}")
