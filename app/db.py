"""Historique des téléchargements (SQLite, fichier dans DATA_DIR)."""
import os
import sqlite3
import threading

from . import config

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
FIELDS = ("id", "source", "type", "title", "artist", "status", "detail", "note", "created",
          "item_source", "item_id", "duration", "user_id", "user_name", "playlist", "path")
_NEW_COLUMNS = (("item_source", "TEXT"), ("item_id", "TEXT"), ("duration", "REAL"),
                ("user_id", "TEXT"), ("user_name", "TEXT"), ("playlist", "TEXT"),
                ("path", "TEXT"))  # titre : fichier obtenu, relatif à MUSIC_DIR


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
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT, is_admin INTEGER DEFAULT 0, "
            "use_shared INTEGER DEFAULT 0, qobuz_email TEXT, qobuz_token TEXT, last_login REAL)"
        )
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS playlists (filename TEXT PRIMARY KEY, name TEXT, owner_id TEXT, "
            "owner_name TEXT, shared INTEGER DEFAULT 0)"
        )
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS syncs (id TEXT PRIMARY KEY, owner_id TEXT, owner_name TEXT, provider TEXT, "
            "source_id TEXT, source_url TEXT, title TEXT, targets TEXT, mirror INTEGER DEFAULT 0, "
            "active INTEGER DEFAULT 0, frequency_hours INTEGER DEFAULT 24, created REAL, last_run REAL, "
            "next_run REAL, status TEXT DEFAULT 'idle', report TEXT)"
        )
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS sync_tracks (sync_id TEXT, ref TEXT, title TEXT, artist TEXT, path TEXT, "
            "state TEXT, added_to TEXT, PRIMARY KEY (sync_id, ref))"
        )
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS sync_history (id INTEGER PRIMARY KEY AUTOINCREMENT, sync_id TEXT, sync_title TEXT, "
            "owner_id TEXT, owner_name TEXT, title TEXT, artist TEXT, album TEXT, source TEXT, created REAL)"
        )
        _conn.execute("UPDATE syncs SET status='idle' WHERE status='running'")  # synchro coupée par un redémarrage
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id TEXT, expires REAL)"
        )
        # Comptes propres à l'orchestrateur (sans Jellyfin). Table à part : l'empreinte ne circule pas avec `users`.
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS local_accounts (user_id TEXT PRIMARY KEY, name_key TEXT UNIQUE, password TEXT)"
        )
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


def _select(where: str, limit: int, args: tuple = ()) -> list[dict]:
    if _conn is None:
        return []
    with _lock:
        rows = _conn.execute(
            f"SELECT * FROM history WHERE {where} ORDER BY created DESC LIMIT ?", (*args, limit)
        ).fetchall()
    return [dict(r) for r in rows]


def recent(limit: int = 200, user_id: str | None = None) -> list[dict]:
    """user_id=None : tout l'historique (admin). Sinon uniquement celui de cet utilisateur."""
    if user_id is None:
        return _select("status IN ('completed', 'failed')", limit)
    return _select("status IN ('completed', 'failed') AND user_id = ?", limit, (user_id,))


def completed(limit: int = 5000) -> list[dict]:
    return _select("status = 'completed'", limit)


# ---------------------------------------------------------------- utilisateurs / sessions
def _one(sql: str, args: tuple = ()):
    if _conn is None:
        return None
    with _lock:
        r = _conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def _run(sql: str, args: tuple = ()) -> None:
    if _conn is None:
        return
    with _lock:
        _conn.execute(sql, args)
        _conn.commit()


def upsert_user(uid: str, name: str, is_admin: bool, login: bool = False) -> None:
    import time
    _run(
        "INSERT INTO users (id, name, is_admin, last_login) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, is_admin=excluded.is_admin, "
        "last_login=COALESCE(excluded.last_login, users.last_login)",
        (uid, name, int(is_admin), time.time() if login else None),
    )


def get_user(uid: str) -> dict | None:
    return _one("SELECT * FROM users WHERE id = ?", (uid,))


