"""Historique des téléchargements (SQLite, fichier dans DATA_DIR)."""
import os
import sqlite3
import threading

from . import config

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
FIELDS = ("id", "source", "type", "title", "artist", "status", "detail", "note", "created",
          "item_source", "item_id", "duration")
_NEW_COLUMNS = (("item_source", "TEXT"), ("item_id", "TEXT"), ("duration", "REAL"))


def init() -> None:
    global _conn
    os.makedirs(config.DATA_DIR, exist_ok=True)
    _conn = sqlite3.connect(os.path.join(config.DATA_DIR, "history.db"), check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    with _lock:
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS history (id TEXT PRIMARY KEY, source TEXT, type TEXT, "
            "title TEXT, artist TEXT, status TEXT, detail TEXT, note TEXT, created REAL)"
        )
        # Migration : anciennes bases sans les colonnes du résultat d'origine.
        have = {r[1] for r in _conn.execute("PRAGMA table_info(history)")}
        for name, typ in _NEW_COLUMNS:
            if name not in have:
                _conn.execute(f"ALTER TABLE history ADD COLUMN {name} {typ}")
        # Jobs coupés par un redémarrage : on ne les laisse pas « en cours » pour toujours.
        _conn.execute(
            "UPDATE history SET status='failed', detail='interrompu par un redémarrage' "
            "WHERE status IN ('queued', 'downloading')"
        )
        _conn.commit()


def save(job: dict) -> None:
    if _conn is None:
        return
    try:
        with _lock:
            _conn.execute(
                f"INSERT OR REPLACE INTO history ({', '.join(FIELDS)}) VALUES ({', '.join('?' * len(FIELDS))})",
                tuple(job.get(f) for f in FIELDS),
            )
            _conn.commit()
    except sqlite3.Error:
        pass  # l'historique ne doit jamais casser un téléchargement


def _select(where: str, limit: int) -> list[dict]:
    if _conn is None:
        return []
    with _lock:
        rows = _conn.execute(
            f"SELECT * FROM history WHERE {where} ORDER BY created DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def recent(limit: int = 200) -> list[dict]:
    return _select("status IN ('completed', 'failed')", limit)


def completed(limit: int = 5000) -> list[dict]:
    return _select("status = 'completed'", limit)