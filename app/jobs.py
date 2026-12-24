"""Suivi des demandes de téléchargement (en mémoire) et dispatch vers qobuz-dl / yubal."""
import asyncio
import time
import uuid

import httpx

from . import config, db, jellyfin, libindex, matching, playlists, qobuz, ytm

JOBS: dict[str, dict] = {}
_index_lock = asyncio.Lock()          # une seule lecture de la bibliothèque à la fois (la première peut être longue)
_locks: dict[str, asyncio.Lock] = {}  # un seul qobuz-dl à la fois PAR compte Qobuz (rate limit + base de suivi)


def _lock(access: dict | None) -> asyncio.Lock:
    return _locks.setdefault(access["key"] if access else "shared", asyncio.Lock())


def _new(req: dict, user: dict) -> dict:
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
        "user_id": user["id"],
        "user_name": user["name"],
        "playlist": ", ".join(p["name"] for p in req.get("playlists") or []) or None,  # affiché dans l'historique
        "playlist_files": [p["id"] for p in req.get("playlists") or []],             # .m3u à compléter (déjà validés)
    }
    JOBS[job["id"]] = job
    db.save(job)
    return job


def submit(req: dict, user: dict, access: dict | None) -> dict:
    """access : compte Qobuz de l'utilisateur (voir auth.qobuz_access), None = pas de Qobuz (YouTube/yubal seulement)."""
    job = _new(req, user)
    runner = _run_qobuz if req["source"] == "qobuz" else _run_ytmusic
    asyncio.get_running_loop().create_task(_guard(job, _run(job, req, access, runner)))
    return job


async def _run(job: dict, req: dict, access: dict | None, runner) -> None:
    if not await _use_owned(job, req):
        await runner(job, req, access)


async def _use_owned(job: dict, req: dict, rescan: bool = True) -> bool:
    """Titre destiné à une playlist et déjà dans la bibliothèque : on garde le fichier existant, sans télécharger
    (qobuz-dl ignorerait ce titre et rien ne serait ajouté). Sans playlist choisie, un re-téléchargement reste possible."""
    if req["type"] != "track" or not job["playlist_files"]:
        return False
    wanted = (req.get("title", ""), req.get("artist", ""), req.get("duration"))
    try:
        async with _index_lock:
            hit = await asyncio.to_thread(libindex.find, *wanted)
            if not hit and rescan:  # index peut-être en retard sur le disque
                await asyncio.to_thread(libindex.scan)
                hit = await asyncio.to_thread(libindex.find, *wanted)
    except Exception:
        return False  # index illisible : téléchargement normal
    if not hit:
        return False
    job.update(status="completed", progress=1.0, note="Déjà dans la bibliothèque, rien téléchargé")
    job["owned_file"] = hit
    return True


async def _guard(job: dict, coro):
    try:
        await coro
    except Exception as e:
        job.update(status="failed", detail=str(e)[:400])
    owned = job.pop("owned_file", None)
    if job["status"] == "completed" and job.get("playlist_files"):
        try:
            if owned:
                note = await asyncio.to_thread(playlists.add_to, job["playlist_files"], [owned])
            else:  # marge de 3 s : horloge / horodatage des fichiers
                note = await asyncio.to_thread(playlists.add_after_download, job["playlist_files"], job, job["created"] - 3)
        except Exception as e:  # la playlist ne doit jamais faire échouer un téléchargement réussi
            note = f"Playlist : échec ({str(e)[:80]})"
        job["note"] = f"{job['note']} · {note}" if job["note"] else note
    db.save(job)
    if job["status"] == "completed":
        jellyfin.schedule_refresh()


async def _run_qobuz(job: dict, req: dict, access: dict | None):
    url = qobuz.download_url(req["type"], req["id"])
    async with _lock(access):
        job["status"] = "downloading"
        ok, tail = await asyncio.to_thread(qobuz.run_download, url, access)
    job.update(status="completed" if ok else "failed", detail=tail, progress=1.0 if ok else None)


async def _run_ytmusic(job: dict, req: dict, access: dict | None):
    """Un résultat YouTube peut exister sur Qobuz sans être dans les premiers résultats : on vérifie
    avec une recherche ciblée « artiste titre » avant de se rabattre sur yubal."""
    try:
        if access is None:
            raise LookupError("pas d'accès Qobuz pour cet utilisateur")
        cands = await qobuz.search(f"{req.get('artist', '')} {req.get('title', '')}".strip(), req["type"], 8, access)
        probe = {"title": req.get("title", ""), "artist": req.get("artist", ""),
                 "duration": req.get("duration"), "type": req["type"]}
        best = max(cands, key=lambda c: matching.score(probe, c), default=None)
        if best and matching.score(probe, best) >= config.MATCH_THRESHOLD:
            # Titre possédé sous le nom que lui donne Qobuz (la bibliothèque vient d'être relue)
            if await _use_owned(job, {**req, **{k: best.get(k) for k in ("title", "artist", "duration")}}, rescan=False):
                return
            job.update(source="qobuz", note="Trouvé sur Qobuz, téléchargé en qualité Qobuz")
            return await _run_qobuz(job, {**req, "id": best["id"], "source": "qobuz"}, access)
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
