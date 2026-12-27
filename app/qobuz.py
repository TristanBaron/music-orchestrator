"""Qobuz via `docker exec` dans le conteneur qobuz-dl (réutilise son config.ini / token)."""
import asyncio
import json

import docker

from . import config

MARK = "@@JSON@@"

# Exécuté DANS le conteneur qobuz-dl : réutilise sa config (token, app_id, secrets) pour chercher.
_SEARCH_SCRIPT = r'''
import sys, json, logging, configparser, contextlib, io
logging.disable(logging.CRITICAL)
query, kind, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
sink = io.StringIO()
with contextlib.redirect_stdout(sink):
    from qobuz_dl.cli import CONFIG_FILE, _keyring_load
    from qobuz_dl.utils import read_config_file
    from qobuz_dl.qopy import Client
    cfg = configparser.ConfigParser(interpolation=None)
    read_config_file(cfg, CONFIG_FILE)
    sec = "qobuz" if cfg.has_section("qobuz") else "DEFAULT"
    email = cfg.get(sec, "email")
    ini_token = cfg.get(sec, "auth_token", fallback="")
    nokr = str(cfg.get(sec, "disable_keyring", fallback="false")).strip().lower() in ("true", "yes", "y", "1")
    if nokr:
        token = ini_token or cfg.get(sec, "password", fallback="")
    else:
        token = _keyring_load("auth_token") or ini_token
    import os
    if os.environ.get("ORCH_QOBUZ_TOKEN"):  # clé personnelle d'un utilisateur (jamais passée en argument)
        email, token = os.environ.get("ORCH_QOBUZ_EMAIL") or email, os.environ["ORCH_QOBUZ_TOKEN"]
    pwd = token or cfg.get(sec, "password", fallback="")
    app_id = cfg.get(sec, "app_id")
    secrets = [s for s in cfg.get(sec, "secrets").split(",") if s]
    client = Client(email, pwd, app_id, secrets, user_auth_token=token)
    data = client.search_tracks(query, limit) if kind == "track" else client.search_albums(query, limit)

def pick(d, *path):
    for p in path:
        d = d.get(p) if isinstance(d, dict) else None
    return d

out = []
for it in (data.get(kind + "s", {}) or {}).get("items", []):
    if it.get("streamable") is False:
        continue
    title = it.get("title", "")
    if it.get("version"):
        title += " (" + it["version"] + ")"
    if kind == "track":
        artist = pick(it, "performer", "name") or pick(it, "album", "artist", "name") or ""
        album = pick(it, "album", "title") or ""
        cover = pick(it, "album", "image", "large") or pick(it, "album", "image", "small")
        year = (pick(it, "album", "release_date_original") or "")[:4]
    else:
        artist = pick(it, "artist", "name") or ""
        album = it.get("title", "")
        cover = pick(it, "image", "large") or pick(it, "image", "small")
        year = (it.get("release_date_original") or "")[:4]
    out.append({"id": str(it["id"]), "title": title, "artist": artist, "album": album,
                "cover": cover, "year": year, "duration": it.get("duration"),
                "tracks": it.get("tracks_count") if kind == "album" else None})
sys.stdout.write("@@JSON@@" + json.dumps(out))
'''


# Playlist Qobuz (nom + titres) : même authentification que la recherche (clé perso par variables d'environnement).
_PLAYLIST_SCRIPT = r'''
import sys, json, logging, configparser, contextlib, io
logging.disable(logging.CRITICAL)
sink = io.StringIO()
with contextlib.redirect_stdout(sink):
    from qobuz_dl.cli import CONFIG_FILE, _keyring_load
    from qobuz_dl.utils import read_config_file
    from qobuz_dl.qopy import Client
    cfg = configparser.ConfigParser(interpolation=None)
    read_config_file(cfg, CONFIG_FILE)
    sec = "qobuz" if cfg.has_section("qobuz") else "DEFAULT"
    email = cfg.get(sec, "email")
    ini_token = cfg.get(sec, "auth_token", fallback="")
    nokr = str(cfg.get(sec, "disable_keyring", fallback="false")).strip().lower() in ("true", "yes", "y", "1")
    if nokr:
        token = ini_token or cfg.get(sec, "password", fallback="")
    else:
        token = _keyring_load("auth_token") or ini_token
    import os
    if os.environ.get("ORCH_QOBUZ_TOKEN"):  # clé personnelle d'un utilisateur (jamais passée en argument)
        email, token = os.environ.get("ORCH_QOBUZ_EMAIL") or email, os.environ["ORCH_QOBUZ_TOKEN"]
    pwd = token or cfg.get(sec, "password", fallback="")
    app_id = cfg.get(sec, "app_id")
    secrets = [s for s in cfg.get(sec, "secrets").split(",") if s]
    client = Client(email, pwd, app_id, secrets, user_auth_token=token)
    chunks = list(client.get_plist_meta(sys.argv[1]))

out = {"name": (chunks[0].get("name") if chunks else "") or "", "tracks": []}
for ch in chunks:
    for it in (ch.get("tracks") or {}).get("items", []):
        if it.get("streamable") is False:
            continue
        title = it.get("title", "")
        if it.get("version"):
            title += " (" + it["version"] + ")"
        perf = it.get("performer") or {}
        out["tracks"].append({"id": str(it["id"]), "title": title, "artist": perf.get("name") or "",
                              "duration": it.get("duration")})
sys.stdout.write("@@JSON@@" + json.dumps(out))
'''


