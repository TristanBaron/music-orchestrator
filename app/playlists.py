"""Playlists .m3u dans MUSIC_DIR/_Playlists (lues aussi par Jellyfin et Navidrome).

- Les chemins écrits dans le .m3u sont RELATIFS au dossier des playlists (../Artiste/Album/01.flac) : ils restent
  valables quel que soit le point de montage vu par Jellyfin, Navidrome, qobuz-dl ou yubal.
- Perso : « alice - Road trip.m3u » (modifiable par alice et les admins). Partagée : « Road trip.m3u » (modifiable par tous).
- Un .m3u déjà présent dans le dossier et inconnu de l'orchestrateur est traité comme une playlist partagée.
"""
import os
import re
import threading

from . import config, db, matching

AUDIO = {".flac", ".mp3", ".m4a", ".opus", ".ogg", ".wav", ".aac", ".alac"}
PLAYLIST_EXT = (".m3u", ".m3u8")
_lock = threading.Lock()
_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def enabled() -> bool:
    return bool(config.MUSIC_DIR) and os.path.isdir(config.MUSIC_DIR)


def pl_dir() -> str:
    return os.path.join(config.MUSIC_DIR, config.PLAYLISTS_SUBDIR)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", _BAD.sub(" ", s or "")).strip(" .")[:80]


def filename_for(name: str, user: dict, shared: bool) -> str:
    n = clean(name)
    if not n:
        raise ValueError("nom de playlist vide")
    if shared or not config.AUTH_ENABLED:
        return n + ".m3u"
    return f"{clean(user['name'])} - {n}.m3u"


def _can_edit(user: dict, meta: dict | None) -> bool:
    return bool(user["is_admin"] or meta is None or meta["shared"] or meta["owner_id"] == user["id"])


def _count(path: str) -> int:
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            return sum(1 for line in f if line.strip() and not line.startswith("#"))
    except OSError:
        return 0


def list_for(user: dict) -> list[dict]:
    """Playlists que cet utilisateur peut voir et compléter (l'admin voit tout)."""
    d = pl_dir()
    if not os.path.isdir(d):
        return []
    out = []
    for fn in sorted(os.listdir(d), key=str.lower):
        if not fn.lower().endswith(PLAYLIST_EXT):
            continue
        meta = db.get_playlist(fn)
        if not _can_edit(user, meta):
            continue
        out.append({
            "id": fn,
            "name": meta["name"] if meta else os.path.splitext(fn)[0],
            "owner": meta["owner_name"] if meta else None,
            "shared": bool(meta is None or meta["shared"]),
            "mine": bool(meta and meta["owner_id"] == user["id"]),
            "tracks": _count(os.path.join(d, fn)),
        })
    return out


def resolve(user: dict, playlist_id: str) -> dict | None:
    """Entrée de list_for correspondant à l'id (jamais de chemin construit à partir de l'entrée utilisateur)."""
    return next((p for p in list_for(user) if p["id"] == playlist_id), None)


def create(name: str, shared: bool, user: dict) -> dict:
    fn = filename_for(name, user, shared)
    os.makedirs(pl_dir(), exist_ok=True)
    path = os.path.join(pl_dir(), fn)
    with _lock:
        if os.path.exists(path):
            raise FileExistsError("Cette playlist existe déjà")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("#EXTM3U\n")
    try:
        os.chmod(path, 0o666)  # modifiable aussi depuis le partage réseau / les autres conteneurs
    except OSError:
        pass
    db.add_playlist(fn, clean(name), user["id"], user["name"], shared or not config.AUTH_ENABLED)
    return resolve(user, fn)


