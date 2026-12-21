import asyncio
import re
from pathlib import Path
from typing import Literal
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, deezer, jobs, library, matching, qobuz, ytm

@asynccontextmanager
async def lifespan(_app):
    db.init()
    task = asyncio.create_task(library.loop())  # index de la bibliothèque Jellyfin, rafraîchi périodiquement
    yield
    task.cancel()


app = FastAPI(title="Music orchestrator", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/search")
async def search(q: str, type: Literal["track", "album"] = "track"):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(400, "requête trop courte")
    lim = config.SEARCH_LIMIT
    q_res, y_res = await asyncio.gather(
        qobuz.search(q, type, lim), ytm.search(q, type, lim), return_exceptions=True
    )
    errors = {}
    if isinstance(q_res, Exception):
        errors["qobuz"], q_res = str(q_res), []
    if isinstance(y_res, Exception):
        errors["ytmusic"], y_res = str(y_res), []

    results = list(q_res)
    for y in y_res:
        best = max((matching.score(y, qi) for qi in q_res), default=0.0)
        y["match"] = round(best, 2)
        # Doublon d'un résultat Qobuz : on le signale, c'est la page qui le masque ou l'affiche.
        y["duplicate"] = best >= config.MATCH_THRESHOLD
        results.append(y)
    await library.annotate(results)
    return {"results": results, "errors": errors}


@app.get("/api/library/status")
async def library_status():
    return library.status()


@app.post("/api/library/refresh", status_code=202)
async def library_refresh():
    asyncio.get_running_loop().create_task(library.refresh())
    return {"started": True}


class DownloadReq(BaseModel):
    source: Literal["qobuz", "ytmusic"]
    type: Literal["track", "album"]
    id: str
    title: str = ""
    artist: str = ""
    duration: int | None = None


@app.post("/api/download", status_code=202)
async def download(req: DownloadReq):
    return jobs.submit(req.model_dump())


@app.get("/api/jobs")
async def list_jobs():
    return sorted(jobs.JOBS.values(), key=lambda j: j["created"], reverse=True)[:50]

_ID = re.compile(r"[A-Za-z0-9_-]{5,64}")

@app.get("/api/preview/deezer")
async def preview_deezer(type: Literal["track", "album"], title: str, artist: str = "", duration: int | None = None):
    try:
        res = await deezer.find_preview(type, title, artist, duration)
    except Exception as e:
        raise HTTPException(502, str(e)[:200])
    if not res:
        raise HTTPException(404, "Aucun extrait correspondant sur Deezer")
    return res


@app.get("/api/preview/youtube")
async def preview_youtube(source: Literal["qobuz", "ytmusic"], type: Literal["track", "album"], id: str,
                          title: str = "", artist: str = "", duration: int | None = None):
    if source == "ytmusic" and not _ID.fullmatch(id):
        raise HTTPException(400, "identifiant invalide")
    try:
        res = await ytm.resolve_embed(type, source, id, title, artist, duration)
    except Exception as e:
        raise HTTPException(502, str(e)[:200])
    if not res:
        raise HTTPException(404, "Aucune vidéo correspondante sur YouTube Music")
    return res

@app.get("/api/history")
async def history(limit: int = 200):
    return db.recent(min(max(limit, 1), 1000))

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")
