"""Index des tags de la bibliothèque musicale (MUSIC_DIR), pour retrouver un fichier déjà présent à partir de
« artiste + titre » (titres d'une playlist importée qu'on possède déjà). Mis à jour de façon incrémentale."""
import os
import sqlite3
import threading

from . import config, matching, playlists

_lock = threading.Lock()       # base et cache
_scan_lock = threading.Lock()  # une seule lecture du dossier à la fois
_conn: sqlite3.Connection | None = None
_by_title: dict[str, list[dict]] | None = None  # cache mémoire : titre « nettoyé » -> fichiers
_version = 0      # augmente à chaque changement de l'index
_scanned = False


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
    global _conn, _by_title, _scanned, _version
    if _conn is not None:
        _conn.close()
    _conn, _by_title, _scanned = None, None, False
    _version += 1


def _rel(path: str) -> str:
    return os.path.relpath(path, config.MUSIC_DIR).replace(os.sep, "/")


def _store(rows: list[tuple]) -> None:
    with _lock:
        _db().executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?)", rows)
        _db().commit()
        _changed()


def _changed() -> None:
    """À appeler avec _lock."""
    global _by_title, _version
    _by_title = None
    _version += 1


def scan(tagger=None) -> dict:
    """Parcourt MUSIC_DIR ; ne relit les tags que des fichiers nouveaux ou modifiés. Bloquant (à lancer dans un thread).
    _lock n'est pris que pour toucher à la base : les recherches continuent pendant une longue lecture."""
    global _scanned
    tagger = tagger or playlists.read_tags
    skip = os.path.abspath(playlists.pl_dir())
    seen, new, batch = set(), 0, []
    with _scan_lock:
        with _lock:
            known = {r["path"]: (r["mtime"], r["size"]) for r in _db().execute("SELECT path, mtime, size FROM files")}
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
                batch.append((rel, st.st_mtime, st.st_size, t.get("title", ""), t.get("artist", ""), t.get("album", ""),
                              t.get("albumartist", ""), t.get("duration")))
                new += 1
                if len(batch) >= 200:  # une première lecture interrompue reprendra où elle en était
                    _store(batch)
                    batch = []
        if batch:
            _store(batch)
        # Dossier entièrement vide : sans doute un montage absent. On garde l'index (l'existence est vérifiée à l'usage).
        gone = [p for p in known if p not in seen] if seen else []
        if gone:
            with _lock:
                _db().executemany("DELETE FROM files WHERE path = ?", [(p,) for p in gone])
                _db().commit()
                _changed()
        _scanned = True
    return {"files": len(seen), "indexed": new, "removed": len(gone)}


def ready() -> bool:
    """Bibliothèque lue en entier au moins une fois depuis le démarrage ?"""
    return _scanned


def version() -> int:
    return _version


def rows() -> list[dict]:
    with _lock:
        return [dict(r) for r in _db().execute("SELECT * FROM files")]


def exists(rel: str) -> bool:
    return os.path.exists(os.path.join(config.MUSIC_DIR, rel))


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
    try:
        st = os.stat(path)
    except OSError:
        return
    _store([(_rel(path), st.st_mtime, st.st_size, tags.get("title", ""), tags.get("artist", ""),
             tags.get("album", ""), tags.get("albumartist", ""), tags.get("duration"))])


def find(title: str, artist: str, duration=None) -> tuple[str, dict] | None:
    """Fichier de la bibliothèque correspondant au titre (même règles que les autres correspondances) ou None."""
    cands = _load().get(matching.core_title(title), [])
    probe = {"title": title, "artist": artist, "duration": duration, "type": "track"}
    scored = [(matching.score(probe, {"title": r["title"], "artist": r["artist"] or r["albumartist"],
                                      "duration": r["duration"], "type": "track"}), r) for r in cands]
    for s, r in sorted(scored, key=lambda x: x[0], reverse=True):
        if s < config.MATCH_THRESHOLD:
            break
        if exists(r["path"]):  # fichier supprimé ou déplacé : on essaie le suivant
            full = os.path.normpath(os.path.join(config.MUSIC_DIR, r["path"]))
            return full, {"title": r["title"], "artist": r["artist"], "duration": r["duration"]}
    return None
