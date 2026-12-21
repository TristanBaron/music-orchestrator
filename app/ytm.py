"""YouTube Music : recherche (ytmusicapi, sans clé) et résolution d'URL pour yubal."""
import asyncio

from ytmusicapi import YTMusic

_yt: YTMusic | None = None


def _get() -> YTMusic:
    global _yt
    if _yt is None:
        _yt = YTMusic()
    return _yt


def _search_sync(query: str, kind: str, limit: int) -> list[dict]:
    filt = "songs" if kind == "track" else "albums"
    out = []
    for r in _get().search(query, filter=filt, limit=limit):
        artists = ", ".join(a["name"] for a in (r.get("artists") or []) if a.get("name"))
        thumbs = r.get("thumbnails") or []
        item = {
            "source": "ytmusic",
            "type": kind,
            "title": r.get("title", ""),
            "artist": artists,
            "year": r.get("year") or "",
            "cover": thumbs[-1]["url"] if thumbs else None,
        }
        if kind == "track":
            if not r.get("videoId"):
                continue
            item.update(id=r["videoId"], album=(r.get("album") or {}).get("name", ""),
                        duration=r.get("duration_seconds"))
        else:
            if not r.get("browseId"):
                continue
            item.update(id=r["browseId"], album=r.get("title", ""), duration=None)
        out.append(item)
    return out


async def search(query: str, kind: str, limit: int) -> list[dict]:
    return await asyncio.to_thread(_search_sync, query, kind, limit)


def _resolve_sync(kind: str, item_id: str) -> str:
    if kind == "track":
        return f"https://music.youtube.com/watch?v={item_id}"
    album = _get().get_album(item_id)
    return f"https://music.youtube.com/playlist?list={album['audioPlaylistId']}"


async def resolve_url(kind: str, item_id: str) -> str:
    return await asyncio.to_thread(_resolve_sync, kind, item_id)

# ---- Aperçu : lecteur YouTube intégré ---------------------------------------------------------
def _embed_info(kind: str, source: str, item_id: str, title: str, artist: str, duration) -> dict | None:
    from . import config, matching

    probe = {"title": title, "artist": artist, "duration": duration, "type": kind}

    def best_match() -> dict | None:
        best, best_score = None, 0.0
        for r in _search_sync(f"{artist} {title}".strip(), kind, 8):
            s = matching.score(probe, r)
            if s > best_score:
                best, best_score = r, s
        return best if best and best_score >= config.PREVIEW_THRESHOLD else None

    if kind == "track":
        vid = item_id if source == "ytmusic" else (best_match() or {}).get("id")
        if not vid:
            return None
        return {"embed": f"https://www.youtube-nocookie.com/embed/{vid}?playsinline=1&rel=0&autoplay=1",
                "link": f"https://music.youtube.com/watch?v={vid}"}

    browse = item_id if source == "ytmusic" else (best_match() or {}).get("id")
    if not browse:
        return None
    pl = _get().get_album(browse)["audioPlaylistId"]
    return {"embed": f"https://www.youtube-nocookie.com/embed/videoseries?list={pl}&playsinline=1&rel=0&autoplay=1",
            "link": f"https://music.youtube.com/playlist?list={pl}"}


async def resolve_embed(kind: str, source: str, item_id: str, title: str, artist: str, duration=None):
    return await asyncio.to_thread(_embed_info, kind, source, item_id, title, artist, duration)

_album_counts: dict[str, int] = {}


def _album_track_count_sync(browse_id: str) -> int:
    if browse_id not in _album_counts:
        _album_counts[browse_id] = len(_get().get_album(browse_id).get("tracks") or [])
    return _album_counts[browse_id]


async def album_track_count(browse_id: str) -> int:
    return await asyncio.to_thread(_album_track_count_sync, browse_id)