# ------------------------------------------------------------------ repérage des fichiers téléchargés
def new_files(since: float) -> list[str]:
    """Fichiers audio apparus ou modifiés depuis `since` (mtime/ctime), hors dossier des playlists.
    Un fichier créé modifie la date de son dossier : on ne regarde donc le détail que des dossiers récents."""
    skip = os.path.abspath(pl_dir())
    out = []
    for root, dirs, files in os.walk(config.MUSIC_DIR):
        if os.path.abspath(root) == skip:
            dirs[:] = []
            continue
        try:
            st = os.stat(root)
            recent = max(st.st_mtime, st.st_ctime) >= since
        except OSError:
            recent = True
        if not recent:
            continue
        for f in files:
            if os.path.splitext(f)[1].lower() in AUDIO:
                p = os.path.join(root, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if max(st.st_mtime, st.st_ctime) >= since:
                    out.append(p)
    return out


def read_tags(path: str) -> dict:
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
    except Exception:
        return {}
    if f is None:
        return {}

    def g(k):
        v = f.get(k)
        return str(v[0]) if v else ""

    def num(v):
        m = re.match(r"\d+", v or "")
        return int(m.group()) if m else 0
    info = getattr(f, "info", None)
    return {"title": g("title"), "artist": g("artist"), "album": g("album"),
            "albumartist": g("albumartist"), "track": num(g("tracknumber")),
            "disc": num(g("discnumber")) or 1, "duration": int(info.length) if info and getattr(info, "length", 0) else None}


def select(kind: str, title: str, artist: str, duration, files: list[str], tagger=None) -> list[tuple[str, dict]]:
    """Parmi les nouveaux fichiers, ceux qui correspondent à la demande (d'autres téléchargements peuvent tomber
    dans la même fenêtre : autre utilisateur, tâche planifiée de yubal…). Retourne [(chemin, tags)] dans l'ordre."""
    tagger = tagger or read_tags  # résolu à l'appel (et non à la définition)
    tags = {p: tagger(p) for p in files}
    thr = config.PREVIEW_THRESHOLD
    if kind == "track":
        probe = {"title": title, "artist": artist, "duration": duration, "type": "track"}
        scored = [(matching.score(probe, {**t, "type": "track"}) if t.get("title") else 0.0, p) for p, t in tags.items()]
        best = max(scored, default=(0.0, None))
        if best[1] and best[0] >= thr:
            return [(best[1], tags[best[1]])]
        if len(files) == 1:  # tags illisibles mais un seul nouveau fichier : c'est forcément lui
            return [(files[0], tags[files[0]])]
        return []
    probe = {"title": title, "artist": artist, "type": "album"}
    keep = []
    for p, t in tags.items():
        cand = {"title": t.get("album", ""), "artist": t.get("albumartist") or t.get("artist", ""), "type": "album"}
        if t.get("album") and matching.score(probe, cand) >= thr:
            keep.append((p, t))
    keep.sort(key=lambda x: (x[1].get("disc", 1), x[1].get("track", 0), x[0]))
    return keep


def rel_path(path: str) -> str:
    return os.path.relpath(path, pl_dir()).replace(os.sep, "/")


def append_entries(filename: str, entries: list[tuple[str, dict]]) -> list[str]:
    """Ajoute les entrées au .m3u sans doublon (écriture atomique). Retourne les chemins relatifs réellement ajoutés."""
    d = pl_dir()
    path = os.path.join(d, filename)
    with _lock:
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                content = f.read()
        except FileNotFoundError:
            content = "#EXTM3U\n"
        known = {os.path.normpath(line.strip()) for line in content.splitlines() if line.strip() and not line.startswith("#")}
        lines, added = [], []
        for p, t in entries:
            rel = rel_path(p)
            if os.path.normpath(rel) in known:
                continue
            known.add(os.path.normpath(rel))
            label = " - ".join(x for x in (t.get("artist"), t.get("title")) if x)
            if label:
                lines.append(f"#EXTINF:{t.get('duration') or -1},{label}")
            lines.append(rel)
            added.append(rel)
        if not lines:
            return []
        if not content.lstrip().startswith("#EXTM3U"):
            content = "#EXTM3U\n" + content
        if not content.endswith("\n"):
            content += "\n"
        _write(path, content + "\n".join(lines) + "\n")
    return added


def _write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o666)
    except OSError:
        pass


def append(filename: str, entries: list[tuple[str, dict]]) -> int:
    return len(append_entries(filename, entries))


def remove_entries(filename: str, rels: list[str]) -> int:
    """Retire du .m3u ces chemins (et leur ligne #EXTINF). Ne touche à rien d'autre. Retourne le nombre retiré."""
    path = os.path.join(pl_dir(), filename)
    drop = {os.path.normpath(r) for r in rels}
    with _lock:
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return 0
        out, removed = [], 0
        for line in lines:
            if line.strip() and not line.startswith("#") and os.path.normpath(line.strip()) in drop:
                if out and out[-1].startswith("#EXTINF"):
                    out.pop()
                removed += 1
                continue
            out.append(line)
        if removed:
            _write(path, "\n".join(out) + "\n")
    return removed


def create_unique(name: str, shared: bool, user: dict) -> dict:
    """Comme create(), mais « Nom (2) », « Nom (3) »… si une playlist de ce nom existe déjà."""
    base = clean(name) or "Playlist"
    for i in range(1, 100):
        try:
            return create(base if i == 1 else f"{base} ({i})", shared, user)
        except FileExistsError:
            continue
    raise FileExistsError("Trop de playlists portent ce nom")


def add_after_download(filenames: list[str], job: dict, since: float) -> str:
    """Appelé quand un téléchargement est terminé : ajoute les nouveaux fichiers à chaque playlist choisie
    (repérage fait une seule fois). Retourne la note à afficher dans l'historique."""
    files = new_files(since)
    picked = select(job["type"], job.get("title", ""), job.get("artist", ""), job.get("duration"), files)
    if not picked:
        return "Playlists : aucun nouveau fichier reconnu (déjà présent ?), rien ajouté"
    return add_to(filenames, picked)


def add_to(filenames: list[str], picked: list[tuple[str, dict]]) -> str:
    """Ajoute ces fichiers à chaque playlist. Retourne la note à afficher dans l'historique."""
    parts = []
    for fn in filenames:
        meta = db.get_playlist(fn)
        name = meta["name"] if meta else os.path.splitext(fn)[0]
        try:
            n = append(fn, picked)
            parts.append(f"« {name} » (+{n})" if n else f"« {name} » (déjà dedans)")
        except OSError as e:
            parts.append(f"« {name} » : échec ({str(e)[:50]})")
    return ("Ajouté à " if len(filenames) == 1 else "Ajouté aux playlists ") + ", ".join(parts)
