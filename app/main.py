import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import os

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import accounts, auth, config, db, deezer, jobs, library, matching, playlists, qobuz, security, sources, syncer, theme, ytm


@asynccontextmanager
async def lifespan(_app):
    db.init()
    accounts.announce_setup()
    task = asyncio.create_task(library.loop())  # index de la bibliothèque Jellyfin, rafraîchi périodiquement
    disk_task = asyncio.create_task(library.disk_loop())  # fichiers du dossier musique
    sync_task = asyncio.create_task(syncer.loop())  # synchros de playlists arrivées à échéance
    auth_task = asyncio.create_task(auth.loop())  # comptes Jellyfin supprimés, désactivés ou plus admin
    yield
    auth_task.cancel()
    task.cancel()
    disk_task.cancel()
    sync_task.cancel()


# Pas de documentation d'API publique : elle décrirait toutes les routes à un visiteur non connecté.
app = FastAPI(title="Music orchestrator", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.middleware("http")(security.middleware)
STATIC = Path(__file__).parent / "static"


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/theme")
async def get_theme(_user: dict = Depends(auth.current_user)):
    return {"css": await theme.css()}


# ---------------------------------------------------------------- comptes
class LoginReq(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1000)


def _accounts_mode() -> str:
    return "local" if config.local_accounts() else "jellyfin"


def _me(user: dict) -> dict:
    access = auth.qobuz_access(user)
    return {
        "authenticated": True,
        "auth_enabled": config.AUTH_ENABLED,
        "accounts": _accounts_mode(),
        "id": user["id"],
        "name": user["name"],
        "is_admin": bool(user["is_admin"]),
        "playlists": playlists.enabled(),
        "qobuz": {
            "mode": None if access is None else ("own" if access["key"] != "shared" else "shared"),
            "own_email": user.get("qobuz_email") if user.get("qobuz_token") else None,
            "shared_allowed": bool(user["is_admin"] or user["use_shared"]),
        },
    }


@app.get("/api/me")
async def me(request: Request):
    user = auth.optional_user(request)
    if not user:
        return {"authenticated": False, "auth_enabled": True, "accounts": _accounts_mode(),
                "setup": accounts.needs_setup()}
    return _me(user)


@app.post("/api/login")
async def login(req: LoginReq, request: Request, response: Response):
    if not config.AUTH_ENABLED:
        raise HTTPException(404, "Connexion désactivée")
    ip = auth.client_ip(request)
    if config.local_accounts():
        user = await accounts.login(req.username, req.password, ip)
    else:
        user = await auth.jellyfin_login(req.username.strip(), req.password, ip)
    auth.open_session(response, request, user)
    return _me({**db.get_user(user["id"])})


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    auth.close_session(request, response)
    return {"ok": True}


def _need_local() -> None:
    if not config.local_accounts():
        raise HTTPException(400, "Les comptes se gèrent dans Jellyfin")


class SetupReq(LoginReq):
    code: str = Field(max_length=100)


@app.post("/api/setup", status_code=201)
async def setup(req: SetupReq, request: Request, response: Response):
    """Premier compte administrateur, protégé par le code écrit dans les journaux du conteneur."""
    _need_local()
    user = await accounts.setup(req.code, req.username, req.password, auth.client_ip(request))
    auth.open_session(response, request, user)
    return _me(db.get_user(user["id"]))


class PasswordReq(BaseModel):
    current: str = Field(max_length=1000)
    new: str = Field(max_length=1000)


@app.put("/api/account/password")
async def change_password(req: PasswordReq, request: Request, response: Response,
                          user: dict = Depends(auth.current_user)):
    _need_local()
    await accounts.change_password(user, req.current, req.new, auth.client_ip(request))
    auth.open_session(response, request, user)  # les autres appareils sont déconnectés, pas celui-ci
    return {"ok": True}


class QobuzKeyReq(BaseModel):
    email: str = ""
    token: str


@app.put("/api/account/qobuz")
async def set_qobuz_key(req: QobuzKeyReq, user: dict = Depends(auth.current_user)):
    if not config.AUTH_ENABLED:
        raise HTTPException(400, "Disponible uniquement avec les comptes activés")
    token = req.token.strip().strip("\"'")
    email = req.email.strip()
    if len(token) < 20:
        raise HTTPException(400, "Ce token semble trop court")
    try:
        await qobuz.validate(email, token)
    except Exception as e:
        raise HTTPException(400, "Qobuz a refusé cette clé (token invalide ou expiré ?) : " + str(e)[-160:])
    db.set_qobuz(user["id"], email, auth.encrypt(token))
    return _me(db.get_user(user["id"]))


@app.delete("/api/account/qobuz")
async def delete_qobuz_key(user: dict = Depends(auth.current_user)):
    if config.AUTH_ENABLED:
        db.set_qobuz(user["id"], None, None)
        user = db.get_user(user["id"])
    return _me(user)


class UserPatch(BaseModel):
    use_shared: bool | None = None
    is_admin: bool | None = None  # comptes locaux seulement


class NewUserReq(BaseModel):
    name: str = Field(max_length=200)
    is_admin: bool = False


@app.get("/api/admin/users")
async def admin_users(_admin: dict = Depends(auth.admin_user)):
    if not config.local_accounts():
        try:  # tous les comptes Jellyfin, même ceux qui ne se sont jamais connectés ici
            users = await auth.jellyfin_users()
            for u in users:
                db.upsert_user(u["Id"], u["Name"], bool((u.get("Policy") or {}).get("IsAdministrator")))
            auth.apply_accounts(users)
        except Exception:
            pass
    return [{"id": u["id"], "name": u["name"], "is_admin": bool(u["is_admin"]), "use_shared": bool(u["use_shared"]),
             "has_own_key": bool(u["qobuz_token"]), "last_login": u["last_login"]} for u in auth.known_users()]


@app.put("/api/admin/users/{uid}")
async def admin_set_user(uid: str, req: UserPatch, _admin: dict = Depends(auth.admin_user)):
    _known(uid)
    if req.is_admin is not None:
        _need_local()
        accounts.set_admin(uid, req.is_admin)
    if req.use_shared is not None:
        db.set_shared(uid, req.use_shared)
    return {"ok": True}


def _known(uid: str) -> None:
    if not auth.is_current_kind(uid) or not db.get_user(uid):
        raise HTTPException(404, "Utilisateur inconnu")


@app.post("/api/admin/users", status_code=201)
async def admin_add_user(req: NewUserReq, _admin: dict = Depends(auth.admin_user)):
    _need_local()
    user, password = await accounts.create(req.name, req.is_admin)
    return {"id": user["id"], "name": user["name"], "password": password}  # montré une seule fois


@app.post("/api/admin/users/{uid}/password")
async def admin_reset_password(uid: str, admin: dict = Depends(auth.admin_user)):
    _need_local()
    _known(uid)
    if uid == admin["id"]:
        raise HTTPException(409, "Change ton propre mot de passe depuis le menu du compte")
    return {"name": db.get_user(uid)["name"], "password": await accounts.reset_password(uid)}


@app.delete("/api/admin/users/{uid}")
async def admin_delete_user(uid: str, admin: dict = Depends(auth.admin_user)):
    _need_local()
    _known(uid)
    accounts.delete(uid, admin)
    return {"ok": True}


# ---------------------------------------------------------------- synchronisation de playlists
class SyncReq(BaseModel):
    url: str
    mode: Literal["once", "sync"] = "sync"
    playlists: list[str] = []          # .m3u existants ; vide = nouveau .m3u au nom de la playlist source
    new_playlist_name: str | None = None
    shared: bool = False               # nouveau .m3u partagé ?
    mirror: bool = False
    frequency_hours: int = 24


class SyncPatch(BaseModel):
    active: bool | None = None
    mirror: bool | None = None
    frequency_hours: int | None = None


def _clamp_freq(h: int) -> int:
    return min(max(int(h), 1), 24 * 30)


def _sync_view(row: dict, user: dict) -> dict:
    report = json.loads(row["report"]) if row["report"] else None
    run = syncer.RUNNING.get(row["id"])
    return {
        "id": row["id"], "title": row["title"], "provider": row["provider"], "provider_name": sources.PROVIDERS.get(row["provider"]),
        "url": row["source_url"], "owner": row["owner_name"], "mine": row["owner_id"] == user["id"],
        "targets": [os.path.splitext(t)[0] for t in json.loads(row["targets"] or "[]")],
        "mirror": bool(row["mirror"]), "active": bool(row["active"]), "frequency_hours": row["frequency_hours"],
        "last_run": row["last_run"], "next_run": row["next_run"] if row["active"] else None,
        "running": run is not None,
        "progress": {k: run[k] for k in ("phase", "done", "total", "current")} if run else None,
        "report": report,
    }


def _own_sync(sid: str, user: dict) -> dict:
    row = db.sync_get(sid)
    if not row or not (user["is_admin"] or row["owner_id"] == user["id"]):
        raise HTTPException(404, "Synchronisation introuvable")
    return row


@app.get("/api/syncs")
async def list_syncs(user: dict = Depends(auth.current_user)):
    rows = db.sync_list(None if user["is_admin"] else user["id"])
    return [_sync_view(r, user) for r in rows]


@app.get("/api/syncs/history")
async def sync_history(sync_id: str | None = None, limit: int = 100, user: dict = Depends(auth.current_user)):
    """Titres téléchargés par les synchros (séparés de l'historique des téléchargements manuels)."""
    return db.sync_history(None if user["is_admin"] else user["id"], sync_id, min(max(limit, 1), 2000))


@app.post("/api/syncs", status_code=201)
async def create_sync(req: SyncReq, user: dict = Depends(auth.current_user)):
    if not playlists.enabled():
        raise HTTPException(400, "Playlists désactivées (MUSIC_DIR non défini)")
    url = await sources.resolve_short(req.url)
    parsed = sources.parse_url(url)
    if not parsed:
        raise HTTPException(400, "Lien non reconnu : colle un lien de playlist Qobuz, YouTube Music, Deezer ou Spotify")
    provider, pid = parsed
    if db.sync_find(user["id"], provider, pid):
        raise HTTPException(409, "Cette playlist est déjà importée (voir la liste des synchronisations)")
    access = auth.qobuz_access(user)
    if provider == "qobuz" and access is None:
        raise HTTPException(403, "Pas de clé Qobuz : ajoute la tienne dans « Mon compte » pour lire une playlist Qobuz")
    try:
        data = await sources.fetch(provider, pid, access)
    except Exception as e:
        raise HTTPException(400, str(e)[:300])
    allowed = {p["id"] for p in await asyncio.to_thread(playlists.list_for, user)}
    if req.playlists:
        ids = list(dict.fromkeys(req.playlists))[:10]
        if any(i not in allowed for i in ids):
            raise HTTPException(404, "Playlist introuvable ou non autorisée")
    else:
        pl = await asyncio.to_thread(playlists.create_unique, req.new_playlist_name or data["title"], req.shared, user)
        ids = [pl["id"]]
    once = req.mode == "once"
    freq = _clamp_freq(req.frequency_hours)
    sid = syncer.new_id()
    db.sync_add({"id": sid, "owner_id": user["id"], "owner_name": user["name"], "provider": provider, "source_id": pid,
                 "source_url": req.url.strip()[:300], "title": data["title"], "targets": json.dumps(ids),
                 "mirror": int(req.mirror), "active": 0 if once else 1, "frequency_hours": freq,
                 "created": time.time(), "last_run": None, "next_run": None, "status": "idle", "report": None})
    asyncio.get_running_loop().create_task(syncer.run(sid, data))
    return _sync_view(db.sync_get(sid), user)


@app.post("/api/syncs/{sid}/run", status_code=202)
async def run_sync(sid: str, user: dict = Depends(auth.current_user)):
    _own_sync(sid, user)
    if sid not in syncer.RUNNING:
        asyncio.get_running_loop().create_task(syncer.run(sid))
    return {"started": True}


@app.patch("/api/syncs/{sid}")
async def patch_sync(sid: str, req: SyncPatch, user: dict = Depends(auth.current_user)):
    row = _own_sync(sid, user)
    fields = {}
    if req.mirror is not None:
        fields["mirror"] = int(req.mirror)
    if req.frequency_hours is not None:
        fields["frequency_hours"] = _clamp_freq(req.frequency_hours)
        if row["active"] and row["last_run"]:
            fields["next_run"] = row["last_run"] + fields["frequency_hours"] * 3600
    if req.active is not None:
        fields["active"] = int(req.active)
        fields["next_run"] = time.time() if req.active else None  # reprise : vérification immédiate
    db.sync_update(sid, **fields)
    return _sync_view(db.sync_get(sid), user)


@app.delete("/api/syncs/{sid}")
async def delete_sync(sid: str, user: dict = Depends(auth.current_user)):
    """Arrête et oublie la synchro. Les fichiers audio et les .m3u restent tels quels."""
    _own_sync(sid, user)
    if sid in syncer.RUNNING:
        syncer.RUNNING[sid]["cancel"] = True
    db.sync_delete(sid)
    return {"ok": True}


@app.get("/api/search")
async def search(q: str, type: Literal["track", "album"] = "track", user: dict = Depends(auth.current_user)):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(400, "requête trop courte")
    if len(q) > 300:
        raise HTTPException(400, "requête trop longue")
    lim = config.SEARCH_LIMIT
    access = auth.qobuz_access(user)

    async def no_qobuz():
        raise RuntimeError("pas de clé Qobuz : ajoute la tienne dans « Mon compte », ou demande l'accès à la clé commune")

    q_res, y_res = await asyncio.gather(
        qobuz.search(q, type, lim, access) if access else no_qobuz(), ytm.search(q, type, lim),
        return_exceptions=True,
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
async def library_status(_user: dict = Depends(auth.current_user)):
    return library.status()


@app.post("/api/library/refresh", status_code=202)
async def library_refresh(_admin: dict = Depends(auth.admin_user)):
    asyncio.get_running_loop().create_task(library.refresh())
    return {"started": True}


class DownloadReq(BaseModel):
    source: Literal["qobuz", "ytmusic"]
    type: Literal["track", "album"]
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")   # finit dans une URL passée à qobuz-dl / yubal
    title: str = Field("", max_length=500)
    artist: str = Field("", max_length=500)
    duration: int | None = None
    playlists: list[str] = []   # ids (noms de fichiers .m3u) de playlists de GET /api/playlists (10 max)


@app.post("/api/download", status_code=202)
async def download(req: DownloadReq, user: dict = Depends(auth.current_user)):
    access = auth.qobuz_access(user)
    if req.source == "qobuz" and access is None:
        raise HTTPException(403, "Pas de clé Qobuz : ajoute la tienne dans « Mon compte »")
    data = req.model_dump()
    data["playlists"] = []
    if req.playlists:
        if not playlists.enabled():
            raise HTTPException(400, "Playlists désactivées (MUSIC_DIR non défini)")
        allowed = {p["id"]: p for p in await asyncio.to_thread(playlists.list_for, user)}
        ids = list(dict.fromkeys(req.playlists))[:10]
        if any(i not in allowed for i in ids):
            raise HTTPException(404, "Playlist introuvable ou non autorisée")
        data["playlists"] = [allowed[i] for i in ids]
    return jobs.submit(data, user, access)


class PlaylistReq(BaseModel):
    name: str
    shared: bool = False


@app.get("/api/playlists")
async def list_playlists(user: dict = Depends(auth.current_user)):
    if not playlists.enabled():
        return []
    return await asyncio.to_thread(playlists.list_for, user)


@app.post("/api/playlists", status_code=201)
async def create_playlist(req: PlaylistReq, user: dict = Depends(auth.current_user)):
    if not playlists.enabled():
        raise HTTPException(400, "Playlists désactivées (MUSIC_DIR non défini)")
    try:
        return await asyncio.to_thread(playlists.create, req.name, req.shared, user)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileExistsError as e:
        raise HTTPException(409, str(e))


@app.get("/api/jobs")
async def list_jobs(user: dict = Depends(auth.current_user)):
    mine = [j for j in jobs.JOBS.values() if user["is_admin"] or j.get("user_id") == user["id"]]
    return sorted(mine, key=lambda j: j["created"], reverse=True)[:50]


_ID = re.compile(r"[A-Za-z0-9_-]{5,64}")


@app.get("/api/preview/deezer")
async def preview_deezer(type: Literal["track", "album"], title: str, artist: str = "", duration: int | None = None,
                         _user: dict = Depends(auth.current_user)):
    try:
        res = await deezer.find_preview(type, title, artist, duration)
    except Exception as e:
        raise HTTPException(502, str(e)[:200])
    if not res:
        raise HTTPException(404, "Aucun extrait correspondant sur Deezer")
    return res


@app.get("/api/preview/youtube")
async def preview_youtube(source: Literal["qobuz", "ytmusic"], type: Literal["track", "album"], id: str,
                          title: str = "", artist: str = "", duration: int | None = None,
                          _user: dict = Depends(auth.current_user)):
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
async def history(limit: int = 200, user: dict = Depends(auth.current_user)):
    # Chacun voit son historique ; un admin voit celui de tout le monde.
    return db.recent(min(max(limit, 1), 1000), None if user["is_admin"] else user["id"])


# Le navigateur revérifie la page, le CSS et le JS à chaque chargement (304 si inchangés) : après une mise à jour,
# il ne peut pas mélanger un ancien app.js avec une nouvelle page.
NO_CACHE = {"Cache-Control": "no-cache"}


class FreshStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        r = super().file_response(*args, **kwargs)
        r.headers.update(NO_CACHE)
        return r


app.mount("/static", FreshStatic(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)