async def fetch_playlist(playlist_id: str, access: dict | None) -> dict:
    code, out = await asyncio.to_thread(_exec, ["python", "-c", _PLAYLIST_SCRIPT, playlist_id], access)
    if MARK not in out:
        raise RuntimeError(f"lecture de la playlist Qobuz échouée (code {code}) : {out[-300:]}")
    return json.loads(out.split(MARK, 1)[1])


def _client():
    return docker.from_env()


def _env(access: dict | None) -> dict:
    """Clé personnelle -> variables d'environnement de l'exec (pas visibles dans `ps`). Clé commune -> rien."""
    if access and access.get("token"):
        return {"ORCH_QOBUZ_EMAIL": access.get("email") or "", "ORCH_QOBUZ_TOKEN": access["token"]}
    return {}


def _exec(cmd: list[str], access: dict | None = None) -> tuple[int, str]:
    # Appels par NOM de conteneur : un filtre devant Docker (voir README, « Sécurité ») peut n'autoriser que celui-ci.
    api = _client().api
    eid = api.exec_create(config.QOBUZ_CONTAINER, cmd, environment=_env(access))["Id"]
    out = api.exec_start(eid) or b""
    return api.exec_inspect(eid)["ExitCode"], out.decode("utf-8", "replace")


# Téléchargement avec une clé personnelle : config.ini temporaire (copie de celui de qobuz-dl, email/token remplacés),
# supprimé à la fin. Le token ne reste donc jamais sur le disque du NAS. --no-db : pas de base de suivi par utilisateur.
_USER_DL_SCRIPT = r'''
import os, sys, shutil, tempfile, subprocess, configparser
base = os.path.join(os.environ.get("CONFIG_DIR") or os.path.expanduser("~/.config"), "qobuz-dl", "config.ini")
cfg = configparser.ConfigParser(interpolation=None)
cfg.read(base, encoding="utf-8")
sec = "qobuz" if cfg.has_section("qobuz") else "DEFAULT"
token = os.environ.pop("ORCH_QOBUZ_TOKEN")
email = os.environ.pop("ORCH_QOBUZ_EMAIL", "")
for k, v in (("email", email), ("auth_token", token), ("user_auth_token", token), ("password", ""), ("disable_keyring", "true")):
    cfg.set(sec, k, v)
tmp = tempfile.mkdtemp(prefix="orch-")
try:
    os.makedirs(os.path.join(tmp, "qobuz-dl"))
    with open(os.path.join(tmp, "qobuz-dl", "config.ini"), "w", encoding="utf-8") as f:
        cfg.write(f)
    env = dict(os.environ, CONFIG_DIR=tmp)
    r = subprocess.run([sys.executable, "-m", "qobuz_dl", "dl", "--no-db"] + sys.argv[1:], env=env, capture_output=True, text=True)
    sys.stdout.write((r.stdout or "") + (r.stderr or ""))
    sys.exit(r.returncode)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
'''


async def search(query: str, kind: str, limit: int, access: dict | None = None) -> list[dict]:
    code, out = await asyncio.to_thread(
        _exec, ["python", "-c", _SEARCH_SCRIPT, query, kind, str(limit)], access
    )
    if MARK not in out:
        raise RuntimeError(f"recherche Qobuz échouée (code {code}) : {out[-300:]}")
    items = json.loads(out.split(MARK, 1)[1])
    for it in items:
        it.update(source="qobuz", type=kind)
    return items


def download_url(kind: str, item_id: str) -> str:
    return f"https://play.qobuz.com/{kind}/{item_id}"


async def validate(email: str, token: str) -> None:
    """Vérifie une clé personnelle (lève RuntimeError si Qobuz la refuse)."""
    await search("test", "track", 1, {"key": "check", "email": email, "token": token})


def run_download(url: str, access: dict | None = None) -> tuple[bool, str]:
    extra = [url]
    if config.QOBUZ_OUT_DIR:
        extra += ["-d", config.QOBUZ_OUT_DIR]
    if config.QOBUZ_QUALITY:
        extra += ["-q", config.QOBUZ_QUALITY]
    if access and access.get("token"):
        cmd = ["python", "-c", _USER_DL_SCRIPT, *extra]
    else:
        # --no-db : la liste interne de qobuz-dl ignorerait un titre dont le fichier a été supprimé. Les fichiers encore
        # présents à leur place sont de toute façon sautés.
        cmd = ["python", "-m", "qobuz_dl", "dl", "--no-db", *extra]
    code, out = _exec(cmd, access)
    tail = out.strip()[-400:]
    ok = code == 0 and "Traceback" not in out and "Invalid url" not in out
    return ok, tail
