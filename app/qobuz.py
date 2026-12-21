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


def _client():
    return docker.from_env()


def _exec(cmd: list[str]) -> tuple[int, str]:
    container = _client().containers.get(config.QOBUZ_CONTAINER)
    res = container.exec_run(cmd, demux=False)
    return res.exit_code, (res.output or b"").decode("utf-8", "replace")


async def search(query: str, kind: str, limit: int) -> list[dict]:
    code, out = await asyncio.to_thread(
        _exec, ["python", "-c", _SEARCH_SCRIPT, query, kind, str(limit)]
    )
    if MARK not in out:
        raise RuntimeError(f"recherche Qobuz échouée (code {code}) : {out[-300:]}")
    items = json.loads(out.split(MARK, 1)[1])
    for it in items:
        it.update(source="qobuz", type=kind)
    return items


def download_url(kind: str, item_id: str) -> str:
    return f"https://play.qobuz.com/{kind}/{item_id}"


def run_download(url: str) -> tuple[bool, str]:
    cmd = ["python", "-m", "qobuz_dl", "dl", url]
    if config.QOBUZ_OUT_DIR:
        cmd += ["-d", config.QOBUZ_OUT_DIR]
    if config.QOBUZ_QUALITY:
        cmd += ["-q", config.QOBUZ_QUALITY]
    code, out = _exec(cmd)
    tail = out.strip()[-400:]
    ok = code == 0 and "Traceback" not in out and "Invalid url" not in out
    return ok, tail
