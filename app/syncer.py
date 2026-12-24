"""Synchronisation de playlists externes (Qobuz, YouTube Music, Deezer, Spotify) vers des .m3u.

Pour chaque titre de la source, dans l'ordre : déjà dans la bibliothèque ? sinon Qobuz, sinon YouTube Music (yubal).
Les titres trouvés sont ajoutés aux .m3u cibles. Une synchro « active » est relancée selon sa fréquence.
"""
import asyncio
import json
import os
import time
import uuid

from . import auth, config, db, jellyfin, jobs, libindex, matching, playlists, qobuz, sources, ytm

RUNNING: dict[str, dict] = {}   # id -> {"phase", "done", "total", "current", "cancel"}
_run_lock = asyncio.Lock()      # une synchro à la fois (Qobuz / yubal sont séquentiels)
CHECK_EVERY = 60                # secondes entre deux vérifications des synchros dues
MAX_LISTED = 50


class Missing(Exception):
    """Titre introuvable (ni dans la bibliothèque, ni sur Qobuz, ni sur YouTube Music)."""


def owner(owner_id: str) -> dict | None:
    if not config.AUTH_ENABLED:
        return dict(auth.ANON)
    return db.get_user(owner_id)


def new_id() -> str:
    return uuid.uuid4().hex[:10]


# ------------------------------------------------------------------ un titre
def _locate(kind_title: str, kind_artist: str, duration, since: float):
    files = playlists.new_files(since)
    picked = playlists.select("track", kind_title, kind_artist, duration, files)
    return picked[0] if picked else None


async def _acquire(track: dict, access: dict | None) -> tuple[str, dict, str]:
    """Télécharge un titre. Retourne (chemin absolu, tags, origine) ; lève Missing ou une autre exception."""
    title, artist, dur = track["title"], track["artist"], track.get("duration")
    probe = {"title": title, "artist": artist, "duration": dur, "type": "track"}
    qid, q_title, q_artist, q_dur = track.get("qobuz_id"), title, artist, dur
    if not qid and access:
        try:
            cands = await qobuz.search(f"{artist} {title}".strip(), "track", 8, access)
            best = max(cands, key=lambda c: matching.score(probe, c), default=None)
            if best and matching.score(probe, best) >= config.MATCH_THRESHOLD:
                qid, q_title, q_artist, q_dur = best["id"], best["title"], best["artist"], best.get("duration")
        except Exception:
            pass  # Qobuz indisponible : on essaie YouTube
    last_error = None
    if qid:
        since = time.time() - 3
        async with jobs._lock(access):
            ok, tail = await asyncio.to_thread(qobuz.run_download, qobuz.download_url("track", qid), access)
        if ok:
            found = await asyncio.to_thread(_locate, q_title, q_artist, q_dur, since)
            if not found:  # qobuz-dl a pu ignorer un titre déjà téléchargé : on relit la bibliothèque
                await asyncio.to_thread(libindex.scan)
                found = await asyncio.to_thread(libindex.find, q_title, q_artist, q_dur)
            if found:
                return found[0], found[1], "qobuz"
            last_error = "téléchargé sur Qobuz mais fichier introuvable"
        else:
            last_error = "échec Qobuz : " + tail[-120:]
    vid, y_title, y_artist, y_dur = track.get("video_id"), title, artist, dur
    if not vid:
        try:
            cands = await ytm.search(f"{artist} {title}".strip(), "track", 8)
            best = max(cands, key=lambda c: matching.score(probe, c), default=None)
            if best and matching.score(probe, best) >= config.MATCH_THRESHOLD:
                vid, y_title, y_artist, y_dur = best["id"], best["title"], best["artist"], best.get("duration")
        except Exception:
            pass
    if vid:
        since = time.time() - 3
        job = {"status": "queued", "progress": None, "detail": "", "note": ""}
        await jobs._run_yubal(job, {"type": "track", "id": vid})
        found = await asyncio.to_thread(_locate, y_title, y_artist, y_dur, since)
        if not found:
            raise RuntimeError("téléchargé via yubal mais fichier introuvable")
        return found[0], found[1], "yubal"
    if last_error:
        raise RuntimeError(last_error)
    raise Missing("introuvable")


# ------------------------------------------------------------------ une synchro
async def run(sync_id: str, preloaded: dict | None = None) -> None:
    if sync_id in RUNNING:
        return
    RUNNING[sync_id] = {"phase": "En attente", "done": 0, "total": 0, "current": "", "cancel": False}
    try:
        async with _run_lock:
            await _run(sync_id, preloaded)
    finally:
        RUNNING.pop(sync_id, None)