def list_users() -> list[dict]:
    if _conn is None:
        return []
    with _lock:
        rows = _conn.execute("SELECT * FROM users ORDER BY lower(name)").fetchall()
    return [dict(r) for r in rows]


def set_shared(uid: str, allowed: bool) -> None:
    _run("UPDATE users SET use_shared = ? WHERE id = ?", (int(allowed), uid))


def set_qobuz(uid: str, email: str | None, token_enc: str | None) -> None:
    _run("UPDATE users SET qobuz_email = ?, qobuz_token = ? WHERE id = ?", (email, token_enc, uid))


def create_session(token_hash: str, uid: str, expires: float) -> None:
    _run("INSERT INTO sessions (token, user_id, expires) VALUES (?, ?, ?)", (token_hash, uid, expires))


def get_session(token_hash: str) -> dict | None:
    import time
    return _one(
        "SELECT u.*, s.expires FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ? AND s.expires > ?", (token_hash, time.time()))


def delete_session(token_hash: str) -> None:
    _run("DELETE FROM sessions WHERE token = ?", (token_hash,))


def delete_user_sessions(uid: str) -> None:
    _run("DELETE FROM sessions WHERE user_id = ?", (uid,))


def purge_sessions() -> None:
    import time
    _run("DELETE FROM sessions WHERE expires <= ?", (time.time(),))


# ---------------------------------------------------------------- comptes propres à l'orchestrateur
LOCAL_PREFIX = "local-"  # les identifiants Jellyfin sont purement hexadécimaux : aucune confusion possible


def local_add(uid: str, name: str, name_key: str, password: str, is_admin: bool) -> bool:
    """False si le nom est déjà pris."""
    try:
        with _lock, _conn:
            _conn.execute("INSERT INTO local_accounts (user_id, name_key, password) VALUES (?, ?, ?)", (uid, name_key, password))
            _conn.execute("INSERT INTO users (id, name, is_admin) VALUES (?, ?, ?)", (uid, name, int(is_admin)))
        return True
    except sqlite3.IntegrityError:
        return False


def local_get(uid: str | None = None, name_key: str | None = None) -> dict | None:
    return _one("SELECT * FROM local_accounts WHERE user_id = ? OR name_key = ?", (uid, name_key))


def local_set_password(uid: str, password: str) -> None:
    _run("UPDATE local_accounts SET password = ? WHERE user_id = ?", (password, uid))


def local_admins() -> int:
    return _one("SELECT COUNT(*) AS n FROM users u JOIN local_accounts a ON a.user_id = u.id WHERE u.is_admin = 1")["n"]


def local_delete(uid: str, heir_id: str, heir_name: str) -> None:
    with _lock, _conn:
        _conn.execute("UPDATE syncs SET owner_id = ?, owner_name = ?, active = 0, next_run = NULL WHERE owner_id = ?",
                      (heir_id, heir_name, uid))
        for table, col in (("sessions", "user_id"), ("local_accounts", "user_id"), ("users", "id")):
            _conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (uid,))


def adopt(old_id: str, new_id: str, new_name: str) -> None:
    """Rattache à un compte tout ce qui appartenait à un autre identifiant."""
    with _lock, _conn:
        _conn.execute("UPDATE history SET user_id = ?, user_name = ? WHERE user_id = ?", (new_id, new_name, old_id))
        for table in ("syncs", "sync_history", "playlists"):
            _conn.execute(f"UPDATE {table} SET owner_id = ?, owner_name = ? WHERE owner_id = ?", (new_id, new_name, old_id))


# ---------------------------------------------------------------- playlists (propriétaire des fichiers .m3u)
def add_playlist(filename: str, name: str, owner_id: str, owner_name: str, shared: bool) -> None:
    _run("INSERT OR REPLACE INTO playlists (filename, name, owner_id, owner_name, shared) VALUES (?, ?, ?, ?, ?)",
         (filename, name, owner_id, owner_name, int(shared)))


def get_playlist(filename: str) -> dict | None:
    return _one("SELECT * FROM playlists WHERE filename = ?", (filename,))


