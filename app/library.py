"""Ce qui est déjà téléchargé (étiquettes de la recherche).

Avec MUSIC_DIR, seuls les fichiers présents sur le disque comptent (tags lus par libindex). Sans MUSIC_DIR, ou tant que
la première lecture du dossier n'est pas finie : historique des téléchargements + index de la bibliothèque Jellyfin."""
import asyncio
import logging
import os
import time

import httpx

from . import config, db, libindex, matching, playlists, ytm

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
_disk = {"index": None, "version": None}  # index des fichiers, refait quand libindex change


# ------------------------------------------------------------------ construction de l'index
def build(items: list[dict]) -> Index:
    """Index en mémoire à partir des morceaux (type Audio) renvoyés par Jellyfin, ou des fichiers (voir _disk_index)."""
    idx = Index()
    for it in items:
        artists = it.get("Artists") or ([it["AlbumArtist"]] if it.get("AlbumArtist") else [])
        artist = ", ".join(artists)
        album_artist = it.get("AlbumArtist") or artist
        ticks = it.get("RunTimeTicks") or 0
        track = {"type": "track", "title": it.get("Name", ""), "artist": artist,
                 "duration": round(ticks / 10_000_000) or None, "path": it.get("Path")}
        idx.tracks += 1
        for n in matching.names(artist) | matching.names(album_artist):
            idx.by_artist.setdefault(n, []).append(track)
        idx.by_title.setdefault(matching.core_title(track["title"]), []).append(track)

        album = it.get("Album")
        if album:
            key = it.get("AlbumId") or (matching.normalize(album), matching.normalize(album_artist))
            a = idx.albums.get(key)
            if a is None:
                a = idx.albums[key] = {"type": "album", "title": album, "artist": album_artist, "count": 0, "paths": []}
                for n in matching.names(album_artist):
                    idx.album_by_artist.setdefault(n, []).append(a)
                idx.album_by_title.setdefault(matching.core_title(album), []).append(a)
            a["count"] += 1
            a["paths"].append(it.get("Path"))
    idx.loaded_at = time.time()
    return idx


async def _fetch_all() -> list[dict]:
    items, start = [], 0
    async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=60,
                                 headers=config.jellyfin_headers()) as c:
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


async def disk_loop() -> None:
    """Relit le dossier musique au démarrage puis régulièrement (seuls les fichiers nouveaux ou modifiés sont ouverts)."""
    while True:
        if playlists.enabled():
            try:
                res = await asyncio.to_thread(libindex.scan)
                if res["indexed"] or res["removed"]:
                    log.info("Dossier musique : %(files)d fichiers, %(indexed)d lus, %(removed)d disparus", res)
            except Exception as e:
                log.warning("Lecture du dossier musique impossible : %s", e)
        await asyncio.sleep(config.LIBRARY_REFRESH_MINUTES * 60)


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
def _best(cands, probe: dict, usable=lambda c: True):
    """Meilleure correspondance acceptée par `usable` (vérifié seulement pour les candidats assez ressemblants)."""
    scored = [(matching.score(probe, c), c) for c in cands]
    for s, c in sorted(scored, key=lambda x: x[0], reverse=True):
        if s < config.MATCH_THRESHOLD:
            return None
        if usable(c):
            return c
    return None


def _candidates(by_artist: dict, by_title: dict, r: dict) -> list:
    found = {}
    for n in matching.names(r.get("artist", "")):
        for e in by_artist.get(n, ()):
            found[id(e)] = e
    for e in by_title.get(matching.core_title(r["title"]), ()):
        found[id(e)] = e
    return list(found.values())


def _probe(r: dict) -> dict:
    return {"title": r["title"], "artist": r.get("artist", ""), "type": r["type"],
            "duration": r.get("duration") if r["type"] == "track" else None}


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


def _disk_index() -> Index:
    v = libindex.version()
    if _disk["index"] is None or _disk["version"] != v:
        items = []
        for f in libindex.rows():
            # Sans artiste d'album, le dossier distingue deux albums de même nom (« Greatest Hits »…)
            key = (matching.normalize(f["album"]), matching.normalize(f["albumartist"]) or os.path.dirname(f["path"]))
            items.append({"Name": f["title"], "Artists": [f["artist"]] if f["artist"] else [], "AlbumArtist": f["albumartist"],
                          "Album": f["album"], "AlbumId": key, "Path": f["path"],
                          "RunTimeTicks": (f["duration"] or 0) * 10_000_000})
        _disk.update(index=build(items), version=v)
    return _disk["index"]


def album_files(r: dict) -> list[str]:
    """Fichiers encore présents (chemins relatifs) de l'album correspondant à ce résultat."""
    idx = _disk_index()
    album = _best(_candidates(idx.album_by_artist, idx.album_by_title, r), _probe(r),
                  lambda a: any(map(libindex.exists, a["paths"])))
    return [p for p in album["paths"] if libindex.exists(p)] if album else []


def _annotate_disk(results: list[dict]) -> list[dict]:
    """Étiquettes d'après les seuls fichiers présents. Retourne les albums dont le nombre de titres reste à demander."""
    idx, pending = _disk_index(), []
    # L'historique ne sert qu'à retrouver le fichier d'un titre dont les tags diffèrent du résultat affiché.
    rows = [h for h in db.completed() if h.get("path") and h.get("type") == "track" and libindex.exists(h["path"])]
    for r in results:
        if r["type"] == "track":
            if (_best(_candidates(idx.by_artist, idx.by_title, r), _probe(r), lambda t: libindex.exists(t["path"]))
                    or _in_history(r, rows)):
                r["owned"] = {"state": "complete", "where": ["bibliothèque"], "have": None, "total": None}
        elif files := album_files(r):
            have, total = len(files), r.get("tracks")
            r["owned"] = {"state": _album_state(have, total), "where": ["bibliothèque"], "have": have, "total": total}
            if total is None and r["source"] == "ytmusic":
                pending.append(r)
    return pending


async def annotate(results: list[dict]) -> None:
    """Ajoute `owned` ({state, where, have, total}) aux résultats déjà présents."""
    if playlists.enabled() and libindex.ready():
        pending = await asyncio.to_thread(_annotate_disk, results)
    else:
        pending = _annotate_jellyfin(results)

    async def fill(r):
        r["tracks"] = await ytm.album_track_count(r["id"])
        o = r["owned"]
        o["total"] = r["tracks"]
        o["state"] = _album_state(o["have"], o["total"])
    await asyncio.gather(*(fill(r) for r in pending), return_exceptions=True)


def _annotate_jellyfin(results: list[dict]) -> list[dict]:
    """Sans accès aux fichiers : historique et index Jellyfin (un fichier supprimé reste donc dans l'historique)."""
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
    return pending
