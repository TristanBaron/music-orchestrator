"""Suivi des demandes de téléchargement (en mémoire) et dispatch vers qobuz-dl / yubal."""
import asyncio
import time
import uuid

import httpx

from . import config, jellyfin, qobuz, ytm

JOBS: dict[str, dict] = {}
_qobuz_lock = asyncio.Semaphore(1)  # un seul qobuz-dl à la fois (rate limit + base de suivi)


def _new(req: dict) -> dict:
    job = {
        "id": uuid.uuid4().hex[:8],
        "source": req["source"],
        "type": req["type"],
        "title": req.get("title", ""),
        "artist": req.get("artist", ""),
        "status": "queued",
        "progress": None,
        "detail": "",
        "created": time.time(),
    }
    JOBS[job["id"]] = job
    return job


def submit(req: dict) -> dict:
    job = _new(req)
    runner = _run_qobuz if req["source"] == "qobuz" else _run_yubal
    asyncio.get_running_loop().create_task(_guard(job, runner(job, req)))
    return job


async def _guard(job: dict, coro):
    try:
        await coro
    except Exception as e:
        job.update(status="failed", detail=str(e)[:400])
    if job["status"] == "completed":
        jellyfin.schedule_refresh()


async def _run_qobuz(job: dict, req: dict):
    url = qobuz.download_url(req["type"], req["id"])
    async with _qobuz_lock:
        job["status"] = "downloading"
        ok, tail = await asyncio.to_thread(qobuz.run_download, url)
    job.update(status="completed" if ok else "failed", detail=tail, progress=1.0 if ok else None)


async def _run_yubal(job: dict, req: dict):
    url = await ytm.resolve_url(req["type"], req["id"])
    async with httpx.AsyncClient(base_url=config.YUBAL_URL, timeout=20) as c:
        r = await c.post("/api/jobs", json={"url": url})
        if r.status_code == 409:
            raise RuntimeError("file d'attente yubal pleine, réessaie plus tard")
        r.raise_for_status()
        yid = r.json()["id"]
        job["status"] = "downloading"
        deadline = time.time() + 3600
        while time.time() < deadline:
            await asyncio.sleep(3)
            data = (await c.get("/api/jobs")).json()
            y = next((j for j in data.get("jobs", []) if j["id"] == yid), None)
            if y is None:
                raise RuntimeError("job introuvable côté yubal")
            job["progress"] = y.get("progress")
            job["detail"] = y.get("status", "")
            if y["status"] == "completed":
                job["status"] = "completed"
                return
            if y["status"] in ("failed", "cancelled"):
                raise RuntimeError(f"yubal : {y['status']}")
    raise RuntimeError("timeout yubal")
