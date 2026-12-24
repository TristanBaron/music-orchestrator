"""Lecture d'une playlist publique : Qobuz, YouTube Music, Deezer, Spotify -> {title, tracks[...]}.

Chaque titre : {"ref" (identifiant stable dans la playlist source), "title", "artist", "duration" (s ou None),
"qobuz_id" / "video_id" si la source les fournit}.
"""
import asyncio
import json
import re

import httpx

from . import config, deezer, qobuz, ytm

PROVIDERS = {"qobuz": "Qobuz", "ytmusic": "YouTube Music", "deezer": "Deezer", "spotify": "Spotify"}

_DEEZER = re.compile(r"^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?playlist/(\d+)", re.I)
_DEEZER_SHORT = re.compile(r"^https?://(?:link\.deezer\.com/s/[\w-]+|deezer\.page\.link/[\w-]+)", re.I)
_SPOTIFY = re.compile(r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?playlist/([A-Za-z0-9]{10,40})", re.I)
_SPOTIFY_URI = re.compile(r"^spotify:playlist:([A-Za-z0-9]{10,40})$")
_YT = re.compile(r"^https?://(?:music\.|www\.|m\.)?youtube\.com/(?:playlist|watch)\?[^#]*?\blist=([A-Za-z0-9_-]{10,60})", re.I)
_QOBUZ = re.compile(r"^https?://(?:open\.|play\.|www\.)?qobuz\.com/(?:[a-z]{2}-[a-z]{2}/)?playlists?/(?:[^/?#]+/)?(\d+)", re.I)


def parse_url(url: str) -> tuple[str, str] | None:
    """(fournisseur, identifiant) ou None. Les identifiants sont validés : jamais d'URL libre côté requêtes sortantes."""
    url = (url or "").strip()
    for rx, prov in ((_DEEZER, "deezer"), (_SPOTIFY, "spotify"), (_SPOTIFY_URI, "spotify"), (_YT, "ytmusic"), (_QOBUZ, "qobuz")):
        m = rx.match(url)
        if m:
            return prov, m.group(1)
    return None


async def resolve_short(url: str) -> str:
    """Liens courts Deezer (link.deezer.com/s/…) : on suit la redirection vers deezer.com."""
    if not _DEEZER_SHORT.match(url.strip()):
        return url
    url = url.strip()
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as c:
        for _ in range(5):  # chaque étape doit rester chez Deezer : jamais de requête vers une adresse du réseau local
            host = httpx.URL(url).host
            if not (host.endswith(".deezer.com") or host in ("deezer.com", "deezer.page.link")) or parse_url(url):
                break
            r = await c.get(url)
            if not r.is_redirect:
                break
            url = str(r.url.join(r.headers["location"]))
    return url


# ------------------------------------------------------------------ Deezer (API publique)
async def _deezer(pid: str) -> dict:
    meta = await deezer._get(f"/playlist/{pid}")
    tracks, index = [], 0
    while len(tracks) < config.MAX_PLAYLIST_TRACKS:
        page = await deezer._get(f"/playlist/{pid}/tracks", {"index": index, "limit": 100})
        items = page.get("data") or []
        for t in items:
            if t.get("readable") is False or not t.get("title"):
                continue
            tracks.append({"ref": f"deezer:{t['id']}", "title": t["title"],
                           "artist": (t.get("artist") or {}).get("name", ""), "duration": t.get("duration")})
        index += len(items)
        if not items or not page.get("next"):
            break
    return {"title": meta.get("title") or f"Deezer {pid}", "tracks": tracks[:config.MAX_PLAYLIST_TRACKS],
            "truncated": int(meta.get("nb_tracks") or 0) > config.MAX_PLAYLIST_TRACKS}


# ------------------------------------------------------------------ YouTube Music (ytmusicapi)
def _ytm_sync(pid: str) -> dict:
    data = ytm._get().get_playlist(pid, limit=config.MAX_PLAYLIST_TRACKS)
    items = data.get("tracks") or []
    tracks = []
    for t in items:
        if not t.get("videoId") or t.get("isAvailable") is False:
            continue
        artists = ", ".join(a["name"] for a in (t.get("artists") or []) if a.get("name"))
        tracks.append({"ref": f"yt:{t['videoId']}", "title": t.get("title", ""), "artist": artists,
                       "duration": t.get("duration_seconds"), "video_id": t["videoId"]})
    return {"title": data.get("title") or f"YouTube Music {pid}", "tracks": tracks,
            "truncated": len(items) >= config.MAX_PLAYLIST_TRACKS}  # titres indisponibles compris : ils comptent dans la limite


async def _ytmusic(pid: str) -> dict:
    return await asyncio.to_thread(_ytm_sync, pid)


# ------------------------------------------------------------------ Qobuz (via le conteneur qobuz-dl)
async def _qobuz(pid: str, access: dict | None) -> dict:
    data = await qobuz.fetch_playlist(pid, access)
    tracks = [{"ref": f"qobuz:{t['id']}", "title": t["title"], "artist": t.get("artist", ""),
               "duration": t.get("duration"), "qobuz_id": t["id"]} for t in data["tracks"][:config.MAX_PLAYLIST_TRACKS]]
    return {"title": data.get("name") or f"Qobuz {pid}", "tracks": tracks, "truncated": len(data["tracks"]) > config.MAX_PLAYLIST_TRACKS}


# ------------------------------------------------------------------ Spotify (page d'intégration publique, sans compte)
_NEXT_DATA = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _find_key(obj, key):
    """Première valeur de `key` dans une structure JSON imbriquée (le chemin exact change selon les versions)."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


def parse_spotify_embed(html: str, pid: str) -> dict:
    m = _NEXT_DATA.search(html)
    if not m:
        raise RuntimeError("Spotify : format de page inattendu (la page d'intégration a peut-être changé)")
    data = json.loads(m.group(1))
    entity = _find_key(data, "entity")
    entity = entity if isinstance(entity, dict) else {}
    track_list = entity.get("trackList") or _find_key(data, "trackList")
    if not isinstance(track_list, list):
        raise RuntimeError("Spotify : liste de titres introuvable (playlist privée ou format modifié ?)")
    tracks = []
    for t in track_list:
        title = (t.get("title") or "").strip()
        if not title:
            continue
        ms = t.get("duration")
        uri = t.get("uri") or ""
        tracks.append({"ref": "spotify:" + (uri.rsplit(":", 1)[-1] or f"{len(tracks)}-{title}"), "title": title,
                       "artist": (t.get("subtitle") or "").replace("\u00a0", " ").strip(),
                       "duration": round(ms / 1000) if isinstance(ms, (int, float)) else None})
    name = entity.get("name") or entity.get("title") or f"Spotify {pid}"
    # La page d'intégration est limitée (~100 titres) : on prévient plutôt que de synchroniser une playlist tronquée en silence.
    return {"title": str(name), "tracks": tracks, "truncated": len(track_list) >= 100}


async def _spotify(pid: str) -> dict:
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
            "Accept-Language": "en"}) as c:
        r = await c.get(f"https://open.spotify.com/embed/playlist/{pid}")
    if r.status_code == 404:
        raise RuntimeError("Spotify : playlist introuvable ou privée")
    r.raise_for_status()
    return parse_spotify_embed(r.text, pid)


# ------------------------------------------------------------------ point d'entrée
async def fetch(provider: str, pid: str, access: dict | None = None) -> dict:
    try:
        if provider == "deezer":
            res = await _deezer(pid)
        elif provider == "ytmusic":
            res = await _ytmusic(pid)
        elif provider == "qobuz":
            res = await _qobuz(pid, access)
        elif provider == "spotify":
            res = await _spotify(pid)
        else:
            raise RuntimeError("fournisseur inconnu")
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"{PROVIDERS.get(provider, provider)} : erreur HTTP {e.response.status_code}")
    if not res["tracks"]:
        raise RuntimeError("Playlist vide, privée ou illisible")
    # Un même titre peut apparaître deux fois : une seule ligne par référence.
    seen, uniq = set(), []
    for t in res["tracks"]:
        if t["ref"] not in seen:
            seen.add(t["ref"])
            uniq.append(t)
    res["tracks"] = uniq
    return {**res, "provider": provider, "source_id": pid}