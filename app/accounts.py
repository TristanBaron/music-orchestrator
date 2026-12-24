"""Comptes propres à l'orchestrateur, utilisés quand aucun Jellyfin n'est configuré (config.local_accounts()).

- Seule une empreinte scrypt du mot de passe est en base, jamais le mot de passe.
- Le premier compte (administrateur) se crée depuis la page avec un code écrit dans les journaux du conteneur : sur une
  installation déjà publique, un inconnu ne peut donc pas s'attribuer le compte administrateur.
- Mot de passe administrateur perdu : `python -m app.accounts NOM` dans le conteneur.
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from . import auth, config, db, syncer

log = logging.getLogger("accounts")
MIN_PASSWORD = 10
_N, _R, _P = 2 ** 14, 8, 5  # scrypt : 16 Mo et une fraction de seconde par essai
# Fil d'exécution à part : une rafale d'essais ne doit bloquer ni la page ni les téléchargements.
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scrypt")
# Le nom finit dans le nom des fichiers .m3u : lettres, chiffres, espace . _ @ - seulement
_NAME = re.compile(r"\w(?:[\w .@-]{0,38}\w)?")
_setup_code: str | None = None


# ------------------------------------------------------------------ mots de passe
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=_N, r=_R, p=_P)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    got = hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p))
    return hmac.compare_digest(got, base64.b64decode(digest))


_DUMMY = hash_password(secrets.token_hex(8))  # compte inconnu : même temps de réponse qu'un mot de passe faux


async def _in_pool(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_pool, fn, *args)


def new_password() -> str:
    return secrets.token_urlsafe(12)


def _check_new_password(password: str, name: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"Mot de passe trop court : {MIN_PASSWORD} caractères au minimum")
    if password.casefold() == name.casefold():
        raise HTTPException(400, "Le mot de passe doit être différent du nom d'utilisateur")


# ------------------------------------------------------------------ création
def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name or "")).strip()
    if not _NAME.fullmatch(name):
        raise HTTPException(400, "Nom invalide : 40 caractères au plus, lettres, chiffres, espaces et . _ @ - "
                                 "(commence et finit par une lettre ou un chiffre)")
    return name


def _add(name: str, password_hash: str, is_admin: bool) -> dict:
    uid = db.LOCAL_PREFIX + secrets.token_hex(12)
    if not db.local_add(uid, name, name.casefold(), password_hash, is_admin):
        raise HTTPException(409, "Ce nom est déjà utilisé")
    return db.get_user(uid)


async def create(name: str, is_admin: bool) -> tuple[dict, str]:
    """Compte créé par un admin, avec un mot de passe généré, montré une seule fois."""
    name, password = clean_name(name), new_password()
    return _add(name, await _in_pool(hash_password, password), is_admin), password


# ------------------------------------------------------------------ premier compte
def needs_setup() -> bool:
    return config.local_accounts() and db.local_admins() == 0


def announce_setup() -> None:
    """Au démarrage : écrit le code de création du premier compte dans les journaux, tant qu'il n'y a pas d'admin."""
    global _setup_code
    _setup_code = None
    if needs_setup():
        _setup_code = secrets.token_hex(6)
        log.warning("Aucun compte administrateur. Ouvre la page et crée-le avec ce code : %s", _setup_code)


async def setup(code: str, name: str, password: str, ip: str) -> dict:
    global _setup_code
    if not needs_setup() or not _setup_code:
        raise HTTPException(409, "Le compte administrateur existe déjà")
    undo = auth.begin_attempt("\0setup", ip)  # nom impossible pour un vrai compte
    if not hmac.compare_digest(code.strip().lower().encode("utf-8", "surrogatepass"), _setup_code.encode()):
        log.warning("Code de création refusé : adresse=%r", ip)
        raise HTTPException(403, "Code incorrect : il est écrit dans les journaux du conteneur")
    undo()
    name = clean_name(name)
    _check_new_password(password, name)
    hashed = await _in_pool(hash_password, password)
    if not needs_setup():  # un autre a fini pendant le calcul
        raise HTTPException(409, "Le compte administrateur existe déjà")
    user = _add(name, hashed, True)
    _setup_code = None
    db.adopt(auth.ANON["id"], user["id"], user["name"])  # historique et synchros créés avant l'activation des comptes
    return user


# ------------------------------------------------------------------ connexion et gestion
async def login(username: str, password: str, ip: str) -> dict:
    username = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", username)).strip()
    undo = auth.begin_attempt(username, ip)
    account = db.local_get(name_key=username.casefold())
    ok = await _in_pool(verify_password, password, account["password"] if account else _DUMMY)
    if not account or not ok:
        log.warning("Échec de connexion : compte=%r adresse=%r", username, ip)
        raise HTTPException(401, "Nom d'utilisateur ou mot de passe incorrect")
    undo()
    return db.get_user(account["user_id"])


async def change_password(user: dict, current: str, new: str, ip: str) -> None:
    undo = auth.begin_attempt(user["name"], ip)
    if not await _in_pool(verify_password, current, db.local_get(uid=user["id"])["password"]):
        raise HTTPException(403, "Mot de passe actuel incorrect")
    undo()
    _check_new_password(new, user["name"])
    db.local_set_password(user["id"], await _in_pool(hash_password, new))
    db.delete_user_sessions(user["id"])


async def reset_password(uid: str) -> str:
    password = new_password()
    db.local_set_password(uid, await _in_pool(hash_password, password))
    db.delete_user_sessions(uid)
    return password


def set_admin(uid: str, is_admin: bool) -> None:
    user = db.get_user(uid)
    if user["is_admin"] and not is_admin and db.local_admins() <= 1:
        raise HTTPException(409, "Il faut garder au moins un administrateur")
    db.upsert_user(uid, user["name"], is_admin)


def delete(uid: str, by: dict) -> None:
    """Supprime le compte et sa clé Qobuz. Ses synchros sont mises en pause et confiées à l'admin ; aucun fichier touché."""
    if uid == by["id"]:
        raise HTTPException(409, "Tu ne peux pas supprimer ton propre compte")
    for s in db.sync_list(uid):
        if s["id"] in syncer.RUNNING:
            syncer.RUNNING[s["id"]]["cancel"] = True
    db.local_delete(uid, by["id"], by["name"])


# ------------------------------------------------------------------ secours : python -m app.accounts NOM
def main(argv: list[str]) -> int:
    """Connexion directe à la base : db.init() marquerait en échec les téléchargements en cours du serveur."""
    path = os.path.join(config.DATA_DIR, "history.db")
    if not os.path.exists(path):
        print(f"Base introuvable : {path}")
        return 1
    conn = sqlite3.connect(path, timeout=15)
    try:
        rows = conn.execute("SELECT a.user_id, a.name_key, u.name, u.is_admin FROM local_accounts a "
                            "JOIN users u ON u.id = a.user_id ORDER BY a.name_key").fetchall()
        wanted = unicodedata.normalize("NFKC", " ".join(argv)).strip().casefold()
        found = next((r for r in rows if r[1] == wanted), None)
        if not found:
            print("Usage : python -m app.accounts NOM\nComptes : "
                  + (", ".join(r[2] + (" (admin)" if r[3] else "") for r in rows) or "aucun"))
            return 1
        password = new_password()
        with conn:
            conn.execute("UPDATE local_accounts SET password = ? WHERE user_id = ?", (hash_password(password), found[0]))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (found[0],))
        print(f"Nouveau mot de passe de {found[2]} : {password}\nChange-le après la connexion (menu du compte).")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
