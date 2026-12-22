"""Comptes : connexion avec les identifiants Jellyfin, sessions, chiffrement des tokens Qobuz.

Le mot de passe Jellyfin n'est jamais stocké : il sert uniquement à interroger Jellyfin, puis on garde une session
(cookie aléatoire, seule son empreinte SHA-256 est en base).
"""
import base64
import hashlib
import os
import secrets
import time

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, Response

from . import config, db

COOKIE = "orch_session"
ANON = {"id": "local", "name": "local", "is_admin": 1, "use_shared": 1, "qobuz_email": None, "qobuz_token": None}

_CLIENT_HDR = ('MediaBrowser Client="Music orchestrator", Device="orchestrator", '
               'DeviceId="music-orchestrator", Version="1.0"')


# ------------------------------------------------------------------ chiffrement
def _secret() -> bytes:
    if config.SECRET_KEY:
        return config.SECRET_KEY.encode()
    path = os.path.join(config.DATA_DIR, "secret.key")
    if os.path.exists(path):
        return open(path, "rb").read().strip()
    os.makedirs(config.DATA_DIR, exist_ok=True)
    key = secrets.token_urlsafe(48).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(_secret()).digest()))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(blob: str) -> str | None:
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError):
        return None  # clé SECRET_KEY changée : l'utilisateur devra ressaisir son token


# ------------------------------------------------------------------ connexion Jellyfin
_fails: dict[str, list[float]] = {}


def _check_rate(key: str) -> None:
    now = time.time()
    recent = [t for t in _fails.get(key, []) if now - t < 300]
    _fails[key] = recent
    if len(recent) >= 5:
        raise HTTPException(429, "Trop d'essais, réessaie dans quelques minutes")


async def jellyfin_login(username: str, password: str, ip: str) -> dict:
    key = f"{ip}|{username.lower()}"
    _check_rate(key)
    try:
        async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=15) as c:
            r = await c.post("/Users/AuthenticateByName", json={"Username": username, "Pw": password},
                             headers={"Authorization": _CLIENT_HDR})
            if r.status_code in (400, 401, 403):
                _fails.setdefault(key, []).append(time.time())
                raise HTTPException(401, "Identifiants Jellyfin incorrects")
            r.raise_for_status()
            data = r.json()
            # On n'a plus besoin du jeton Jellyfin de l'utilisateur : on le révoque pour ne pas encombrer ses appareils.
            try:
                await c.post("/Sessions/Logout", headers={"Authorization": f'MediaBrowser Token="{data["AccessToken"]}"'})
            except httpx.HTTPError:
                pass
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Jellyfin injoignable : {str(e)[:120]}")
    _fails.pop(key, None)
    user = data["User"]
    return {"id": user["Id"], "name": user["Name"],
            "is_admin": bool((user.get("Policy") or {}).get("IsAdministrator"))}


def open_session(response: Response, request: Request, user: dict) -> None:
    db.upsert_user(user["id"], user["name"], user["is_admin"], login=True)
    token = secrets.token_urlsafe(32)
    expires = time.time() + config.SESSION_DAYS * 86400
    db.create_session(hashlib.sha256(token.encode()).hexdigest(), user["id"], expires)
    db.purge_sessions()
    secure = (config.COOKIE_SECURE == "true" or config.COOKIE_SAMESITE == "none"
              or (config.COOKIE_SECURE == "auto" and request.headers.get("x-forwarded-proto", request.url.scheme) == "https"))
    response.set_cookie(COOKIE, token, max_age=config.SESSION_DAYS * 86400, httponly=True,
                        secure=secure, samesite=config.COOKIE_SAMESITE)


def close_session(request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        db.delete_session(hashlib.sha256(token.encode()).hexdigest())
    response.delete_cookie(COOKIE)


# ------------------------------------------------------------------ dépendances FastAPI
def optional_user(request: Request) -> dict | None:
    if not config.AUTH_ENABLED:
        return dict(ANON)
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return db.get_session(hashlib.sha256(token.encode()).hexdigest())


def current_user(request: Request) -> dict:
    user = optional_user(request)
    if not user:
        raise HTTPException(401, "Connexion requise")
    return user


def admin_user(request: Request) -> dict:
    user = current_user(request)
    if not user["is_admin"]:
        raise HTTPException(403, "Réservé aux administrateurs")
    return user


# ------------------------------------------------------------------ accès Qobuz d'un utilisateur
def qobuz_access(user: dict) -> dict | None:
    """Quel compte Qobuz utiliser pour cet utilisateur ?
    - clé perso d'abord ({'key': id, 'email', 'token'}), sinon clé commune si autorisée ({'key': 'shared'}), sinon None."""
    if user.get("qobuz_token"):
        token = decrypt(user["qobuz_token"])
        if token:
            return {"key": f"user:{user['id']}", "email": user.get("qobuz_email") or "", "token": token}
    if user.get("is_admin") or user.get("use_shared"):
        return {"key": "shared", "email": None, "token": None}
    return None
