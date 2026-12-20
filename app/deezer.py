"""Extraits de 30 s via l'API publique de Deezer (sans clé)."""
import re
import time

import httpx

from . import config, matching

API = "https://api.deezer.com"
_cache: dict[tuple, tuple[float, dict | None]] = {}
_TTL_OK, _TTL_MISS = 600, 60  # les URL d'extraits sont signées et expirent : pas de cache long


async def _get(path: str, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(base_url=API, timeout=10) as c:
        r = await c.get(path, params=params)
        r.raise_for_status()
        data = r.json()
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError("Deezer indisponible : " + str(data["error"].get("message", "")))
    return data


def _q(s: str) -> str:
    return s.replace('"', " ").strip()


def _https(url: str) -> str:
    # Deezer renvoie parfois du http:// : bloqué comme « contenu mixte » si ta page est en HTTPS.
    return re.sub(r"^http://", "https://", url)


def _queries(kind: str, title: str, artist: str) -> list[str]:
    base = matching.strip_brackets(title)
    first = re.split(r"[,&]", artist)[0].strip()
    field = "track" if kind == "track" else "album"
    return [f'artist:"{_q(first)}" {field}:"{_q(base)}"', f"{first} {base}".strip()]


async def _best(kind: str, probe: dict, queries: list[str], need_preview: bool):
    for q in queries:
        data = await _get(f"/search/{kind}", {"q": q, "limit": 10})
        best, best_score = None, 0.0
        for it in data.get("data", []):
            if need_preview and not it.get("preview"):
                continue
            cand = {"title": it.get("title", ""), "artist": (it.get("artist") or {}).get("name", ""),
                    "duration": it.get("duration"), "type": kind}
            s = matching.score(probe, cand)
            if s > best_score:
                best, best_score = (it, cand), s
        if best and best_score >= config.PREVIEW_THRESHOLD:
            return best
    return None


async def _track(title: str, artist: str, duration: int | None) -> dict | None:
    probe = {"title": title, "artist": artist, "duration": duration, "type": "track"}
    found = await _best("track", probe, _queries("track", title, artist), need_preview=True)
    if not found:
        return None
    it, cand = found
    return {"url": _https(it["preview"]), "title": cand["title"], "artist": cand["artist"], "note": ""}


async def _album(title: str, artist: str) -> dict | None:
    probe = {"title": title, "artist": artist, "type": "album"}
    found = await _best("album", probe, _queries("album", title, artist), need_preview=False)
    if not found:
        return None
    it, _ = found
    tracks = await _get(f"/album/{it['id']}/tracks", {"limit": 10})
    for t in tracks.get("data", []):
        if t.get("preview"):
            return {"url": _https(t["preview"]), "title": t.get("title", ""),
                    "artist": (t.get("artist") or {}).get("name", ""), "note": "premier titre de l'album"}
    return None


async def find_preview(kind: str, title: str, artist: str, duration: int | None = None) -> dict | None:
    key = (kind, matching.normalize(title), matching.normalize(artist))
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    res = await (_track(title, artist, duration) if kind == "track" else _album(title, artist))
    _cache[key] = (time.time() + (_TTL_OK if res else _TTL_MISS), res)
    return res