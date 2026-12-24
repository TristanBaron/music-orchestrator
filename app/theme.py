"""CSS personnalisé de Jellyfin (thème Abyss ou autre) : la page y lit ses couleurs.

Le CSS n'est pas analysé ici : le navigateur le charge dans un document isolé et mesure les couleurs obtenues
(voir « Thème » dans static/app.js), ce qui marche avec n'importe quel thème.
"""
import time

import httpx

from . import config

TTL = 300           # secondes
MAX_CSS = 1_000_000
_cache: tuple[float, str] | None = None


async def css() -> str:
    """CSS défini dans Tableau de bord > Général. Vide si Jellyfin est injoignable : la page garde son apparence."""
    global _cache
    if not config.JELLYFIN_URL:
        return ""
    if _cache and time.time() - _cache[0] < TTL:
        return _cache[1]
    try:
        async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=8) as c:
            r = await c.get("/Branding/Css")  # route publique de Jellyfin, 204 si aucun CSS
            r.raise_for_status()
    except httpx.HTTPError:
        return _cache[1] if _cache else ""
    text = r.text if len(r.text) <= MAX_CSS else ""
    _cache = (time.time(), text)
    return text
