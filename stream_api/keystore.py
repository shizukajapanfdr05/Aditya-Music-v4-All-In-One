"""
Website se bani API keys ko check karta hai (Upstash Redis REST ke through).
Website (keysite/) aur ye server ek hi Redis database share karte hain.
"""
import datetime
import hashlib
import os
import re
import time

import httpx

URL = (os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL") or "").rstrip("/")
TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN") or ""

KEY_RE = re.compile(r"^nx_[A-Za-z0-9_-]{20,64}$")
CACHE_TTL = 60  # seconds — revoke ke baad max itni der mein lagu hoga
_cache: dict = {}
_http = None


def enabled() -> bool:
    return bool(URL and TOKEN)


def _client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=10, headers={"Authorization": f"Bearer {TOKEN}"})
    return _http


async def _pipeline(cmds):
    r = await _client().post(f"{URL}/pipeline", json=cmds)
    r.raise_for_status()
    out = r.json()
    for item in out:
        if isinstance(item, dict) and item.get("error"):
            raise RuntimeError(item["error"])
    return [i.get("result") for i in out]


async def _get_info(h: str):
    now = time.time()
    c = _cache.get(h)
    if c and c[0] > now:
        return c[1]
    res = (await _pipeline([["HMGET", f"k:{h}", "status", "daily_audio", "daily_video"]]))[0]
    info = None
    if res and res[0]:
        info = {"status": res[0], "audio": int(res[1] or 200), "video": int(res[2] or 50)}
    if len(_cache) > 5000:
        _cache.clear()
    _cache[h] = (now + CACHE_TTL, info)
    return info


async def check_and_count(key: str, kind: str):
    """Return (ok, http_status, message). kind = 'audio' ya 'video'."""
    if not KEY_RE.match(key):
        return False, 401, "Invalid API key"
    h = hashlib.sha256(key.encode()).hexdigest()
    try:
        info = await _get_info(h)
        if info is None:
            return False, 401, "Invalid API key"
        if info["status"] != "active":
            return False, 403, "API key revoked"

        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        ukey = f"u:{h}:{today}:{kind}"
        count = (await _pipeline([["INCR", ukey], ["EXPIRE", ukey, "172800"]]))[0]
        limit = info[kind]
        if int(count) > limit:
            return False, 429, f"Daily {kind} limit reached ({limit}/day)"
        return True, 200, "ok"
    except Exception:
        return False, 503, "Key service temporarily unavailable"
