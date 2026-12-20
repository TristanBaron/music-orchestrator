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
