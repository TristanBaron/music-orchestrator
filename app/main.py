import asyncio
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth, config, db, deezer, jobs, library, matching, playlists, qobuz, ytm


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


# ---------------------------------------------------------------- comptes
class LoginReq(BaseModel):
    username: str
    password: str


def _me(user: dict) -> dict:
    access = auth.qobuz_access(user)
    return {
        "authenticated": True,
        "auth_enabled": config.AUTH_ENABLED,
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
        return {"authenticated": False, "auth_enabled": True}
    return _me(user)


@app.post("/api/login")
async def login(req: LoginReq, request: Request, response: Response):
    if not config.AUTH_ENABLED:
        raise HTTPException(404, "Connexion désactivée")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
    user = await auth.jellyfin_login(req.username.strip(), req.password, ip)
    auth.open_session(response, request, user)
    return _me({**db.get_user(user["id"])})


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    auth.close_session(request, response)
    return {"ok": True}


class QobuzKeyReq(BaseModel):
    email: str = ""
    token: str


@app.put("/api/account/qobuz")
async def set_qobuz_key(req: QobuzKeyReq, user: dict = Depends(auth.current_user)):
    if not config.AUTH_ENABLED:
        raise HTTPException(400, "Disponible uniquement avec la connexion Jellyfin")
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


class SharedReq(BaseModel):
    use_shared: bool


async def _jellyfin_users() -> list[dict]:
    async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=15, headers=config.jellyfin_headers()) as c:
        r = await c.get("/Users")
        r.raise_for_status()
        return r.json()


@app.get("/api/admin/users")
async def admin_users(_admin: dict = Depends(auth.admin_user)):
    try:  # tous les comptes Jellyfin, même ceux qui ne se sont jamais connectés ici
        for u in await _jellyfin_users():
            db.upsert_user(u["Id"], u["Name"], bool((u.get("Policy") or {}).get("IsAdministrator")))
    except Exception:
        pass
    return [{"id": u["id"], "name": u["name"], "is_admin": bool(u["is_admin"]), "use_shared": bool(u["use_shared"]),
             "has_own_key": bool(u["qobuz_token"]), "last_login": u["last_login"]} for u in db.list_users()]


@app.put("/api/admin/users/{uid}")
async def admin_set_user(uid: str, req: SharedReq, _admin: dict = Depends(auth.admin_user)):
    if not db.get_user(uid):
        raise HTTPException(404, "Utilisateur inconnu")
    db.set_shared(uid, req.use_shared)
    return {"ok": True}


@app.get("/api/search")
async def search(q: str, type: Literal["track", "album"] = "track", user: dict = Depends(auth.current_user)):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(400, "requête trop courte")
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
    id: str
    title: str = ""
    artist: str = ""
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


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")
