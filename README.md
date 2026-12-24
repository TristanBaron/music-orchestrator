# Music orchestrator (Jellyfin + qobuz-dl + yubal)

Recherche unifiée Qobuz + YouTube Music. Si un titre/album existe sur Qobuz → qobuz-dl, sinon → yubal.
Quand un téléchargement se termine, un scan Jellyfin est déclenché (regroupé, 20 s après le dernier).

## Installation
1. Dans Jellyfin : Tableau de bord > Clés API > créer une clé. La mettre dans `JELLYFIN_API_KEY`.
2. Éditer `docker-compose.yml` : nom du conteneur qobuz-dl, URL de yubal, URL de Jellyfin.
   Les conteneurs doivent partager un réseau docker (sinon mettre les IP du NAS).
3. `docker compose up -d --build` puis ouvrir `http://IP_NAS:8099`.
4. Plugin Custom Tabs dans Jellyfin : créer un onglet avec
   ```html
   <iframe src="http://IP_NAS:8099" style="position:absolute;left:0;width:100%;height:calc(100dvh - 100px);border:0"
     onload="const m=[...document.querySelectorAll('.skinHeader,.headerTabs,.MuiAppBar-root')],o=new ResizeObserver(()=>{if(!this.offsetWidth)return;this.style.marginTop=0;const y=this.getBoundingClientRect().top+scrollY,t=Math.max(y,...m.map(e=>e.getBoundingClientRect().bottom));this.style.marginTop=t-y+'px';this.style.height='calc(100dvh - '+t+'px)'});[this,...m].forEach(e=>o.observe(e))"></iframe>
   ```
   L'`onload` place la page juste sous le menu de Jellyfin et l'étend jusqu'en bas de l'écran, sur PC comme sur mobile.
   (si Jellyfin est en HTTPS, l'orchestrateur doit l'être aussi : mixed content bloqué sinon).
5. Les dossiers de sortie de qobuz-dl et yubal doivent être dans une bibliothèque Musique Jellyfin.

## Apparence (thème Jellyfin)

La page reprend les couleurs, l'arrondi et la police du thème Jellyfin, sans réglage : elle lit le **CSS personnalisé** du serveur (Tableau de bord > Général) et mesure les couleurs obtenues. Testé avec Abyss, ElegantFin, Scyfin, un thème clair et Jellyfin sans thème. Changer de thème ou de couleur d'accentuation suffit : la page suit au prochain chargement (5 min de cache au plus).

Limite : un thème ou une couleur choisis **dans le navigateur** (préférences d'affichage, CSS personnalisé local, plugin de couleurs) ne sont pas dans le CSS du serveur. Dans ce cas, utiliser cette version de l'iframe dans l'onglet Custom Tabs ; en plus d'ajuster la hauteur, elle n'envoie à la page que la couleur d'accentuation, qui devient prioritaire :

```html
<iframe src="https://musique.exemple.fr" style="position:absolute;left:0;width:100%;height:calc(100dvh - 100px);border:0"
  onload="const m=[...document.querySelectorAll('.skinHeader,.headerTabs,.MuiAppBar-root')],o=new ResizeObserver(()=>{if(!this.offsetWidth)return;this.style.marginTop=0;const y=this.getBoundingClientRect().top+scrollY,t=Math.max(y,...m.map(e=>e.getBoundingClientRect().bottom));this.style.marginTop=t-y+'px';this.style.height='calc(100dvh - '+t+'px)'});[this,...m].forEach(e=>o.observe(e));const s=getComputedStyle(document.documentElement);const a=['--abyss-accent','--accentColor','--primary-accent-color','--jf-palette-primary-main'].map(v=>s.getPropertyValue(v).trim()).find(Boolean);if(a)this.contentWindow.postMessage({orchAccent:a},'*')"></iframe>
```

La page a deux adresses : `/#recherche` et `/#synchro`. La seconde peut servir à un onglet Custom Tabs séparé.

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

Avec `MUSIC_DIR` (dossier musique monté dans l'orchestrateur), un bouton « Ajouter à une playlist » apparaît sous la recherche : chaque téléchargement terminé (Qobuz ou yubal) est ajouté au `.m3u` choisi, créé au besoin depuis la page. Ce choix est mémorisé et ne concerne pas les imports, qui ont le leur.

- Fichiers dans `MUSIC_DIR/_Playlists`, chemins **relatifs** (`../Artiste/Album/01.flac`), lisibles par Jellyfin et Navidrome.
- Perso : `alice - Road trip.m3u` (alice et les admins) ; partagée : `Road trip.m3u` (tous). Un `.m3u` déjà présent est traité comme partagé.
- Les nouveaux fichiers sont repérés par date puis filtrés par leurs tags (mutagen) : un autre téléchargement simultané n'est pas ajouté.
- Un titre déjà présent (qobuz-dl l'ignore) n'est pas ajouté : aucun nouveau fichier n'apparaît.


## Synchronisation de playlists

Page « Synchronisation » : colle un lien de playlist **Qobuz, YouTube Music, Deezer ou Spotify**.

- **Destination** : un nouveau `.m3u` au nom de la playlist, ou des playlists existantes choisies avec le bouton « Vers : … ».
- **Une seule fois** ou **Garder synchronisée** (vérification toutes les 6 h / chaque jour / chaque semaine, modifiable ensuite). On peut mettre en pause, reprendre ou supprimer une synchro à tout moment ; supprimer ne touche ni aux fichiers audio ni aux `.m3u`.
- Pour chaque titre : déjà dans la bibliothèque (index des tags, mis à jour automatiquement) → sinon Qobuz → sinon YouTube Music (yubal). Les titres introuvables sont listés dans « Voir les problèmes » et réessayés à chaque synchro.
- **Retirer les titres supprimés de la source** (miroir, option par synchro) : retire du `.m3u` les titres supprimés de la source, mais uniquement ceux que la synchro y avait ajoutés. Jamais les fichiers audio, jamais tes ajouts manuels.
- **Titres téléchargés** : historique propre aux synchros, en bas de la page, filtrable par playlist (bouton « Historique » de chaque carte). Il est séparé de l'historique des téléchargements manuels, commence avec cette version et survit à la suppression d'une synchro.
- Limites : 500 titres par playlist ; Spotify passe par la page d'intégration publique (non officielle, ~100 titres max, peut changer) ; playlists privées non lisibles.
