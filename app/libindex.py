"""Index des tags de la bibliothèque musicale (MUSIC_DIR), pour retrouver un fichier déjà présent à partir de
« artiste + titre » (titres d'une playlist importée qu'on possède déjà). Mis à jour de façon incrémentale."""
import os
import sqlite3
import threading

from . import config, matching, playlists

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_by_title: dict[str, list[dict]] | None = None  # cache mémoire : titre « nettoyé » -> fichiers


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        _conn = sqlite3.connect(os.path.join(config.DATA_DIR, "library_index.db"), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, "
                      "title TEXT, artist TEXT, album TEXT, albumartist TEXT, duration INTEGER)")
        _conn.commit()
    return _conn


def reset() -> None:
    """Pour les tests : oublie la connexion et le cache."""
    global _conn, _by_title
    if _conn is not None:
        _conn.close()
    _conn, _by_title = None, None


def _rel(path: str) -> str:
    return os.path.relpath(path, config.MUSIC_DIR).replace(os.sep, "/")


def scan(tagger=None, progress=None) -> dict:
    """Parcourt MUSIC_DIR ; ne relit les tags que des fichiers nouveaux ou modifiés. Bloquant (à lancer dans un thread)."""
    global _by_title
    tagger = tagger or playlists.read_tags
    skip = os.path.abspath(playlists.pl_dir())
    seen, new = set(), 0
    with _lock:
        db = _db()
        known = {r["path"]: (r["mtime"], r["size"]) for r in db.execute("SELECT path, mtime, size FROM files")}
        for root, dirs, files in os.walk(config.MUSIC_DIR):
            if os.path.abspath(root) == skip:
                dirs[:] = []
                continue
            for f in files:
                if os.path.splitext(f)[1].lower() not in playlists.AUDIO:
                    continue
                full = os.path.join(root, f)
                rel = _rel(full)
                seen.add(rel)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if known.get(rel) == (st.st_mtime, st.st_size):
                    continue
                t = tagger(full) or {}
                db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?)",
                           (rel, st.st_mtime, st.st_size, t.get("title", ""), t.get("artist", ""), t.get("album", ""),
                            t.get("albumartist", ""), t.get("duration")))
                new += 1
                if progress and new % 200 == 0:
                    progress(new)
        gone = [p for p in known if p not in seen]
        db.executemany("DELETE FROM files WHERE path = ?", [(p,) for p in gone])
        db.commit()
        _by_title = None
    return {"files": len(seen), "indexed": new, "removed": len(gone)}


def _load() -> dict[str, list[dict]]:
    global _by_title
    with _lock:
        if _by_title is None:
            idx: dict[str, list[dict]] = {}
            for r in _db().execute("SELECT * FROM files WHERE title != ''"):
                idx.setdefault(matching.core_title(r["title"]), []).append(dict(r))
            _by_title = idx
        return _by_title


def add(path: str, tags: dict) -> None:
    """Enregistre un fichier tout juste téléchargé (évite un nouveau scan complet)."""
    global _by_title
    try:
        st = os.stat(path)
    except OSError:
        return
    with _lock:
        _db().execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?)",
                      (_rel(path), st.st_mtime, st.st_size, tags.get("title", ""), tags.get("artist", ""),
                       tags.get("album", ""), tags.get("albumartist", ""), tags.get("duration")))
        _db().commit()
        _by_title = None


def find(title: str, artist: str, duration=None) -> tuple[str, dict] | None:
    """Fichier de la bibliothèque correspondant au titre (même règles que les autres correspondances) ou None."""
    cands = _load().get(matching.core_title(title), [])
    probe = {"title": title, "artist": artist, "duration": duration, "type": "track"}
    best, best_s = None, 0.0
    for r in cands:
        s = matching.score(probe, {"title": r["title"], "artist": r["artist"] or r["albumartist"],
                                   "duration": r["duration"], "type": "track"})
        if s > best_s:
            best, best_s = r, s
    if best and best_s >= config.MATCH_THRESHOLD:
        full = os.path.normpath(os.path.join(config.MUSIC_DIR, best["path"]))
        if os.path.exists(full):
            return full, {"title": best["title"], "artist": best["artist"], "duration": best["duration"]}
    return None