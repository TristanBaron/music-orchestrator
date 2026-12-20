import asyncio
from pathlib import Path
from typing import Literal
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, jobs, matching, qobuz, ytm

@asynccontextmanager
async def lifespan(_app):
    db.init()
    yield


app = FastAPI(title="Music orchestrator", lifespan=lifespan)
STATIC = Path(__file__).parent / "static"


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/search")
async def search(q: str, type: Literal["track", "album"] = "track", dedupe: bool = True):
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
        # Règle de dispatch : si ça existe sur Qobuz, on masque la version YouTube.
        if dedupe and best >= config.MATCH_THRESHOLD:
            continue
        results.append(y)
    return {"results": results, "errors": errors}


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

@app.get("/api/history")
async def history(limit: int = 200):
    return db.recent(min(max(limit, 1), 1000))

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")
