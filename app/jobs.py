"""Suivi des demandes de téléchargement (en mémoire) et dispatch vers qobuz-dl / yubal."""
import asyncio
import os
import time
import uuid

import httpx

from . import config, db, jellyfin, libindex, library, matching, playlists, qobuz, ytm

JOBS: dict[str, dict] = {}
ALREADY = "Déjà dans la bibliothèque, rien téléchargé"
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
    """Titre destiné à une playlist et déjà dans la bibliothèque : on garde le fichier existant, sans télécharger.
    Sans playlist choisie, un re-téléchargement reste possible."""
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
    job.update(status="completed", progress=1.0, note=ALREADY)
    job["owned_file"] = hit
    return True


async def _finish(job: dict, owned: tuple[str, dict] | None) -> str:
    """Retrouve le ou les fichiers obtenus, les indexe et complète les playlists. Retourne la note à afficher : un
    téléchargement « réussi » qui n'a rien apporté doit se voir."""
    notes, track = [], job["type"] == "track"
    if owned:
        picked = [owned]
    else:  # marge de 3 s : horloge / horodatage des fichiers
        picked = await asyncio.to_thread(playlists.downloaded, job, job["created"] - 3)
        if picked and track:
            await asyncio.to_thread(libindex.add, *picked[0])
        else:  # album (les fichiers déjà là comptent aussi), ou rien de nouveau : on relit le dossier
            async with _index_lock:
                await asyncio.to_thread(libindex.scan)
        if not picked:
            if track:
                hit = await asyncio.to_thread(libindex.find, job["title"], job["artist"], job.get("duration"))
                picked = [hit] if hit else []
                present = bool(hit)
            else:
                present = bool(await asyncio.to_thread(library.album_files, job))
            notes.append(ALREADY if present else "Attention : aucun nouveau fichier trouvé dans le dossier musique")
    if picked and track:
        job["path"] = os.path.relpath(picked[0][0], config.MUSIC_DIR).replace(os.sep, "/")
    if job.get("playlist_files"):
        notes.append(await asyncio.to_thread(playlists.add_to, job["playlist_files"], picked) if picked
                     else "Playlists : rien ajouté")
    return " · ".join(notes)


async def _guard(job: dict, coro):
    try:
        await coro
    except Exception as e:
        job.update(status="failed", detail=str(e)[:400])
    owned = job.pop("owned_file", None)
    if job["status"] == "completed" and playlists.enabled():
        try:
            note = await _finish(job, owned)
        except Exception as e:  # le repérage du fichier ne doit jamais faire échouer un téléchargement réussi
            note = f"{'Playlist' if job.get('playlist_files') else 'Vérification du fichier'} : échec ({str(e)[:80]})"
        job["note"] = " · ".join(x for x in (job["note"], note) if x)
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
            job.update(source="qobuz", note="Trouvé aussi sur Qobuz : version Qobuz choisie")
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
