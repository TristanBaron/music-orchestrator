# Music orchestrator (Jellyfin + qobuz-dl + yubal)

Recherche unifiée Qobuz + YouTube Music. Si un titre/album existe sur Qobuz → qobuz-dl, sinon → yubal.
Quand un téléchargement se termine, un scan Jellyfin est déclenché (regroupé, 20 s après le dernier).

## Installation
1. Dans Jellyfin : Tableau de bord > Clés API > créer une clé. La mettre dans `JELLYFIN_API_KEY`.
2. Éditer `docker-compose.yml` : nom du conteneur qobuz-dl, URL de yubal, URL de Jellyfin.
   Les conteneurs doivent partager un réseau docker (sinon mettre les IP du NAS).
3. `docker compose up -d` puis ouvrir `http://IP_NAS:8099`.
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
Tests, depuis la racine du projet : `pip install -r requirements.txt` puis `python -m pytest tests` (Windows : `py -m pytest tests`).


## Comptes utilisateurs

La page demande toujours une connexion :

- **Avec `JELLYFIN_URL`** : comptes Jellyfin (le mot de passe n'est jamais stocké).
- **Sans `JELLYFIN_URL`** : comptes propres à l'orchestrateur, voir ci-dessous.
- **`AUTH_ENABLED=false`** : pas de connexion, tout visiteur est administrateur. Réseau local uniquement.

### Sans Jellyfin

1. Démarrer le conteneur, puis lire ses journaux : `Aucun compte administrateur. Ouvre la page et crée-le avec ce code : …`. Le code change à chaque démarrage et ne sert qu'une fois.
2. Ouvrir la page et créer le compte administrateur avec ce code. L'historique, les synchros et les playlists créés avant l'activation des comptes lui sont rattachés.
3. Menu du compte > « Utilisateurs » : ajouter des comptes. Le mot de passe est généré et affiché une seule fois ; chacun peut le changer dans « Mot de passe » (10 caractères au minimum).

- Supprimer un compte ne supprime aucun fichier ; ses synchros sont mises en pause et passent à l'administrateur qui l'a supprimé.
- Changer ou réinitialiser un mot de passe déconnecte les autres appareils.
- Mot de passe administrateur perdu, dans le conteneur : `python -m app.accounts NOM` en affiche un nouveau. Sans nom, la commande liste les comptes.
- Les mots de passe sont stockés sous forme d'empreinte (scrypt).
- Ajouter ou retirer `JELLYFIN_URL` plus tard change de type de comptes. Les autres sont gardés mais inactifs, et leurs données ne suivent pas (un administrateur les voit toujours).

### Règles communes


- Comptes Jellyfin : un compte supprimé ou désactivé dans Jellyfin perd l'accès en 5 minutes au plus (`ACCOUNT_CHECK_MINUTES`) ; un droit admin retiré suit le même délai. Il faut `JELLYFIN_API_KEY`. Un changement de mot de passe ne ferme pas les sessions ouvertes, et les synchros déjà actives de ce compte continuent : un admin peut les arrêter.
- **Clé Qobuz personnelle** : « Mon compte Qobuz » (email + token récupéré sur play.qobuz.com). Vérifiée avant enregistrement, chiffrée en base (`SECRET_KEY`).
- **Clé commune** : celle de ton conteneur qobuz-dl. L'admin coche, dans « Utilisateurs », qui peut l'utiliser ; la clé perso a la priorité.
- Sans clé ni autorisation : recherche et téléchargement YouTube Music (yubal) uniquement.
- Bibliothèque commune ; historique par utilisateur (l'admin voit tout). yubal et ses cookies restent globaux.
- Pour que le cookie de session fonctionne dans l'iframe Jellyfin : servir l'orchestrateur en HTTPS sur un sous-domaine du même site, ex. `musique.exemple.fr`.


## Sécurité (accès depuis Internet)

Déjà en place dans l'application : essais de connexion limités (5 par compte et adresse en 5 min ; 20 par adresse et 30 par compte en 15 min), requêtes venant d'un autre site refusées, scripts étrangers bloqués, taille des requêtes limitée, aucune documentation d'API publique. Les échecs de connexion sont écrits dans les journaux du conteneur (`Échec de connexion : compte=… adresse=…`).

À régler :

1. **Nginx Proxy Manager**, hôte de l'orchestrateur : « Block Common Exploits » ; onglet SSL : « Force SSL », « HTTP/2 », « HSTS ». Ne pas remplacer `X-Forwarded-For` : la limite d'essais utilise la dernière adresse, ajoutée par le proxy.
2. **Box** : seul le port 443 (et 80 pour les certificats) est redirigé, vers Nginx Proxy Manager. Jamais 8099, 81 (administration de NPM), 2375, yubal ou TrueNAS.
3. **`FRAME_ANCESTORS`** : adresse publique de Jellyfin (`https://jellyfin.exemple.fr`), plusieurs possibles séparées par des espaces. Aucun autre site ne pourra afficher la page. Une adresse locale utilisée pour ouvrir Jellyfin doit y figurer aussi.
4. **Docker filtré** : `docker-compose.yml` place un filtre (`docker-proxy`) entre l'orchestrateur et Docker. L'orchestrateur n'a plus le socket ; il ne peut que lancer des commandes dans le conteneur qobuz-dl. À adapter : le nom de ce conteneur (dans `QOBUZ_CONTAINER` **et** dans la règle `-allowPOST`) et le groupe du socket (`stat -c %g /var/run/docker.sock`).
5. **Comptes** (Jellyfin ou locaux) : un mot de passe long pour chacun, aucun compte sans mot de passe.

Limite : le filtre réduit les dégâts possibles sans les supprimer. Il ne contrôle pas les options de la commande, dont le mode privilégié : un attaquant qui prendrait le contrôle de l'orchestrateur pourrait encore s'en servir pour atteindre le NAS. Garder les images à jour.


## Playlists (.m3u)

Avec `MUSIC_DIR` (dossier musique monté dans l'orchestrateur), un bouton « Ajouter à une playlist » apparaît sous la recherche : chaque téléchargement terminé (Qobuz ou yubal) est ajouté au `.m3u` choisi, créé au besoin depuis la page. Ce choix est mémorisé et ne concerne pas les imports, qui ont le leur.

- Fichiers dans `MUSIC_DIR/_Playlists`, chemins **relatifs** (`../Artiste/Album/01.flac`), lisibles par Jellyfin et Navidrome.
- Perso : `alice - Road trip.m3u` (alice et les admins) ; partagée : `Road trip.m3u` (tous). Un `.m3u` déjà présent est traité comme partagé.
- Les nouveaux fichiers sont repérés par date puis filtrés par leurs tags (mutagen) : un autre téléchargement simultané n'est pas ajouté.
- Un **titre** déjà dans la bibliothèque est ajouté sans être téléchargé à nouveau : le fichier existant est retrouvé par ses tags, comme pour les synchros. Pour le re-télécharger, décocher les playlists. La première recherche lit les tags de toute la bibliothèque et peut être longue.
- Un **album** déjà présent (qobuz-dl saute ses fichiers) n'est pas ajouté : aucun nouveau fichier n'apparaît.


## Titres déjà téléchargés

Avec `MUSIC_DIR`, l'étiquette « Déjà téléchargé » dépend uniquement des fichiers présents dans ce dossier, reconnus par leurs tags. Il est relu au démarrage, puis toutes les 10 minutes (`LIBRARY_REFRESH_MINUTES`) ; seuls les fichiers nouveaux ou modifiés sont ouverts.

- **Fichier supprimé à la main** : l'étiquette disparaît à la recherche suivante et le titre peut être retéléchargé. Un album incomplet affiche « Partiel · 10/12 titres », et le retélécharger ne reprend que les fichiers manquants.
- **Synchros** : un titre supprimé mais toujours dans la playlist source est retéléchargé au passage suivant. Pour l'éviter, le retirer aussi de la source ou mettre la synchro en pause.
- **`.m3u`** : la ligne d'un fichier supprimé est conservée ; elle refonctionne si le fichier revient au même endroit.
- **Fichier déplacé** : toujours reconnu. Le retélécharger quand même crée un second fichier à l'emplacement d'origine.
- Après un téléchargement sans nouveau fichier, l'historique l'indique (« Déjà dans la bibliothèque » ou « Attention : aucun nouveau fichier trouvé »).
- La musique rangée hors de `MUSIC_DIR` n'a pas d'étiquette. Sans `MUSIC_DIR`, ou pendant la toute première lecture du dossier, l'étiquette vient de Jellyfin et de l'historique, qui se souvient aussi des fichiers supprimés.


## Synchronisation de playlists

Page « Synchronisation » : colle un lien de playlist **Qobuz, YouTube Music, Deezer ou Spotify**.

- **Destination** : un nouveau `.m3u` au nom de la playlist, ou des playlists existantes choisies avec le bouton « Vers : … ».
- **Une seule fois** ou **Garder synchronisée** (vérification toutes les 6 h / chaque jour / chaque semaine, modifiable ensuite). On peut mettre en pause, reprendre ou supprimer une synchro à tout moment ; supprimer ne touche ni aux fichiers audio ni aux `.m3u`.
- Pour chaque titre : déjà dans la bibliothèque (index des tags, mis à jour automatiquement) → sinon Qobuz → sinon YouTube Music (yubal). Les titres introuvables sont listés dans « Voir les problèmes » et réessayés à chaque synchro.
- **Retirer les titres supprimés de la source** (miroir, option par synchro) : retire du `.m3u` les titres supprimés de la source, mais uniquement ceux que la synchro y avait ajoutés. Jamais les fichiers audio, jamais tes ajouts manuels. Si la playlist dépasse la limite de lecture (voir plus bas), rien n'est retiré : un titre non lu n'est pas forcément supprimé.
- **Titres téléchargés** : historique propre aux synchros, en bas de la page, filtrable par playlist (bouton « Historique » de chaque carte). Il est séparé de l'historique des téléchargements manuels, commence avec cette version et survit à la suppression d'une synchro.
- Limites : 500 titres par playlist ; Spotify passe par la page d'intégration publique (non officielle, ~100 titres max, peut changer) ; playlists privées non lisibles.
