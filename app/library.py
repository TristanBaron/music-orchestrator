"""Ce qui est déjà téléchargé : historique des téléchargements + index de la bibliothèque Jellyfin."""
import asyncio
import logging
import time

import httpx

from . import config, db, matching, ytm

log = logging.getLogger("library")


class Index:
    def __init__(self):
        self.tracks = 0
        self.albums: dict = {}
        self.by_artist: dict[str, list] = {}
        self.by_title: dict[str, list] = {}
        self.album_by_artist: dict[str, list] = {}
        self.album_by_title: dict[str, list] = {}
        self.loaded_at: float | None = None


_state = {"index": Index(), "error": None}


# ------------------------------------------------------------------ construction de l'index
def build(items: list[dict]) -> Index:
    """Index en mémoire à partir des morceaux (type Audio) renvoyés par Jellyfin."""
    idx = Index()
    for it in items:
        artists = it.get("Artists") or ([it["AlbumArtist"]] if it.get("AlbumArtist") else [])
        artist = ", ".join(artists)
        album_artist = it.get("AlbumArtist") or artist
        ticks = it.get("RunTimeTicks") or 0
        track = {"type": "track", "title": it.get("Name", ""), "artist": artist,
                 "duration": round(ticks / 10_000_000) or None}
        idx.tracks += 1
        for n in matching.names(artist) | matching.names(album_artist):
            idx.by_artist.setdefault(n, []).append(track)
        idx.by_title.setdefault(matching.core_title(track["title"]), []).append(track)

        album = it.get("Album")
        if album:
            key = it.get("AlbumId") or (matching.normalize(album), matching.normalize(album_artist))
            a = idx.albums.get(key)
            if a is None:
                a = idx.albums[key] = {"type": "album", "title": album, "artist": album_artist, "count": 0}
                for n in matching.names(album_artist):
                    idx.album_by_artist.setdefault(n, []).append(a)
                idx.album_by_title.setdefault(matching.core_title(album), []).append(a)
            a["count"] += 1
    idx.loaded_at = time.time()
    return idx


async def _fetch_all() -> list[dict]:
    items, start = [], 0
    async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=60,
                                 headers={"X-Emby-Token": config.JELLYFIN_API_KEY}) as c:
        while True:
            r = await c.get("/Items", params={
                "IncludeItemTypes": "Audio", "Recursive": "true", "StartIndex": start, "Limit": 5000,
                "EnableImages": "false", "EnableUserData": "false", "EnableTotalRecordCount": "true"})
            r.raise_for_status()
            data = r.json()
            page = data.get("Items", [])
            items += page
            start += len(page)
            if not page or start >= data.get("TotalRecordCount", 0):
                return items


async def refresh() -> None:
    if not (config.JELLYFIN_URL and config.JELLYFIN_API_KEY):
        _state["error"] = "Jellyfin non configuré (JELLYFIN_URL / JELLYFIN_API_KEY)"
        return
    try:
        items = await _fetch_all()
        _state["index"] = await asyncio.to_thread(build, items)
        _state["error"] = None
        log.info("Index Jellyfin : %d morceaux", len(items))
    except Exception as e:
        _state["error"] = str(e)[:200]
        log.warning("Lecture de la bibliothèque Jellyfin impossible : %s", e)


async def loop() -> None:
    while True:
        await refresh()
        await asyncio.sleep(config.LIBRARY_REFRESH_MINUTES * 60)


def schedule_refresh(delay: float = 60) -> None:
    async def later():
        await asyncio.sleep(delay)
        await refresh()
    asyncio.get_running_loop().create_task(later())


def status() -> dict:
    idx = _state["index"]
    return {"enabled": bool(config.JELLYFIN_URL and config.JELLYFIN_API_KEY), "ready": idx.loaded_at is not None,
            "tracks": idx.tracks, "albums": len(idx.albums), "loaded_at": idx.loaded_at, "error": _state["error"]}


# ------------------------------------------------------------------ correspondances
def _best(cands, probe: dict):
    best, best_score = None, 0.0
    for c in cands:
        s = matching.score(probe, c)
        if s > best_score:
            best, best_score = c, s
    return best if best_score >= config.MATCH_THRESHOLD else None


def _candidates(by_artist: dict, by_title: dict, r: dict) -> list:
    found = {}
    for n in matching.names(r.get("artist", "")):
        for e in by_artist.get(n, ()):
            found[id(e)] = e
    for e in by_title.get(matching.core_title(r["title"]), ()):
        found[id(e)] = e
    return list(found.values())


def _in_history(r: dict, rows: list[dict]) -> bool:
    probe = {"title": r["title"], "artist": r.get("artist", ""), "duration": r.get("duration"), "type": r["type"]}
    same_type = [row for row in rows if row.get("type") == r["type"]]
    if any(row.get("item_source") == r["source"] and row.get("item_id") == r["id"] for row in same_type):
        return True
    # Même morceau téléchargé via l'autre source (ex. demandé sur YouTube, pris sur Qobuz).
    return _best(same_type, probe) is not None


def _album_state(have: int, total: int | None) -> str:
    if total is None:
        return "present"
    return "complete" if have >= total else "partial"


async def annotate(results: list[dict]) -> None:
    """Ajoute `owned` ({state, where, have, total}) aux résultats déjà présents (historique ou Jellyfin)."""
    rows = db.completed()
    idx = _state["index"]
    ready = idx.loaded_at is not None
    pending = []
    for r in results:
        where, state, have, total = [], "none", None, None
        if _in_history(r, rows):
            where.append("historique")
            state = "complete"
        if ready:
            if r["type"] == "track":
                probe = {"title": r["title"], "artist": r.get("artist", ""), "duration": r.get("duration"), "type": "track"}
                if _best(_candidates(idx.by_artist, idx.by_title, r), probe):
                    where.append("bibliothèque")
                    state = "complete"
            else:
                probe = {"title": r["title"], "artist": r.get("artist", ""), "type": "album"}
                album = _best(_candidates(idx.album_by_artist, idx.album_by_title, r), probe)
                if album:
                    where.append("bibliothèque")
                    have, total = album["count"], r.get("tracks")
                    if state != "complete":
                        if total is None and r["source"] == "ytmusic":
                            pending.append(r)  # nombre de titres attendu : demandé seulement pour les albums candidats
                        state = _album_state(have, total)
        if where:
            r["owned"] = {"state": state, "where": where, "have": have, "total": total}

    async def fill(r):
        r["tracks"] = await ytm.album_track_count(r["id"])
        o = r["owned"]
        o["total"] = r["tracks"]
        o["state"] = _album_state(o["have"], o["total"])
    await asyncio.gather(*(fill(r) for r in pending), return_exceptions=True)