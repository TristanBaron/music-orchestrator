import os

QOBUZ_CONTAINER = os.getenv("QOBUZ_CONTAINER", "qobuzdl")
# Dossier de sortie passé à qobuz-dl (-d). Vide = celui du config.ini de qobuz-dl.
QOBUZ_OUT_DIR = os.getenv("QOBUZ_OUT_DIR", "")
QOBUZ_QUALITY = os.getenv("QOBUZ_QUALITY", "")  # 5, 6, 7 ou 27 ; vide = config.ini

YUBAL_URL = os.getenv("YUBAL_URL", "http://yubal:8000").rstrip("/")

JELLYFIN_URL = os.getenv("JELLYFIN_URL", "").rstrip("/")
JELLYFIN_API_KEY = os.getenv("JELLYFIN_API_KEY", "")
JELLYFIN_REFRESH_DELAY = int(os.getenv("JELLYFIN_REFRESH_DELAY", "20"))

MATCH_THRESHOLD = float(os.getenv("MATCH_THRESHOLD", "0.85"))
SEARCH_LIMIT = int(os.getenv("SEARCH_LIMIT", "12"))

# Dossier persistant (base SQLite de l'historique). À monter en volume.
DATA_DIR = os.getenv("DATA_DIR", "/data")

# Seuil de correspondance pour les aperçus (plus tolérant que le dispatch : on veut juste reconnaître le titre).
PREVIEW_THRESHOLD = float(os.getenv("PREVIEW_THRESHOLD", "0.75"))

# Rafraîchissement périodique de l'index de la bibliothèque Jellyfin (minutes).
LIBRARY_REFRESH_MINUTES = int(os.getenv("LIBRARY_REFRESH_MINUTES", "10"))


# --- Playlists (.m3u) ---
# Dossier musique monté dans l'orchestrateur (le même que celui de qobuz-dl / yubal). Vide = fonction désactivée.
MUSIC_DIR = os.getenv("MUSIC_DIR", "").rstrip("/")
# Sous-dossier des playlists, DANS MUSIC_DIR (les chemins du .m3u sont relatifs à lui).
PLAYLISTS_SUBDIR = os.getenv("PLAYLISTS_SUBDIR", "_Playlists")

# Nombre maximum de titres lus dans une playlist importée (les suivants sont ignorés, avec un avertissement).
MAX_PLAYLIST_TRACKS = int(os.getenv("MAX_PLAYLIST_TRACKS", "500"))

# --- Comptes utilisateurs ---
# Toujours actifs : comptes Jellyfin si JELLYFIN_URL est renseigné, sinon comptes propres à l'orchestrateur.
# AUTH_ENABLED=false pour les désactiver (accès libre : tout visiteur est admin).
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "true").strip().lower() not in ("false", "0", "no")
# Chiffre les tokens Qobuz des utilisateurs en base. Vide = clé générée et gardée dans DATA_DIR/secret.key.
SECRET_KEY = os.getenv("SECRET_KEY", "")
SESSION_DAYS = int(os.getenv("SESSION_DAYS", "30"))
# Revérification des comptes auprès de Jellyfin (minutes) : ferme les sessions des comptes supprimés ou désactivés.
ACCOUNT_CHECK_MINUTES = max(1, int(os.getenv("ACCOUNT_CHECK_MINUTES", "5")))
# Cookie de session. Page servie dans un iframe sur le même domaine (musique.nas.…) : "lax" suffit.
# Domaine différent de Jellyfin : COOKIE_SAMESITE=none (impose HTTPS).
COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax").strip().lower()
# Adresse(s) publique(s) de Jellyfin, séparées par des espaces : seuls sites autorisés à afficher la page en iframe.
FRAME_ANCESTORS = " ".join(os.getenv("FRAME_ANCESTORS", "").replace(";", " ").replace(",", " ").split())
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "auto").strip().lower()  # auto | true | false


def local_accounts() -> bool:
    """Comptes propres à l'orchestrateur (pas de Jellyfin configuré) ?"""
    return AUTH_ENABLED and not JELLYFIN_URL


def jellyfin_headers() -> dict:
    """Authorization est la méthode actuelle ; X-Emby-Token reste envoyé pour les anciennes versions."""
    return {"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"', "X-Emby-Token": JELLYFIN_API_KEY}