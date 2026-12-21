import asyncio
import logging

import httpx

from . import config, library

log = logging.getLogger("jellyfin")
_pending = False


async def _refresh_later():
    global _pending
    await asyncio.sleep(config.JELLYFIN_REFRESH_DELAY)
    _pending = False
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"{config.JELLYFIN_URL}/Library/Refresh",
                             headers={"X-Emby-Token": config.JELLYFIN_API_KEY})
            r.raise_for_status()
        log.info("Scan Jellyfin déclenché")
        library.schedule_refresh(60)  # laisse à Jellyfin le temps de scanner avant de relire son index
    except Exception as e:  # ne doit jamais casser un job
        log.warning("Scan Jellyfin impossible : %s", e)


def schedule_refresh():
    """Regroupe plusieurs fins de téléchargement en un seul scan (la bibliothèque est sur HDD)."""
    global _pending
    if not (config.JELLYFIN_URL and config.JELLYFIN_API_KEY) or _pending:
        return
    _pending = True
    asyncio.get_running_loop().create_task(_refresh_later())
