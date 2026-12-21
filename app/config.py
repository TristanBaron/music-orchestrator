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


def jellyfin_headers() -> dict:
    """Authorization est la méthode actuelle ; X-Emby-Token reste envoyé pour les anciennes versions."""
    return {"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"', "X-Emby-Token": JELLYFIN_API_KEY}