"""Comptes : connexion avec les identifiants Jellyfin (ou locaux, voir accounts.py), sessions, chiffrement des tokens Qobuz.

Le mot de passe Jellyfin n'est jamais stocké : il sert uniquement à interroger Jellyfin, puis on garde une session
(cookie aléatoire, seule son empreinte SHA-256 est en base).
"""
import asyncio
import base64
import hashlib
import logging
import os
import secrets
import time

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, Response

from . import config, db

log = logging.getLogger("auth")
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
_WINDOW = 900  # secondes


def client_ip(request: Request) -> str:
    """Le proxy AJOUTE l'adresse réelle à la fin de X-Forwarded-For ; le début est écrit par le client, donc falsifiable."""
    last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return last or (request.client.host if request.client else "?")


def begin_attempt(username: str, ip: str):
    """Compte l'essai AVANT d'interroger Jellyfin (sinon des essais simultanés passeraient sous la limite).
    Retourne la fonction qui l'annule, à appeler s'il n'a pas échoué à cause du mot de passe."""
    now, user = time.time(), username.lower()
    for k in list(_fails):
        _fails[k] = [t for t in _fails[k] if now - t < _WINDOW]
        if not _fails[k]:
            del _fails[k]
    # (clé, essais, fenêtre) : même adresse + compte ; une adresse sur plusieurs comptes ; un compte depuis plusieurs adresses
    limits = ((f"{ip}|{user}", 5, 300), (f"ip:{ip}", 20, _WINDOW), (f"user:{user}", 30, _WINDOW))
    if any(sum(now - t < window for t in _fails.get(k, [])) >= n for k, n, window in limits):
        raise HTTPException(429, "Trop d'essais, réessaie dans quelques minutes")
    for k, _n, _w in limits:
        _fails.setdefault(k, []).append(now)

    def undo():
        for k, _n, _w in limits:
            if now in _fails.get(k, []):
                _fails[k].remove(now)
    return undo


async def jellyfin_login(username: str, password: str, ip: str) -> dict:
    undo = begin_attempt(username, ip)
    try:
        async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=15) as c:
            r = await c.post("/Users/AuthenticateByName", json={"Username": username, "Pw": password},
                             headers={"Authorization": _CLIENT_HDR})
            if r.status_code in (400, 401, 403):
                log.warning("Échec de connexion : compte=%r adresse=%r", username, ip)
                raise HTTPException(401, "Identifiants Jellyfin incorrects")
            r.raise_for_status()
            data = r.json()
            # On n'a plus besoin du jeton Jellyfin de l'utilisateur : on le révoque pour ne pas encombrer ses appareils.
            try:
                await c.post("/Sessions/Logout", headers={"Authorization": f'MediaBrowser Token="{data["AccessToken"]}"'})
            except httpx.HTTPError:
                pass
    except httpx.HTTPError as e:
        undo()
        raise HTTPException(502, f"Jellyfin injoignable : {str(e)[:120]}")
    undo()
    user = data["User"]
    return {"id": user["Id"], "name": user["Name"],
            "is_admin": bool((user.get("Policy") or {}).get("IsAdministrator"))}


async def jellyfin_users() -> list[dict]:
    """Tous les comptes Jellyfin (demande JELLYFIN_API_KEY)."""
    async with httpx.AsyncClient(base_url=config.JELLYFIN_URL, timeout=15, headers=config.jellyfin_headers()) as c:
        r = await c.get("/Users")
        r.raise_for_status()
        return r.json()


def is_current_kind(uid: str) -> bool:
    """Le compte correspond-il au mode actif ? Un compte local ne sert plus si Jellyfin est configuré, et inversement."""
    return uid.startswith(db.LOCAL_PREFIX) == config.local_accounts()


def known_users() -> list[dict]:
    return [u for u in db.list_users() if is_current_kind(u["id"])]


def apply_accounts(users: list[dict]) -> None:
    """Aligne les comptes connus ici sur Jellyfin : droits admin à jour, sessions fermées si supprimé ou désactivé."""
    if not users:
        return  # réponse anormale (il reste toujours au moins un admin) : on ne déconnecte personne
    current = {u["Id"]: u for u in users}
    for known in known_users():
        u = current.get(known["id"])
        policy = (u or {}).get("Policy") or {}
        if u is None or policy.get("IsDisabled"):
            db.delete_user_sessions(known["id"])
            if known["is_admin"]:
                db.upsert_user(known["id"], known["name"], False)
        else:
            db.upsert_user(u["Id"], u["Name"], bool(policy.get("IsAdministrator")))


async def loop() -> None:
    """Revérifie les comptes régulièrement. Jellyfin injoignable : rien ne change, on réessaie au tour suivant."""
    while True:
        await asyncio.sleep(config.ACCOUNT_CHECK_MINUTES * 60)
        if not config.AUTH_ENABLED or config.local_accounts():
            continue
        try:
            apply_accounts(await jellyfin_users())
        except Exception as e:
            log.warning("Vérification des comptes Jellyfin impossible : %s", e)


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
    user = db.get_session(hashlib.sha256(token.encode()).hexdigest())
    return user if user and is_current_kind(user["id"]) else None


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
