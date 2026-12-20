# Music orchestrator (Jellyfin + qobuz-dl + yubal)

Recherche unifiée Qobuz + YouTube Music. Si un titre/album existe sur Qobuz → qobuz-dl, sinon → yubal.
Quand un téléchargement se termine, un scan Jellyfin est déclenché (regroupé, 20 s après le dernier).

## Installation
1. Dans Jellyfin : Tableau de bord > Clés API > créer une clé. La mettre dans `JELLYFIN_API_KEY`.
2. Éditer `docker-compose.yml` : nom du conteneur qobuz-dl, URL de yubal, URL de Jellyfin.
   Les conteneurs doivent partager un réseau docker (sinon mettre les IP du NAS).
3. `docker compose up -d --build` puis ouvrir `http://IP_NAS:8099`.
4. Plugin Custom Tabs dans Jellyfin : créer un onglet avec
   `<iframe src="http://IP_NAS:8099" style="width:100%;height:calc(100vh - 140px);border:0"></iframe>`
   (si Jellyfin est en HTTPS, l'orchestrateur doit l'être aussi : mixed content bloqué sinon).
5. Les dossiers de sortie de qobuz-dl et yubal doivent être dans une bibliothèque Musique Jellyfin.

## API
- `GET /api/search?q=...&type=track|album&dedupe=true`
- `POST /api/download` `{source, type, id, title, artist}`
- `GET /api/jobs`

Réglage du matching : `MATCH_THRESHOLD` (0.85 par défaut). Plus bas = plus de titres envoyés à Qobuz.
Tests : `pytest tests`.