async def _run(sync_id: str, preloaded: dict | None) -> None:
    sync = db.sync_get(sync_id)
    if not sync:
        return
    st = RUNNING[sync_id]
    db.sync_update(sync_id, status="running")
    report = {"total": 0, "present": 0, "downloaded": 0, "missing": [], "failed": [], "added": 0, "removed": 0,
              "truncated": False, "error": None, "warnings": []}
    downloaded_any = False
    try:
        user = owner(sync["owner_id"])
        if not user:
            raise RuntimeError("Le propriétaire de cette synchro n'existe plus")
        access = auth.qobuz_access(user)
        st["phase"] = "Lecture de la playlist"
        data = preloaded or await sources.fetch(sync["provider"], sync["source_id"], access)
        tracks = data["tracks"]
        report.update(total=len(tracks), truncated=bool(data.get("truncated")))
        if data["title"] and data["title"] != sync["title"]:
            db.sync_update(sync_id, title=data["title"])
        if data.get("truncated"):
            report["warnings"].append("Playlist tronquée : seuls les premiers titres ont pu être lus"
                                      + (", aucun titre retiré" if sync["mirror"] else ""))

        wanted = json.loads(sync["targets"] or "[]")
        allowed = {p["id"] for p in await asyncio.to_thread(playlists.list_for, user)}
        targets = [t for t in wanted if t in allowed]
        for t in wanted:
            if t not in allowed:
                report["warnings"].append(f"Playlist cible introuvable ou non autorisée : {t}")
        if not targets:
            raise RuntimeError("Aucune playlist cible disponible (supprimée ou non autorisée)")

        st.update(phase="Indexation de la bibliothèque", total=len(tracks))
        await asyncio.to_thread(libindex.scan)

        rows = db.tracks_get(sync_id)
        entries = []  # (chemin absolu, tags, ref) dans l'ordre de la source
        for i, tr in enumerate(tracks):
            if st["cancel"]:
                return
            st.update(phase="Téléchargement", done=i, current=f"{tr['artist']} — {tr['title']}")
            row = rows.get(tr["ref"])
            path = tags = None
            if row and row["state"] == "ok" and row["path"] and os.path.exists(os.path.join(config.MUSIC_DIR, row["path"])):
                path = os.path.join(config.MUSIC_DIR, row["path"])
                tags = {"title": tr["title"], "artist": tr["artist"], "duration": tr.get("duration")}
                report["present"] += 1
            else:
                hit = await asyncio.to_thread(libindex.find, tr["title"], tr["artist"], tr.get("duration"))
                if hit:
                    path, tags = hit
                    report["present"] += 1
                else:
                    try:
                        path, tags, how = await _acquire(tr, access)
                        await asyncio.to_thread(libindex.add, path, tags)
                        report["downloaded"] += 1
                        db.sync_history_add({**sync, "title": data["title"] or sync["title"]}, tr["title"], tr["artist"],
                                            tags.get("album"), "ytmusic" if how == "yubal" else "qobuz", time.time())
                        downloaded_any = True
                    except Missing:
                        report["missing"].append({"title": tr["title"], "artist": tr["artist"]})
                        db.track_save(sync_id, tr["ref"], tr["title"], tr["artist"], None, "missing",
                                      (row or {}).get("added_to") or "[]")
                        continue
                    except Exception as e:
                        report["failed"].append({"title": tr["title"], "artist": tr["artist"], "error": str(e)[:120]})
                        db.track_save(sync_id, tr["ref"], tr["title"], tr["artist"], None, "failed",
                                      (row or {}).get("added_to") or "[]")
                        continue
            rel = os.path.relpath(path, config.MUSIC_DIR).replace(os.sep, "/")
            db.track_save(sync_id, tr["ref"], tr["title"], tr["artist"], rel, "ok", (row or {}).get("added_to") or "[]")
            entries.append((path, tags, tr["ref"]))

        st.update(phase="Mise à jour des playlists", done=len(tracks))
        rows = db.tracks_get(sync_id)
        by_rel = {playlists.rel_path(p): ref for p, _t, ref in entries}
        for target in targets:
            added = await asyncio.to_thread(playlists.append_entries, target, [(p, t) for p, t, _r in entries])
            report["added"] += len(added)
            for rel in added:  # on retient ce que LA synchro a ajouté (le miroir ne retire que cela)
                ref = by_rel.get(rel)
                if ref and ref in rows:
                    lst = json.loads(rows[ref]["added_to"] or "[]")
                    if target not in lst:
                        lst.append(target)
                        db.track_save(sync_id, ref, rows[ref]["title"], rows[ref]["artist"], rows[ref]["path"], "ok",
                                      json.dumps(lst))
                        rows[ref]["added_to"] = json.dumps(lst)
        sync = db.sync_get(sync_id) or sync
        if sync["mirror"] and not data.get("truncated"):  # lecture partielle : un titre absent est peut-être au-delà de la limite
            current = {tr["ref"] for tr in tracks}
            for ref, row in rows.items():
                if ref in current:
                    continue
                for target in json.loads(row["added_to"] or "[]"):
                    if target in targets and row["path"]:
                        rel = playlists.rel_path(os.path.join(config.MUSIC_DIR, row["path"]))
                        report["removed"] += await asyncio.to_thread(playlists.remove_entries, target, [rel])
                db.track_delete(sync_id, ref)
        if downloaded_any:
            jellyfin.schedule_refresh()
    except Exception as e:
        report["error"] = str(e)[:300]
    finally:
        report["missing"], report["failed"] = report["missing"][:MAX_LISTED], report["failed"][:MAX_LISTED]
        report["finished"] = time.time()
        cur = db.sync_get(sync_id)
        if cur and not st["cancel"]:
            now = time.time()
            nxt = now + cur["frequency_hours"] * 3600 if cur["active"] else None
            db.sync_update(sync_id, status="idle", last_run=now, next_run=nxt, report=json.dumps(report))


async def loop() -> None:
    """Relance les synchros actives arrivées à échéance."""
    while True:
        await asyncio.sleep(CHECK_EVERY)
        try:
            for s in db.sync_due(time.time()):
                if s["id"] not in RUNNING:
                    asyncio.get_running_loop().create_task(run(s["id"]))
        except Exception:
            pass
