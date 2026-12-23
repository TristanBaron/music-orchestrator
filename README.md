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


## Comptes utilisateurs

Dès que `JELLYFIN_URL` est défini, la page demande une connexion avec un compte Jellyfin (le mot de passe n'est jamais stocké).

- **Clé Qobuz personnelle** : « Mon compte Qobuz » (email + token récupéré sur play.qobuz.com). Vérifiée avant enregistrement, chiffrée en base (`SECRET_KEY`).
- **Clé commune** : celle de ton conteneur qobuz-dl. L'admin coche, dans « Utilisateurs », qui peut l'utiliser ; la clé perso a la priorité.
- Sans clé ni autorisation : recherche et téléchargement YouTube Music (yubal) uniquement.
- Bibliothèque commune ; historique par utilisateur (l'admin voit tout). yubal et ses cookies restent globaux.
- Pour que le cookie de session fonctionne dans l'iframe Jellyfin : servir l'orchestrateur en HTTPS sur un sous-domaine du même site, ex. `musique.exemple.fr`.


## Playlists (.m3u)

Avec `MUSIC_DIR` (dossier musique monté dans l'orchestrateur), un sélecteur « playlist active » apparaît : chaque téléchargement terminé (Qobuz ou yubal) est ajouté au `.m3u` choisi, créé au besoin depuis la page.

- Fichiers dans `MUSIC_DIR/_Playlists`, chemins **relatifs** (`../Artiste/Album/01.flac`), lisibles par Jellyfin et Navidrome.
- Perso : `alice - Road trip.m3u` (alice et les admins) ; partagée : `Road trip.m3u` (tous). Un `.m3u` déjà présent est traité comme partagé.
- Les nouveaux fichiers sont repérés par date puis filtrés par leurs tags (mutagen) : un autre téléchargement simultané n'est pas ajouté.
- Un titre déjà présent (qobuz-dl l'ignore) n'est pas ajouté : aucun nouveau fichier n'apparaît.


## Synchronisation de playlists

Section « Importer une playlist » : colle un lien de playlist **Qobuz, YouTube Music, Deezer ou Spotify**.

- **Destination** : un nouveau `.m3u` au nom de la playlist, ou les playlists cochées dans « Playlists : … » (m3u existants).
- **Téléchargement unique** ou **Synchroniser** (vérification toutes les 6 h / chaque jour / chaque semaine, modifiable ensuite). On peut arrêter, reprendre ou supprimer une synchro à tout moment ; supprimer ne touche ni aux fichiers audio ni aux `.m3u`.
- Pour chaque titre : déjà dans la bibliothèque (index des tags, mis à jour automatiquement) → sinon Qobuz → sinon YouTube Music (yubal). Les titres introuvables sont listés dans « Détails » et réessayés à chaque synchro.
- **Miroir** (option par synchro) : retire du `.m3u` les titres supprimés de la source, mais uniquement ceux que la synchro y avait ajoutés. Jamais les fichiers audio, jamais tes ajouts manuels.
- Les téléchargements d'une synchro ne remplissent pas l'historique ; le résultat est dans la carte de la synchro.
- Limites : 500 titres par playlist ; Spotify passe par la page d'intégration publique (non officielle, ~100 titres max, peut changer) ; playlists privées non lisibles.