# ---------------------------------------------------------------- synchronisations de playlists
_SYNC_COLS = {"title", "targets", "mirror", "active", "frequency_hours", "last_run", "next_run", "status", "report"}


def sync_add(row: dict) -> None:
    cols = ("id", "owner_id", "owner_name", "provider", "source_id", "source_url", "title", "targets", "mirror",
            "active", "frequency_hours", "created", "last_run", "next_run", "status", "report")
    _run(f"INSERT INTO syncs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", tuple(row.get(c) for c in cols))


def sync_get(sid: str) -> dict | None:
    return _one("SELECT * FROM syncs WHERE id = ?", (sid,))


def sync_list(owner_id: str | None = None) -> list[dict]:
    if _conn is None:
        return []
    with _lock:
        if owner_id is None:
            rows = _conn.execute("SELECT * FROM syncs ORDER BY created DESC").fetchall()
        else:
            rows = _conn.execute("SELECT * FROM syncs WHERE owner_id = ? ORDER BY created DESC", (owner_id,)).fetchall()
    return [dict(r) for r in rows]


def sync_find(owner_id: str, provider: str, source_id: str) -> dict | None:
    return _one("SELECT * FROM syncs WHERE owner_id = ? AND provider = ? AND source_id = ?",
                (owner_id, provider, source_id))


def sync_update(sid: str, **fields) -> None:
    bad = set(fields) - _SYNC_COLS
    if bad:
        raise ValueError(f"colonnes inconnues : {bad}")
    if not fields:
        return
    _run(f"UPDATE syncs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), sid))


def sync_delete(sid: str) -> None:
    _run("DELETE FROM sync_tracks WHERE sync_id = ?", (sid,))
    _run("DELETE FROM syncs WHERE id = ?", (sid,))


def sync_due(now: float) -> list[dict]:
    if _conn is None:
        return []
    with _lock:
        rows = _conn.execute("SELECT * FROM syncs WHERE active = 1 AND status != 'running' AND next_run IS NOT NULL "
                             "AND next_run <= ?", (now,)).fetchall()
    return [dict(r) for r in rows]


def tracks_get(sid: str) -> dict[str, dict]:
    if _conn is None:
        return {}
    with _lock:
        rows = _conn.execute("SELECT * FROM sync_tracks WHERE sync_id = ?", (sid,)).fetchall()
    return {r["ref"]: dict(r) for r in rows}


def track_save(sid: str, ref: str, title: str, artist: str, path: str | None, state: str, added_to: str = "[]") -> None:
    _run("INSERT OR REPLACE INTO sync_tracks (sync_id, ref, title, artist, path, state, added_to) VALUES (?,?,?,?,?,?,?)",
         (sid, ref, title, artist, path, state, added_to))


def sync_history_add(sync: dict, title: str, artist: str, album: str | None, source: str, created: float) -> None:
    """Un titre téléchargé par une synchro. Conservé même si la synchro est supprimée (les fichiers restent aussi)."""
    try:
        _run("INSERT INTO sync_history (sync_id, sync_title, owner_id, owner_name, title, artist, album, source, created) "
             "VALUES (?,?,?,?,?,?,?,?,?)",
             (sync["id"], sync["title"], sync["owner_id"], sync["owner_name"], title, artist, album, source, created))
    except sqlite3.Error:
        pass  # l'historique ne doit jamais casser un téléchargement


def sync_history(owner_id: str | None = None, sync_id: str | None = None, limit: int = 100) -> list[dict]:
    """owner_id=None : toutes les synchros (admin). Du plus récent au plus ancien."""
    if _conn is None:
        return []
    with _lock:
        rows = _conn.execute(
            "SELECT * FROM sync_history WHERE (? IS NULL OR owner_id = ?) AND (? IS NULL OR sync_id = ?) "
            "ORDER BY id DESC LIMIT ?", (owner_id, owner_id, sync_id, sync_id, limit)).fetchall()
    return [dict(r) for r in rows]


def track_delete(sid: str, ref: str) -> None:
    _run("DELETE FROM sync_tracks WHERE sync_id = ? AND ref = ?", (sid, ref))
