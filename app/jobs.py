"""Suivi des demandes de téléchargement (en mémoire) et dispatch vers qobuz-dl / yubal."""
import asyncio
import time
import uuid

import httpx

from . import config, db, jellyfin, matching, qobuz, ytm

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
        "note": "",
        "item_source": req["source"],   # résultat d'origine (une demande YouTube peut être redirigée vers Qobuz)
        "item_id": req["id"],
        "duration": req.get("duration"),
        "created": time.time(),
    }
    JOBS[job["id"]] = job
    db.save(job)
    return job


def submit(req: dict) -> dict:
    job = _new(req)
    runner = _run_qobuz if req["source"] == "qobuz" else _run_ytmusic
    asyncio.get_running_loop().create_task(_guard(job, runner(job, req)))
    return job


async def _guard(job: dict, coro):
    try:
        await coro
    except Exception as e:
        job.update(status="failed", detail=str(e)[:400])
    db.save(job)
    if job["status"] == "completed":
        jellyfin.schedule_refresh()


async def _run_qobuz(job: dict, req: dict):
    url = qobuz.download_url(req["type"], req["id"])
    async with _qobuz_lock:
        job["status"] = "downloading"
        ok, tail = await asyncio.to_thread(qobuz.run_download, url)
    job.update(status="completed" if ok else "failed", detail=tail, progress=1.0 if ok else None)

async def _run_ytmusic(job: dict, req: dict):
    """Un résultat YouTube peut exister sur Qobuz sans être dans les premiers résultats : on vérifie
    avec une recherche ciblée « artiste titre » avant de se rabattre sur yubal."""
    try:
        cands = await qobuz.search(f"{req.get('artist', '')} {req.get('title', '')}".strip(), req["type"], 8)
        probe = {"title": req.get("title", ""), "artist": req.get("artist", ""),
                 "duration": req.get("duration"), "type": req["type"]}
        best = max(cands, key=lambda c: matching.score(probe, c), default=None)
        if best and matching.score(probe, best) >= config.MATCH_THRESHOLD:
            job.update(source="qobuz", note="Trouvé sur Qobuz, téléchargé en qualité Qobuz")
            return await _run_qobuz(job, {**req, "id": best["id"], "source": "qobuz"})
    except Exception:
        pass  # Qobuz indisponible : on continue avec yubal
    await _run_yubal(job, req)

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
