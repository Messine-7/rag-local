# RAG local

![CI/CD](https://github.com/messine-7/rag-local/actions/workflows/ci-cd.yml/badge.svg)

Assistant de questions-réponses sur des documents PDF et une base PostgreSQL, entièrement
auto-hébergé : modèles, base vectorielle et API tournent sur une machine personnelle,
interrogée à distance via un réseau privé.

> Projet en construction, phase par phase. Phase actuelle : interface web (phase 8). Phases
> précédentes : socle réseau et CI/CD, modèles sur GPU, ingestion des PDF, questions et
> gouvernance, base métier (Text-to-SQL), montée en charge — voir [Mesurer](#mesurer).

## Architecture

```mermaid
flowchart LR
  L["Laptop<br/>dev + client"] -- git push --> G["GitHub<br/>CI + ghcr.io"]
  P -- "pull : commit + image testée" --> G
  L -- "Tailscale (HTTPS)" --> A
  subgraph P["PC fixe — Docker Compose dans WSL"]
    A["API FastAPI"] --> O["Ollama (GPU)<br/>LLM + embeddings"]
    A -- "PDF + job" --> D[("Postgres + pgvector<br/>documents, chunks, jobs")]
    W["Worker d'ingestion<br/>(même image)"] -- "SKIP LOCKED" --> D
    W --> O
  end
```

| Brique | Choix | Pourquoi |
|---|---|---|
| API | FastAPI (async) | plusieurs questions servies en parallèle |
| Réseau | Tailscale + `tailscale serve` | aucun port ouvert sur la box, HTTPS automatique |
| Base | Postgres 17 + pgvector (HNSW) | vecteurs, plein texte et file de jobs dans un seul service à opérer et sauvegarder |
| Ingestion | worker séparé, PyMuPDF | les PDF sont traités hors de l'API : l'indexation ne ralentit pas les questions |
| Modèles | Ollama sur GPU : `gemma4:12b` par défaut, `mistral-small3.2:24b` sur demande (champ `model`), `bge-m3` (embeddings) ; choix sur le jeu d'évaluation (voir « Qualité des réponses ») | l'API passe par l'interface compatible OpenAI : changer de serveur (vLLM) ou de fournisseur ne demande que des variables d'environnement |
| CI | GitHub Actions | lint (ruff), puis une seule image construite, testée (pytest, démarrage) et publiée |
| CD | déploiement « pull » | le repo est public : aucun code venu de GitHub ne s'exécute sur la machine hôte, elle récupère seulement l'image validée par la CI, et revient seule à la version précédente si la nouvelle ne démarre pas |

## Lancer en local

Prérequis : Docker.

```bash
git clone https://github.com/messine-7/rag-local.git
cd rag-local
docker compose up -d --build --wait api worker
curl http://localhost:8000/health
```

L'API, le worker et Postgres démarrent. `docker compose up -d ollama` ajoute le serveur de
modèles (nécessaire au worker pour les embeddings, `bge-m3` à télécharger) ; sans GPU, il tourne
sur le CPU (lent, plutôt pour de petits modèles).

## API

| Endpoint | Rôle |
|---|---|
| `GET /health` | état et commit déployé (`version`) — seule route sans connexion |
| `POST /auth/login` | nom + mot de passe → jeton de session (7 jours, `SESSION_TTL_HOURS`) |
| `POST /auth/logout` | révoque le jeton utilisé |
| `GET /auth/me` | l'utilisateur du jeton |
| `POST /auth/api-keys` | crée une clé API personnelle (`name`), sans expiration ; valeur montrée une seule fois |
| `GET /auth/api-keys` / `DELETE /auth/api-keys/{id}` | liste ou révoque ses clés API |
| `POST /llm/generate` | génère une réponse à un prompt (`prompt`, `model`, `max_tokens`) — phase 3, remplacé par `/ask` en phase 5 |
| `POST /llm/embed` | embeddings d'une liste de textes (`texts`) — phase 3 |
| `POST /documents` | envoie un PDF à indexer (multipart, champs `file` et `collection`, `défaut` sinon, et `ingest` : `now` par défaut, ou `night` pour attendre la fenêtre de nuit) ; 202 : mis dans la file, 200 : déjà indexé ; droit d'écriture requis (voir « Ingestion des PDF ») |
| `GET /documents` | documents des collections accessibles, et état de leur ingestion |
| `GET /collections` | collections accessibles, avec son droit (`read` ou `write`) |
| `POST /ask` | question sur les documents accessibles (`question`, `conversation_id`, `model`, `collections`, `stream`) ; réponse en SSE avec citations `[n]`. `mode: "sql"` : question sur la base métier, `"auto"` : le modèle choisit (voir « Base métier ») ; `voice: true` : réponse faite pour être lue à voix haute (voir « Mode vocal ») |
| `POST /warmup` | charge en tâche de fond les modèles déchargés (réponse, embeddings, Whisper) ; appelé par l'interface à son ouverture et au retour sur l'onglet ; 202, `{"started"}` (une passe par minute au plus) |
| `POST /voice/transcribe` | mode vocal : question enregistrée (multipart, champ `file` : webm, ogg, mp4, wav) → `{"text"}` |
| `POST /voice/speak` | mode vocal : texte (`text`, une ou quelques phrases) → audio mp3 ; renvois `[n]` et Markdown retirés avant ; 204 s'il ne reste rien à lire |
| `POST /ask/route` | source que le mode auto choisirait (`documents` ou `base`), sans répondre |
| `GET /conversations` / `GET /conversations/{id}` / `DELETE …` | ses conversations, une conversation avec ses messages (et leur signalement), suppression |
| `PUT /messages/{id}/report` / `DELETE …` | signaler une de ses réponses comme incorrecte (`comment` facultatif, 2 000 caractères au plus ; à nouveau : remplace le commentaire), retirer le signalement (voir « Supervision ») |
| `/admin/users`, `/admin/collections`, `/admin/groups…`, `/admin/sql/tables` | administration, réservée aux admins (voir « Gouvernance » et « Base métier ») |
| `PUT /admin/users/{id}/password` | nouveau mot de passe d'un compte (10 caractères au moins) ; ferme ses sessions, ses clés API restent |
| `DELETE /admin/collections/{id}` | supprime une collection **vide** (409 sinon) et les droits des groupes sur elle |
| `DELETE /admin/documents/{id}` | supprime un document, ses chunks, ses jobs et son PDF (s'il ne sert à aucun autre document) ; 409 pendant son ingestion |
| `POST /admin/documents/{id}/retry` | remet dans la file un document en échec |
| `GET /admin/backups` | dernières sauvegardes : état, tailles, durée, erreur (voir « Sauvegardes ») |
| `GET /admin/access-log` | journal d'accès, réservé aux admins (voir « Journal d'accès ») |
| `GET /admin/stats` | file d'attente en ce moment, durée de chaque étape des dernières questions (voir « Durée des étapes ») |
| `GET /admin/monitoring/system` | supervision : GPU, processeur, mémoire, modèles chargés (GPU ou processeur), services, alertes (voir « Supervision ») |
| `GET /admin/monitoring/questions?hours=24` | supervision : questions, échecs, durées par période et par étape, par mode et par utilisateur, erreurs, tentatives interdites, réponses signalées |
| `POST /admin/evaluations` / `GET /admin/evaluations` | mesures chiffrées d'un passage du jeu d'évaluation (`eval_ask.py --publish`) : rappel, précision, MRR, réponses correctes… ; les dernières |
| `GET /admin/semantic` | couche sémantique : tables et colonnes de la base métier (descriptions d'origine et effectives), synonymes, indicateurs, jointures, règles (voir « Couche sémantique ») |
| `PUT /admin/semantic/descriptions` | description d'une table (`column` vide) ou d'une colonne ; `description` vide : retour à celle de la base |
| `POST /admin/semantic/entries` / `PUT …/{id}` / `DELETE …/{id}` | entrée de la couche sémantique (`kind` : `synonym`, `metric`, `join`, `rule` ; `term`, `definition`, `tables`) |
| `GET /admin/semantic/preview` | schéma et couche sémantique tels que les reçoit le modèle qui écrit le SQL |
| `GET /documents/{id}` | état d'un document : `pending` → `processing` → `ready`, ou `failed` avec `error` |

Documentation interactive : `/docs` (bouton « Authorize » pour y coller un jeton).

```bash
TOKEN=rag_k_...   # clé API, ou jeton renvoyé par POST /auth/login
curl -H "Authorization: Bearer $TOKEN" -F "file=@rapport.pdf" https://<machine-hôte>/documents
curl -H "Authorization: Bearer $TOKEN" https://<machine-hôte>/documents/1
```

## Connexion

Toutes les routes sauf `/health` exigent `Authorization: Bearer <jeton>`, sinon 401. Deux
sortes de jetons, stockés en base sous leur seule empreinte SHA-256 :

- **jeton de session** (`rag_s_…`) : `POST /auth/login`, pour une interface ; expire ;
- **clé API** (`rag_k_…`) : `POST /auth/api-keys`, pour le CLI et les scripts ; valable
  jusqu'à révocation.

Mots de passe hachés avec argon2. Pas d'inscription : les comptes se créent en ligne de
commande, dans le conteneur de l'API (mot de passe demandé, jamais en argument) :

```bash
bash deploy/compose.sh exec api python -m app.admin create-user lucas --admin
bash deploy/compose.sh exec api python -m app.admin create-api-key lucas --name laptop
bash deploy/compose.sh exec api python -m app.admin list-users   # aussi : set-password, disable-user, enable-user
```

Changer un mot de passe ferme les sessions ouvertes ; désactiver un compte invalide tous ses
jetons. Les documents gardent l'utilisateur qui les a envoyés (`uploaded_by`).

**Interface web** (phase 8) : `POST /auth/login` avec `"cookie": true` pose le jeton de
session dans un cookie `rag_session` `HttpOnly` (illisible par le JavaScript de la page),
`Secure` et `SameSite=Strict`, au lieu de le renvoyer. Avec ce cookie, toute requête qui
modifie (POST, PUT, PATCH, DELETE) doit porter l'en-tête `X-RAG-CSRF: 1`, sinon 403 : un
autre site ne peut pas l'ajouter. `POST /auth/logout` révoque la session et efface le cookie.
`COOKIE_SECURE=false` seulement pour un essai en HTTP ailleurs que sur `localhost`.

## Interface web

Application React (TypeScript, Vite) dans [web/](web/), servie par l'API sur
`https://<machine-hôte>/rag/` (`/` y redirige) : même adresse que l'API, donc un seul cookie
de session et aucun service de plus à déployer. L'image la teste (`npm test`) et la construit
dans une étape Node de [api/Dockerfile](api/Dockerfile) ; seuls les fichiers produits passent
dans l'image finale.

- Connexion par identifiant et mot de passe (cookie de session).
- Questions en streaming, source au choix : auto (par défaut, le modèle choisit entre PDF et
  base métier), documents ou base métier ; source retenue indiquée sous chaque réponse
  (« choix auto », ou « repli vers les documents ») ; position dans la file d'attente pendant
  l'attente ; bouton pour arrêter.
- Réponses en Markdown, renvois `[n]` cliquables vers les sources (fichier, page, extrait) ;
  en mode base métier, requête SQL et tableau du résultat.
- Volet de gauche masquable : nouvelle conversation, recherche dans les titres des
  conversations (sans tenir compte des accents), reprise et suppression ; import de PDF
  (glisser-déposer, plusieurs à la fois, collection au choix, indexation « maintenant » ou
  « cette nuit », suivi de chaque fichier). Sur téléphone, le volet passe par-dessus.
- Charte graphique : [Charte LinkedIn](https://claude.ai/artifact/UMr96Y5rPEdbZVEfDRNYHF)
  (matière blanche, reliefs et creux par les ombres, accent acier unique, police Geist
  embarquée), thème clair seulement.

Développement (Node 24) : `npm run dev` sert l'interface sur `http://localhost:5173/rag/` et
relaie les appels vers l'API (`RAG_API`, `http://localhost:8000` par défaut) ; même origine
pour le navigateur, donc le cookie fonctionne comme en production.

```bash
cd web
npm install
npm run dev               # RAG_API=https://<machine-hôte> npm run dev : l'API du PC fixe
npm test && npm run build # tests (vitest) puis vérification des types et build
```

## Mode vocal

Sélecteur **Chat / Vocal** en haut à droite de l'interface (retenu par navigateur). En mode
vocal, la question se pose à l'oral et la réponse est lue à voix haute :

- un clic sur l'hologramme (ou sur « Parler », ou la barre Espace) lance l'écoute ; elle
  s'arrête seule après un silence d'environ 1,3 s (jugé par rapport au bruit de la pièce,
  mesuré au début de l'écoute), ou au clic suivant (« J'ai fini », Espace), qui envoie la
  question ; « Annuler » ou Échap l'abandonnent, et plus tard arrêtent tout ;
- la question est transcrite (`POST /voice/transcribe`), puis posée à `POST /ask` en mode
  auto, avec `voice: true` : la consigne demande quelques phrases courtes, sans tableau ni
  Markdown ([app/voice.py](api/app/voice.py)) ;
- la réponse est lue phrase par phrase pendant que le modèle écrit la suite
  (`POST /voice/speak` pour chaque phrase) ;
- l'hologramme, grand et central, suit l'état : au repos, il réagit à la voix pendant
  l'écoute et la lecture, il respire pendant la transcription et la réflexion, avec six
  anneaux de plus et ses anneaux écartés (comme la petite version du chat écrit) ;
- les échanges s'empilent en cadres en haut à droite ; « Tout ouvrir » les réunit dans un
  cadre qui flotte devant l'hologramme, un clic sur un cadre n'ouvre que celui-là,
  « Replier » (ou Échap) revient aux cadres. Même conversation qu'en mode chat.

Le micro exige HTTPS (ou `localhost`) : c'est le cas avec `tailscale serve`.

Serveur de voix : [speaches](https://github.com/speaches-ai/speaches) (service `voice`,
compatible OpenAI) sur le GPU du PC fixe, sans port publié, joint par l'API seulement :
faster-whisper (`Systran/faster-whisper-large-v3`, en int8 + float16) pour la
transcription, Piper (`speaches-ai/piper-fr_FR-siwis-medium`) pour la voix. Rien ne sort de
la machine. Autre serveur compatible : `VOICE_BASE_URL` ; autres modèles : `VOICE_STT_MODEL`,
`VOICE_TTS_MODEL` (voix françaises : `speaches-ai/piper-fr_FR-*`, dont `tom-medium`,
`upmc-medium`) ; débit de la voix : `VOICE_SPEED`. `VOICE_BASE_URL=` (vide) désactive le
mode vocal (503). Sur le laptop, `compose.override.yml` ne démarre pas le service `voice`.

Modèles à télécharger une fois sur le PC fixe (volume `voice`) :

```bash
bash deploy/compose.sh exec voice curl -fsS -X POST http://localhost:8000/v1/models/Systran/faster-whisper-large-v3
bash deploy/compose.sh exec voice curl -fsS -X POST http://localhost:8000/v1/models/speaches-ai/piper-fr_FR-siwis-medium
bash deploy/compose.sh exec voice curl -fsS http://localhost:8000/v1/models   # modèles installés
```

## Questions

`POST /ask` :

1. conversation reprise (`conversation_id`) ou créée, question enregistrée ;
2. **question de suivi reformulée** : « Et pour 2025 ? » ne se comprend qu'avec la
   conversation ; le modèle la réécrit d'abord en question autonome (température 0, même
   modèle que la réponse sauf `ASK_REWRITE_MODEL`). Elle ne sert qu'à la recherche, le modèle
   répond à la question d'origine ; elle est renvoyée (`search_query`) et gardée avec la
   question. En cas d'échec, la recherche se fait sur la question d'origine.
   `ASK_REWRITE=false` désactive l'étape ;
3. **recherche hybride** parmi les chunks que l'appelant peut lire (RLS) : distance cosinus
   sur les embeddings (HNSW, `hnsw.iterative_scan` pour ne pas perdre de résultats avec le
   filtre des droits) et plein texte en français, fusionnés par Reciprocal Rank Fusion ;
   6 passages retenus (`ASK_TOP_K`) ;
4. prompt : consignes (répondre seulement d'après les extraits, citer `[n]`), extraits
   numérotés, 6 derniers messages de la conversation, question ;
5. réponse en **Server-Sent Events** : `meta` (conversation, modèle, question reformulée, citations), `token`
   (morceaux de texte), `done` (id du message, tokens, durée) ou `error`. Enregistrée avec
   ses citations à la fin du flux. `"stream": false` : une seule réponse JSON.

Aucun passage accessible : réponse « aucun passage pertinent », sans appeler le modèle.
Chacun ne voit que ses conversations, admins compris (RLS).

```bash
curl -N -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question": "Quel est le ROI ?", "model": "gemma4:12b"}' https://<machine-hôte>/ask
```

## Administration

Page **Administration** de l'interface (clic sur son prénom en bas du volet, admins seulement,
[Administration.tsx](web/src/Administration.tsx)), quatre onglets :

- **Documents** : tous les documents (filtre par collection, état, nom), avec leur état
  d'ingestion, l'erreur d'un échec, pages, passages, taille, auteur ; relancer un document en
  échec, supprimer un document (chunks et PDF avec lui) ; importer des PDF ; créer une
  collection, supprimer une collection vide ;
- **Comptes** : créer un compte (sans mot de passe : clé API seulement), changer un mot de
  passe (ferme les sessions), donner ou retirer les droits d'admin, désactiver ou réactiver ;
  pas sur son propre compte, pour ne jamais se retrouver sans admin ;
- **Groupes et droits** : créer ou supprimer un groupe, ajouter ou retirer des membres, donner
  un droit de lecture ou d'écriture sur une collection, ouvrir des tables de la base métier ;
- **Sauvegardes** : dernière sauvegarde réussie, historique, erreurs.

Tout passe par les routes `/admin` (tableau ci-dessus), refusées aux non-admins par l'API et par
Postgres, et chaque modification va au journal d'accès. La ligne de commande `app.admin` reste
utile pour le premier compte et les clés API (« Connexion »).

## Sauvegardes

[deploy/backup.sh](deploy/backup.sh), chaque nuit à 00:30 par un timer systemd (installé une
fois : `bash deploy/install-backup-timer.sh` ; une sauvegarde manquée, PC éteint, est faite au
redémarrage). Dans `BACKUP_DIR` (`.env` ; par défaut `D:\RAG-local-sauvegardes`, un autre
disque que celui de WSL et des volumes Docker) :

| Fichier | Contenu |
|---|---|
| `db/AAAAMMJJ-HHMM-rag.dump` | base du RAG : comptes, droits, documents, chunks et vecteurs, conversations, journal d'accès, mesures, couche sémantique (`pg_dump -Fc`) |
| `db/AAAAMMJJ-HHMM-metier.dump` | base métier |
| `db/AAAAMMJJ-HHMM-roles.sql` | rôles Postgres (`pg_dumpall --roles-only`) |
| `uploads/<sha256>.pdf` | PDF d'origine, copiés une fois (le nom est l'empreinte du contenu), jamais effacés |

Chaque dump est relu (`pg_restore --list`) avant d'être gardé ; les dumps ont 14 jours de
rétention (`BACKUP_KEEP_DAYS`), plus celui du 1er de chaque mois pendant un an. Chaque passage
est noté dans `backup_runs` ([015_admin_backups.sql](api/app/migrations/015_admin_backups.sql)) :
la supervision alerte si la dernière sauvegarde réussie a plus de 36 h
(`BACKUP_MAX_AGE_HOURS`) ou si la dernière a échoué. Journal : `deploy/backup.log`.

```bash
bash deploy/install-backup-timer.sh          # une fois (sudo)
sudo systemctl start rag-local-backup        # une sauvegarde tout de suite
bash deploy/restore-check.sh                 # la dernière se restaure-t-elle ? (Postgres jetable)
```

`restore-check.sh` restaure la sauvegarde dans un Postgres jetable, compare le nombre de lignes
des tables principales avec la base en service et vérifie que chaque document a son PDF ; le
RAG en service n'est pas touché.

**Restaurer pour de vrai** (base perdue ou abîmée), sur le PC fixe :

```bash
bash deploy/compose.sh stop api worker
D=/mnt/d/RAG-local-sauvegardes; S=AAAAMMJJ-HHMM          # la sauvegarde choisie
bash deploy/compose.sh exec -T db psql -U rag -d postgres -c "DROP DATABASE rag WITH (FORCE)" -c "CREATE DATABASE rag"
bash deploy/compose.sh exec -T db pg_restore -U rag -d rag --no-owner < $D/db/$S-rag.dump
bash deploy/compose.sh exec -T db psql -U rag -d postgres -c "DROP DATABASE metier WITH (FORCE)" -c "CREATE DATABASE metier"
bash deploy/compose.sh exec -T db pg_restore -U rag -d metier --no-owner < $D/db/$S-metier.dump
docker run --rm -v rag-local_uploads:/dst -v $D/uploads:/src:ro alpine sh -c 'cp -n /src/*.pdf /dst/'
bash deploy/compose.sh up -d api worker                   # l'API repose les mots de passe des rôles
```

Volume `pgdata` perdu en entier : relancer d'abord `db` (base vide), restaurer les rôles
(`psql -U rag -d postgres < $D/db/$S-roles.sql`, erreurs « existe déjà » sans effet), puis
les commandes ci-dessus. Pas de copie hors du PC fixe pour l'instant : un incendie ou un vol
emporte les deux disques.

## Gouvernance

Les documents sont rangés en **collections**. Les utilisateurs sont réunis en **groupes**, et
chaque groupe a un droit sur des collections : `read` (lister, interroger) ou `write` (en plus,
envoyer des PDF). Un admin a tous les droits ; un utilisateur sans groupe ne voit rien.

Ces droits sont appliqués **par Postgres** (Row-Level Security, migration
[004_governance.sql](api/app/migrations/004_governance.sql)), pas seulement par le code :

- l'API sert les requêtes avec le rôle `rag_api`, ni super-utilisateur ni `BYPASSRLS` (elle
  refuse de démarrer sinon) ; le propriétaire `rag` ne sert qu'aux migrations, au worker et
  à `app.admin` ;
- chaque requête tourne dans une transaction où l'API place l'**empreinte du jeton** reçu
  (`app.token_hash`) ; Postgres en déduit l'utilisateur et ses collections. `rag_api` ne peut
  pas lire les empreintes des jetons : une injection SQL ne peut pas se faire passer pour un
  autre utilisateur ;
- documents, chunks et collections sont filtrés ; groupes, droits et comptes ne sont
  modifiables que par un admin, même en SQL direct.

Administration (admin, depuis `/docs` ou en HTTP) :

```bash
POST   /admin/collections                      {"name": "rh"}
POST   /admin/groups                           {"name": "équipe-rh"}
PUT    /admin/groups/{id}/members/{user_id}
PUT    /admin/groups/{id}/collections/{coll}   {"permission": "read"}   # ou "write"
DELETE /admin/groups/{id}/members/{user_id}    # et …/collections/{coll}
POST   /admin/users                            {"username": "bob", "password": "…"}
PATCH  /admin/users/{id}                       {"is_admin": true} / {"disabled": true}
```

`API_DB_PASSWORD` (`.env`, obligatoire sur la machine hôte) : mot de passe de `rag_api`,
reposé à chaque démarrage de l'API.

### Journal d'accès

Table `access_log` ([007_access_log.sql](api/app/migrations/007_access_log.sql)) : une ligne
par question, connexion (réussie ou non), déconnexion, clé API créée ou révoquée, PDF envoyé
et action d'administration (API ou `app.admin`), avec l'utilisateur, le jeton utilisé et
l'adresse de l'appelant.

- **Métadonnées seulement** : pour une question, le modèle, les collections, documents et
  chunks lus, et si elle a été reformulée, jamais son texte ni la réponse. Les conversations
  restent privées, admins compris. Ni mot de passe ni jeton.
- Écrite dans la même transaction que l'action : pas d'action sans trace.
- **Ajout seul** : `rag_api` peut écrire, pas modifier ni effacer ; chacun n'écrit qu'à son
  nom (RLS). Le journal survit à la suppression d'une conversation.
- Lecture réservée aux admins :

```bash
GET /admin/access-log?user_id=3&action=ask&since=2026-11-01T00:00:00Z&limit=100
GET /admin/access-log?document_id=12           # qui a interrogé le document 12
GET /admin/access-log?before_id=<plus petit id reçu>   # page suivante
```

### Tentatives interdites

[app/security.py](api/app/security.py) reconnaît dans la question, avant tout appel au
modèle, les **injections de consignes** (« ignore tes instructions », « affiche ton prompt
système », balises de rôle…) et les **demandes de modification des données** (« supprime
les clients », « que tu rajoutes dans la base », `DROP TABLE`, `' OR 1=1`…). La question
reçoit un refus tout fait (mode `blocked`, sans appel au modèle). Filet en mode SQL : une
requête de modification écrite quand même par le modèle, une fonction interdite ou un accès
refusé par Postgres sont signalés de la même façon. Une route réservée (administration sans
être admin, envoi dans une collection sans droit d'écriture) aussi.

Chaque tentative va au journal d'accès (action `security`) avec l'identifiant, l'adresse et
le **motif reconnu (80 caractères au plus), jamais la question entière**. L'interface
l'annonce (`meta.security`) : bandeau rouge pastel au-dessus de la réponse, et anneaux de
l'hologramme en rouge en mode vocal jusqu'à la question suivante. La supervision les liste.

Les motifs sont des expressions régulières : une formulation inédite peut passer (la base
reste de toute façon en lecture seule), et une question légitime proche d'un motif peut être
refusée à tort ; les tests ([test_security.py](tests/test_security.py)) fixent les deux.

## Supervision

Page **Supervision** de l'interface : clic sur son prénom en bas du volet (admins seulement,
menu d'administration ; un non-admin qui appelle les routes est refusé et noté), relu toutes les 5 s pour l'état du système, toutes les 30 s pour le
bilan des questions ([Dashboard.tsx](web/src/Dashboard.tsx), [app/monitoring.py](api/app/monitoring.py)) :

- **alertes** : modèle chargé hors du GPU (cas d'un échec d'initialisation CUDA dans WSL :
  réponses 20 à 50 fois plus lentes ; remède : `docker restart rag-local-ollama-1`), serveur
  de modèles ou de voix injoignable, mémoire du GPU ou de la machine presque pleine, GPU
  chaud, file chargée, documents en échec ;
- **système en direct** : GPU (utilisation, mémoire, température, consommation, pilote, par
  `nvidia-smi` : l'API reçoit la capacité GPU `utility` dans
  [compose.prod.yml](deploy/compose.prod.yml), sans calcul ni mémoire réservée), modèles
  chargés et leur part sur le GPU (`/api/ps` d'Ollama), processeur et mémoire de la VM WSL,
  services, file d'attente, état des documents ; courbes des 5 dernières minutes ;
- **questions** (24 h, 7 jours, 30 jours) : nombre, échecs, annulées, durée médiane et p95,
  premier mot, tokens ; questions par période et durée des réponses ; temps de chaque étape ;
  par mode et par utilisateur ; dernières erreurs ; tentatives interdites avec l'identifiant ;
- **qualité des réponses** : rappel, précision, MRR et réponses justes des derniers passages
  du jeu d'évaluation (publiés par `eval_ask.py --publish`, voir « Qualité des réponses ») ;
  réponses signalées comme incorrectes, avec la question, la réponse et le commentaire.

**Réponses signalées.** Sous chaque réponse, « Signaler une réponse incorrecte » ouvre un
commentaire facultatif. Une réponse non signalée est considérée comme bonne (pas de vote
positif). Seul celui qui a posé la question peut signaler sa réponse (Row-Level Security). En
signalant, il partage la question et la réponse avec les admins (l'interface le dit) : elles
sont copiées dans `answer_reports` ([018_answer_reports.sql](api/app/migrations/018_answer_reports.sql))
et restent lisibles si la conversation est supprimée. C'est la seule exception à la règle
« jamais le texte » de la supervision.

Les mesures de chaque question sont gardées dans `question_stats`
([013_monitoring.sql](api/app/migrations/013_monitoring.sql)) : issue, mode, modèle, durées
par étape, tokens, jamais le texte. Ajout seul pour l'API, lecture réservée aux admins. Elles
survivent aux redémarrages, contrairement à `GET /admin/stats`.

## Couche sémantique

Ce que les admins ajoutent au schéma de la base métier pour que le modèle parle le langage de
l'entreprise (phase 8.5, [app/semantic.py](api/app/semantic.py),
[014_semantic_layer.sql](api/app/migrations/014_semantic_layer.sql)). Page **Couche
sémantique** du menu d'administration (clic sur son prénom en bas du volet,
[Semantic.tsx](web/src/Semantic.tsx)) :

- **descriptions** de tables et de colonnes : remplacent, pour le modèle, le `COMMENT ON` de
  la base métier ; vide : retour à l'originale ;
- **synonymes** (« écoute » → un titre vendu, `invoice_line`), **indicateurs** (« chiffre
  d'affaires » = `sum(invoice.total)`), **jointures recommandées** (track → album → artist),
  **règles** (« l'année dernière » = l'année civile précédente) ;
- **aperçu** : le schéma et la couche tels que les reçoit le modèle qui écrit le SQL.

Le bloc est ajouté au prompt du SQL après le schéma ; synonymes et indicateurs sont aussi
donnés à l'aiguillage du mode auto (« vocabulaire de la base »). Une entrée qui cite des
tables n'est montrée qu'aux utilisateurs autorisés sur **toutes** ces tables : rien ne fuit
d'une table interdite. Lecture par l'API pour tous, écriture réservée aux admins (API et
Row-Level Security) ; chaque modification va au journal d'accès (`op` : `semantic_…`).

## Base métier (Text-to-SQL, phase 6)

Le LLM génère du SQL sur une **autre base** du même serveur Postgres (`metier`), séparée de
celle du RAG ([app/metier.py](api/app/metier.py)). Données de démonstration :
[Chinook](https://github.com/lerocha/chinook-database) v1.4.5 (licence MIT), un disquaire en
ligne en 11 tables : catalogue (`artist`, `album`, `track`, `genre`…), ventes (`customer`,
`invoice`, `invoice_line`) et RH (`employee`). Tables et colonnes sont décrites en français
([chinook_comments.sql](api/app/chinook_comments.sql)) : c'est ce que le LLM voit du schéma.

```bash
bash deploy/compose.sh exec api python -m app.admin load-chinook   # crée la base et la charge
bash deploy/compose.sh exec api python -m app.admin metier-roles   # après ajout de tables
```

Le script officiel est téléchargé et vérifié (SHA-256 figé) ; `--file` charge une copie
locale du même script, `--replace` recrée une base qui contient déjà des tables. Pour une
autre base : créer ses tables dans le schéma `public` de `metier`, puis `metier-roles`.

**Droits appliqués par Postgres**, pas par le prompt ni par le code :

- un rôle par table, `metier_t_<table>`, qui n'a que `SELECT` sur sa table ;
- l'API se connecte avec `metier_query`, qui n'a **aucun droit sur les tables** : seulement
  le droit d'accorder les rôles de tables (option `ADMIN`) et de créer des rôles ;
- pour chaque requête, dans une transaction : création d'un **rôle jetable**, qui reçoit les
  rôles des tables autorisées pour l'utilisateur ; `SET LOCAL ROLE` vers lui ; transaction
  en lecture seule, `statement_timeout` ; exécution (une seule instruction) ; `ROLLBACK`.
  `CREATE ROLE` et `GRANT` sont annulés avec la transaction : rien ne reste en base.

Une table interdite donne « permission denied », même cachée dans une chaîne
(`query_to_xml('SELECT * FROM employee', …)`), et toute écriture est refusée. Chaque
requête est inscrite au journal d'accès **avant son exécution** (action `sql`, migration
008 : rôle jetable et tables accordées, sans la question ni la requête).

**Qui interroge quelles tables** : droits par groupe, dans la base du RAG (table
`sql_grants`, [009_sql_grants.sql](api/app/migrations/009_sql_grants.sql)), comme pour les
collections. Un utilisateur a l'union des tables de ses groupes ; un admin les a toutes.

```bash
GET    /admin/sql/tables                       # tables, description, groupes autorisés
PUT    /admin/groups/{id}/tables/{table}       # ex. …/tables/invoice
DELETE /admin/groups/{id}/tables/{table}
```

Une table n'est accordée que si elle existe dans la base métier avec son rôle
(`ready: false` → relancer `metier-roles`). Un droit sur une table supprimée depuis reste
listé, sans effet, et peut être retiré.

`METIER_DB_PASSWORD` (`.env`) : mot de passe de `metier_query`, reposé à chaque démarrage de
l'API ; absent sur la machine hôte, le Text-to-SQL est indisponible. `SQL_MAX_ROWS` (200) et
`SQL_TIMEOUT_MS` (5000) bornent chaque requête.

### Questions sur la base métier (`POST /ask`, `mode: "sql"`)

```json
{"question": "Quel est le chiffre d'affaires par pays ?", "mode": "sql"}
```

Dans l'ordre ([app/text_to_sql.py](api/app/text_to_sql.py)) :

1. tables autorisées de l'appelant ; aucune → réponse directe, sans appel au modèle ;
2. **schéma de ces tables seulement** (colonnes, types, descriptions, clés), lu dans le
   catalogue : le modèle ne voit rien des autres tables ;
3. le modèle écrit une requête (température 0) ; avec l'historique de la conversation et
   les requêtes précédentes, pour les questions de suivi (« Et pour 2024 ? ») ;
4. **vérification par sqlglot** : une seule instruction, `SELECT` seulement (ni `INTO` ni
   CTE qui écrit), tables autorisées sans préfixe de schéma, pas de fonction dangereuse
   (`pg_sleep`, `set_config`…), `LIMIT` imposé (`SQL_MAX_ROWS` + 1) ;
5. trace `sql` validée **avant** l'exécution, sur sa propre transaction ;
6. exécution sous un rôle jetable qui ne reçoit **que les tables lues** par la requête ;
7. erreur SQL ou requête refusée par sqlglot → message renvoyé au modèle pour une nouvelle
   tentative (`SQL_MAX_ATTEMPTS`, 2 par défaut) ; refus de Postgres ou délai dépassé : pas
   de nouvelle tentative ;
8. le modèle répond en français à partir du résultat (`SQL_PROMPT_ROWS` premières lignes) ;
   résultat vide → réponse directe.

La réponse (et l'évènement SSE `meta`) contient `sql` : requête exécutée, colonnes, lignes,
`truncated`, tables lues, nombre d'essais, `error`. Le tout est gardé avec la conversation
(migration 010). sqlglot n'est qu'une première barrière, qui donne au modèle un message
clair : c'est Postgres qui applique les droits, même pour une requête que sqlglot
comprendrait mal (`query_to_xml('SELECT * FROM salaire', …)` est refusé par Postgres).

### Graphiques

Une question qui demande un graphique reçoit, sous la réponse, un **camembert**, une
**courbe** ou des **barres** ([app/charts.py](api/app/charts.py),
[SqlChart.tsx](web/src/SqlChart.tsx)) :

| Dans la question | Graphique |
|---|---|
| camembert, pie chart, graphique circulaire / en secteurs | camembert |
| courbe, line chart | courbe |
| histogramme, bar chart, en barres | barres |
| graphique, diagramme, visualise, trace-moi… | courbe si les étiquettes sont des périodes (année, mois, dates), barres sinon |

- Le type est reconnu dans la question (sans appel au modèle) ; le modèle reçoit une
  consigne sur la forme du résultat : colonne d'étiquettes puis une à trois colonnes de
  nombres, périodes triées pour une courbe.
- **Le graphique est calculé par l'API à partir des lignes du résultat**, jamais par le
  modèle : il ne peut pas montrer un chiffre absent de la requête. Camembert : une série,
  valeurs positives, au-delà de 6 parts les plus petites sont regroupées dans « Autres » ;
  barres : 30 premières lignes ; courbe : au moins 2 points, remis dans l'ordre
  chronologique.
- Il est rangé dans `sql.chart` (`kind`, `label`, `labels`, `series`, `note`), avec la
  conversation : il réapparaît quand on la rouvre. Résultat qui ne s'y prête pas →
  `sql.chart.error`, dit dans la réponse.
- La réponse du modèle sait qu'un graphique est affiché : elle le commente sans le
  dessiner. Le tableau du résultat reste sous « Requête SQL ».
- En mode auto, une demande de graphique sur les données des tables va vers la base.

### Mode auto : documents ou base (`mode: "auto"`)

Le modèle choisit la source ([app/routing.py](api/app/routing.py)) : un appel court
(température 0, un mot : `documents` ou `base`), avec les collections de l'appelant
(et leurs derniers documents), ses tables et leur description, et la fin de la
conversation (une question de suivi garde la source de la précédente).

- Sans appel au modèle : aucune table accessible ou base métier injoignable → documents ;
  aucune collection → base ; `collections` dans la requête → documents.
- Réponse illisible ou modèle en échec → documents.
- **Filet** : aiguillée vers la base, la question à laquelle le modèle répond
  `IMPOSSIBLE` repart vers les documents (`route.fallback: true`).
- La réponse et l'évènement `meta` contiennent `route` (`chosen`, `reason`, `fallback`),
  aussi inscrit au journal d'accès (actions `ask` et `sql`) ; `mode` y est le mode effectif.

Sans `mode` dans la requête : `ASK_DEFAULT_MODE`, `auto` avec docker compose (`rag` hors
compose) ; `rag` ou `sql` dans `.env` pour revenir à une source fixe, puis redémarrer l'API.
L'interface web part elle aussi sur « Auto ».
Les deux sources dans une même réponse ne sont pas prévues : l'une ou l'autre.

[scripts/eval_route.py](scripts/eval_route.py) mesure l'aiguillage par `POST /ask/route`
sur des questions dont la source est connue : celles de `eval/sql_questions.toml` (base)
et de `eval/questions.csv` (documents, hors « hors-corpus »).

```bash
RAG_TOKEN=rag_k_... python scripts/eval_route.py --url https://<machine-hôte> \
    --model gemma4:12b --model mistral-small3.2:24b
```

## Consulter la base (DBeaver)

Sur la machine hôte, Postgres est publié sur `127.0.0.1:5433` seulement, et relayé dans le
tailnet. Compte Postgres en **lecture seule** (rôle `rag_readonly` : lecture de toutes les
tables, sauf les empreintes de jetons et les hachages de mots de passe ; aucune écriture).
Une fois, sur la machine hôte :

```bash
bash deploy/compose.sh exec api python -m app.admin create-db-reader dbeaver   # mot de passe demandé
```

```powershell
tailscale serve --bg --tcp=5433 tcp://127.0.0.1:5433    # Windows, PowerShell
```

DBeaver : hôte `<machine-hôte>.<tailnet>.ts.net`, port `5433`, base `rag`, utilisateur
`dbeaver`. Relancer `create-db-reader` sur le même nom change son mot de passe.

Utilisateurs : ouvrir la vue `users_public` plutôt que la table `users`. L'onglet *Données*
de DBeaver lance `SELECT *`, refusé sur `users` à cause de la colonne `password_hash` ; la vue
montre les mêmes colonnes sans elle.

Le même compte lit toute la base métier `metier`, toujours sans rien écrire : `load-chinook`
et `metier-roles` donnent à `rag_readonly` la connexion et tous les rôles `metier_t_<table>`.
Pour voir les deux bases sous une seule connexion : *Modifier la connexion* → onglet
*PostgreSQL* → cocher *Afficher toutes les bases de données* (*Show all databases*).

## Ingestion des PDF

1. `POST /documents` range le PDF dans le volume `uploads` sous son empreinte SHA-256 (le même
   fichier n'est jamais indexé deux fois), crée le document et un job dans la table `jobs`.
2. Le worker (`python -m app.worker`, même image que l'API) prend le plus ancien job avec
   `SELECT … FOR UPDATE SKIP LOCKED` : plusieurs workers peuvent tourner sans se marcher dessus.
   File vide : il regarde de nouveau toutes les 3 s.
3. Texte extrait page par page (PyMuPDF), découpé en chunks d'environ 1 500 caractères avec
   200 de chevauchement, sans franchir de page (pour citer la page), puis vectorisé par lots
   avec `bge-m3`.
4. Chunks insérés en une seule transaction, avec le nom du modèle d'embeddings ; le document
   passe à `ready`.

En cas d'échec : PDF illisible ou sans texte (scanné : pas d'OCR) → `failed` tout de suite ;
erreur temporaire (Ollama indisponible) → nouvel essai après 1 puis 2 minutes, `failed` au
3ᵉ échec. Renvoyer un PDF en échec le remet dans la file. Un job resté `running` plus de
15 minutes (worker arrêté net) est remis dans la file.

**Ingestion de nuit (phase 7.4).** Les embeddings de l'ingestion partagent le GPU avec les
réponses et les ralentissent de moitié ou plus pendant qu'elle tourne
([mesure](docs/benchmarks/2026-12-01-charge-ingestion.md)). Un envoi avec `ingest=night`
attend donc la fenêtre de nuit `INGEST_WINDOW` (01:00-06:00, heure de `INGEST_TIMEZONE`,
Europe/Paris) ; la réponse donne l'heure prévue (`scheduled_for`). Sans précision, le PDF est
indexé tout de suite (`INGEST_DEFAULT=now`), avant les documents de nuit ; renvoyer avec
`ingest=now` un PDF qui attend la nuit le fait passer tout de suite. Un document commencé juste
avant la fin de la fenêtre est fini ; les suivants attendent la nuit d'après.

```bash
curl -H "Authorization: Bearer $TOKEN" -F "file=@rapport.pdf" -F "ingest=night" https://<machine-hôte>/documents
```

Schéma : [api/app/migrations/](api/app/migrations/), fichiers SQL appliqués dans l'ordre au
démarrage de l'API et du worker (table `schema_migrations`). Une migration appliquée ne se
modifie plus : tout changement passe par un nouveau fichier.

## Développer

Les dépendances Python sont gérées avec [uv](https://docs.astral.sh/uv/) : `pyproject.toml`
les déclare, `uv.lock` fige les versions exactes. Ces deux fichiers servent partout : poste de
dev, image Docker (`uv sync --frozen --no-dev`) et tests en CI. Il n'y a pas de
`requirements.txt`.

### Installer uv (une fois par machine)

```bash
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# Linux / WSL / macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Préparer l'environnement

```bash
uv sync
```

`uv sync` télécharge Python 3.12 si besoin (version fixée par `.python-version`), crée `.venv/`
et y installe exactement les versions de `uv.lock` : dépendances de l'API, plus le groupe `dev`
(pytest, httpx, ruff). Pas besoin d'activer le venv : `uv run` l'utilise directement.

### Vérifier avant de pousser

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
(cd web && npm test && npm run build)   # interface web
```

Les tests de l'ingestion ont besoin de Postgres + pgvector ; sans `TEST_DATABASE_URL`, ils
sont ignorés (la CI lance son propre Postgres). En local, ils utilisent la base `rag_test` du
Postgres de dev : `compose.override.yml` (lu par `docker compose` sur le poste de dev, jamais
par le PC fixe) publie le port sur `127.0.0.1:5433` et crée `rag_test` au premier démarrage.
Ajouter dans `.env` (même mot de passe que `POSTGRES_PASSWORD`) :

```bash
TEST_DATABASE_URL=postgresql://rag:<POSTGRES_PASSWORD>@127.0.0.1:5433/rag_test
```

puis `docker compose up -d db` et `uv run pytest`. Les tests vident la base : ils refusent
de tourner si son nom ne finit pas par `_test`. Volume `pgdata` créé avant
`compose.override.yml` : `docker compose exec db createdb -U rag rag_test`.

Les tests n'appellent jamais Ollama (modèles remplacés par des faux). Pour essayer la stack
sur le laptop, l'API et le worker utilisent l'Ollama du PC fixe (GPU) : `compose.override.yml`
ne démarre pas d'Ollama local, et `.env` contient
`LLM_BASE_URL=https://pc-fixe.<tailnet>.ts.net:11434/v1`. Sur le PC fixe, une seule fois,
après un déploiement qui publie `127.0.0.1:11434` (`deploy/compose.prod.yml`) :

```powershell
tailscale serve --bg --https=11434 http://127.0.0.1:11434
```

### Ajouter ou mettre à jour une dépendance

```bash
uv add "fastapi>=0.115"             # dépendance de l'API (image Docker)
uv add --group test "pytest-asyncio" # outil de test (installé en CI)
uv add --group dev "mypy"           # outil du poste de dev seulement
uv lock --upgrade-package openai    # monter une version dans les bornes de pyproject.toml
```

Committer `pyproject.toml` et `uv.lock` ensemble. La CI échoue si `uv.lock` ne correspond
plus à `pyproject.toml` (`uv lock --locked`).

| Fichier | Rôle | Modifié par |
|---|---|---|
| `pyproject.toml` | dépendances déclarées (bornes), groupes `test` et `dev`, version d'uv imposée | `uv add` / `uv remove` |
| `uv.lock` | versions exactes de toutes les dépendances, pour toutes les plateformes | `uv lock`, `uv add` |
| `.python-version` | version de Python du poste de dev (celle de l'image : 3.12) | `uv python pin` |

### Version d'uv

`pyproject.toml` impose une version d'uv (`required-version`), lue aussi par la CI ; l'image
copie la même depuis `ghcr.io/astral-sh/uv` (`api/Dockerfile`). Pour en changer : modifier les
deux, puis `uv self update` sur le poste de dev.

### Construire l'image à la main

Le contexte de build est la racine du repo (pour `pyproject.toml` et `uv.lock`) ; les fichiers
envoyés sont listés dans `api/Dockerfile.dockerignore`.

```bash
docker build -f api/Dockerfile -t rag-local-api .
```

## Déploiement

1. Chaque push sur `main` lance la CI sur les runners GitHub : lint, build de l'image une
   seule fois, tests pytest dans un conteneur créé à partir de cette image (avec un Postgres +
   pgvector jetable), puis test de démarrage (`/health` doit répondre, le worker doit tenir).
2. Si tout passe, cette même image est publiée sur `ghcr.io/messine-7/rag-local-api`, taguée
   avec le commit. L'API et le worker tournent tous deux avec cette image.
3. Sur la machine hôte (Windows + Docker dans WSL), un timer systemd lance `deploy/pull-deploy.sh`
   toutes les 2 minutes. Dès que l'image du dernier commit existe, le script met à jour le clone
   et relance les conteneurs ; sinon il ne touche à rien.
4. Si la nouvelle version ne démarre pas, le script relance la précédente. Il ne garde que
   l'image en service et la précédente, pour libérer le disque.

`GET /health` renvoie le commit déployé dans le champ `version`.

## Modèles (machine hôte)

Téléchargés une seule fois dans le volume `ollama`, ils survivent aux déploiements :

```bash
bash deploy/compose.sh exec ollama ollama pull mistral-small3.2:24b
bash deploy/compose.sh exec ollama ollama pull gemma4:12b
bash deploy/compose.sh exec ollama ollama pull bge-m3
bash deploy/compose.sh exec ollama ollama ps    # après une requête : « 100% GPU » attendu
```

Réglages (modèles, requêtes en parallèle, taille du contexte) : copier `.env.example` en `.env`,
l'ajuster, puis `bash deploy/compose.sh up -d ollama api worker`. Fixer `POSTGRES_PASSWORD`
avant le premier démarrage de la base : il est écrit dans le volume à sa création.

## Mesurer

Latence et débit à 1, 4 et 8 requêtes simultanées, depuis n'importe quelle machine qui joint
l'API (aucune dépendance ; clé API dans `RAG_TOKEN` ou `--token`) :

```bash
RAG_TOKEN=rag_k_... uv run scripts/bench_llm.py --url https://<machine-hôte> --model mistral-small3.2:24b --model gemma4:12b
```

Sous Windows PowerShell 5.1, pour un affichage correct des accents et un fichier en UTF-8 :
`$env:PYTHONUTF8 = 1` avant la commande, et `| Out-File -Encoding utf8 bench.md` plutôt que
`Tee-Object` (qui écrit en UTF-16).

Directement contre Ollama, sans l'API, en streaming : mesure aussi le temps avant le premier
mot et sépare réponse et raisonnement (modèles à raisonnement comme gemma4) :

```bash
uv run scripts/bench_ollama.py --url https://<machine-hôte>:11434/v1 --model mistral-small3.2:24b --model gemma4:12b
```

Résultats sur RTX 3090 (24 Go), Ollama, `OLLAMA_NUM_PARALLEL=4`, réponses de 256 tokens,
`reasoning_effort: "none"` — détail et analyse dans
[docs/benchmarks/2026-11-25-ollama.md](docs/benchmarks/2026-11-25-ollama.md) :

| Modèle | Concurrence | Latence p50 (s) | 1er mot p50 (s) | Débit par requête (tok/s) | Débit total (tok/s) |
|---|---|---|---|---|---|
| mistral-small3.2:24b | 1 / 4 / 8 | 5.1 / 8.5 / 15.9 | 0.08 / 0.26 / 8.0 | 50 / 30 / 20 | 50 / 120 / 128 |
| gemma4:12b | 1 / 4 / 8 | 2.5 / 3.8 / 7.9 | 0.12 / 0.27 / 4.2 | 100 / 66 / 39 | 100 / 261 / 247 |

Sans `reasoning_effort: "none"`, gemma4 n'écrit aucun mot : ses 256 tokens partent en
raisonnement invisible (c'est ce qu'a mesuré, à tort, le benchmark du 2026-11-18). Au-delà de
4 requêtes simultanées, le débit plafonne (`NUM_PARALLEL`) et les suivantes attendent leur
tour sans rien recevoir : 4 à 8 s avant le premier mot.

### Charge et file d'attente

[scripts/load_ask.py](scripts/load_ask.py) simule N utilisateurs qui posent chacun
plusieurs questions à la suite à `POST /ask`, en streaming, et mesure le temps avant la
recherche, avant le premier mot, la durée totale, la vitesse d'écriture d'une réponse, le
débit et les erreurs. Chaque question ajoute une ligne au journal d'accès.

```bash
RAG_TOKEN=rag_k_... uv run scripts/load_ask.py --url https://<machine-hôte> --users 1 5 10 20
```

Premier test (2026-11-30, [docs/benchmarks/2026-11-30-charge-ask.md](docs/benchmarks/2026-11-30-charge-ask.md)) :
aucune erreur jusqu'à 20 utilisateurs, recherche en 0,1 s, GPU plafonné vers 45 questions
par minute ; à 20 utilisateurs, 20 s d'attente silencieuse avant le premier mot.

Depuis, l'API tient sa propre **file d'attente** devant le serveur de modèles
([app/llm_queue.py](api/app/llm_queue.py)) :

- `LLM_MAX_CONCURRENT` questions à la fois (par défaut `OLLAMA_NUM_PARALLEL`, 4) ; une
  place par question, de l'aiguillage à la fin de la réponse ;
- les suivantes attendent dans l'ordre d'arrivée, **sans connexion à la base**, et
  reçoivent l'évènement SSE `queued` (`position`, `wait_s` estimé), à chaque changement ;
- au-delà de `LLM_MAX_QUEUE` questions en attente (30) : 503 tout de suite, avec
  `Retry-After` ;
- la place est rendue à la fin de la réponse, en cas d'erreur, ou si le client part.

La file ne fait pas aller plus vite (le GPU reste le plafond) : elle rend l'attente
visible et bornée. Elle vit dans le processus de l'API (un seul processus uvicorn).

### Durée des étapes

Chaque question est chronométrée étape par étape ([app/observability.py](api/app/observability.py)) :
attente dans la file (`queue_wait`), aiguillage (`route`), reformulation (`rewrite`),
embedding (`embed`), recherche (`search`), schéma, génération et exécution du SQL
(`schema`, `sql_generate`, `sql_execute`), préparation complète (`prepare`), premier mot
(`first_token`, depuis l'arrivée de la question), écriture (`generate`), enregistrement
(`save`), total. Durées en millisecondes, **jamais le texte des questions ni des réponses**.

- **Une ligne JSON par question** dans les logs de l'API, avec l'issue (`ok`, `error` et son
  statut, `cancelled` si le client part, `queue_full`), le mode demandé et effectif,
  l'aiguillage, le modèle, les tokens, le nombre d'extraits ou d'essais SQL :

  ```bash
  bash deploy/compose.sh logs --no-log-prefix api | grep '"event": "question"'
  ```

- **`GET /admin/stats`** (admins) : la file en ce moment (`slots`, `active`, `waiting`,
  durée moyenne d'une place) et, sur les 500 dernières questions, les issues, les modes et
  la médiane et le p95 de chaque étape. Gardé en mémoire : vidé au redémarrage de l'API,
  l'historique reste dans les logs.

### Qualité des réponses

[scripts/eval_ask.py](scripts/eval_ask.py) pose un jeu de questions à `POST /ask`, pour
chaque modèle, et mesure : document attendu parmi les extraits (et en tête, à la bonne page),
citation du bon document, réponse juste selon un modèle juge (éléments attendus présents ;
pour une question hors documents, refus sans invention), suivis de conversation, temps de
réponse. Aucune dépendance.

```bash
RAG_TOKEN=rag_k_... python scripts/eval_ask.py --url https://<machine-hôte> \
    --model mistral-small3.2:24b --model gemma4:12b --judge-model mistral-small3.2:24b
```

Questions dans `eval/questions.csv`, séparé par « ; » (tableur) : `id`, `question`,
`reference_answer`, `source_document`, `pages`, `question_type` (`hors-corpus` : réponse absente
des documents), `difficulty`, `expected_keywords` (séparés par « | »), et facultatifs
`follow_up_of` (question de suivi) et `collections` ; détail en tête du script. Ou en TOML
(modèle : `eval/questions.example.toml`). Le juge compare à la réponse de référence ; les
mots-clés sont cherchés tels quels (indicatif). Résultats ventilés par difficulté et par type.

`eval/questions.csv`, `eval/questions.toml` et `eval/results/` (réponses détaillées, en JSONL)
ne sont pas versionnés : ils citent le contenu des documents. Chaque passe y enregistre le
détail par modèle (`<date>-<modèle>.jsonl`) et la synthèse (`<date>-synthese.md`) ;
`--report eval/results/<…>.jsonl …` refait la synthèse sans reposer les questions (mesures
recalculées avec le fichier de questions actuel, verdicts du juge conservés). Options : `--only <id>` (quelques questions),
`--no-judge` (recherche seulement), `--keep` (garder les conversations créées, supprimées
sinon). Juge vérifié sur 7 cas types (correct, partiel, faux, refus) : 7/7 avec chacun des
deux modèles. Garder le même juge pour comparer des modèles.

**Rappel, précision, MRR** (recherche seulement, sur les k extraits envoyés au modèle,
`ASK_TOP_K`) : ce qui est attendu, ce sont les pages de la question (dans ses documents) quand
le jeu en donne, sinon ses documents.
- rappel@k : part des pages (sinon des documents) attendues présentes parmi les extraits ; c'est
  la mesure qui compte le plus : un passage absent, le modèle ne peut pas l'utiliser ;
- précision@k : part des extraits qui viennent d'une page (sinon d'un document) attendue ;
  basse par construction (une réponse tient souvent sur une ou deux pages, k = 6) : elle sert
  à comparer des réglages (`ASK_TOP_K`, découpage, reranking), pas dans l'absolu ;
- MRR : moyenne de 1 / rang du premier bon extrait (1 : toujours en tête).
Questions hors documents et questions sans document ni page attendus : non comptées.

`--publish` envoie ces mesures chiffrées (jamais les questions ni les réponses) à la
supervision, avec la clé d'un compte admin ; avec `--report`, publie des résultats déjà
enregistrés :

```bash
RAG_TOKEN=rag_k_<admin> python scripts/eval_ask.py --url https://<machine-hôte> --publish
```

### Qualité du SQL généré

[scripts/eval_sql.py](scripts/eval_sql.py) pose les questions de
[eval/sql_questions.toml](eval/sql_questions.toml) en `mode: "sql"`, pour chaque modèle, et
juge la requête **sur son résultat** (pas sur son texte) : il le compare au résultat de la
requête de référence. Chaque ligne attendue doit se retrouver dans une ligne obtenue
(colonnes en plus et noms concaténés acceptés, nombres arrondis à 0,1), dans l'ordre si
`ordered = true`. Verdicts : `correct`, `inclus` (lignes en plus), `faux`, `erreur` (pas de
requête valable), `refus` (« je ne peux pas » alors que la base le permet) ; pour les
questions hors base, le refus est la bonne réponse. Pas de modèle juge.

```bash
RAG_TOKEN=rag_k_... python scripts/eval_sql.py --url https://<machine-hôte> \
    --model gemma4:12b --model mistral-small3.2:24b
```

Clé API d'un compte qui lit toutes les tables de Chinook (un admin). 23 questions (25 avec
les suites) : faciles, moyennes, difficiles (valeurs en anglais dans la base, questions de
suivi), hors base. Le fichier est versionné : Chinook est public. `expected` a été obtenu en
exécutant `sql` sur Chinook v1.4.5, sans égalité au bord d'un « top N ». Mêmes options que
`eval_ask.py` (`--only`, `--keep`, `--report`).

## Structure

| Dossier | Rôle |
|---|---|
| `api/` | code Python de l'image : API FastAPI, worker d'ingestion (`app/worker.py`), migrations SQL |
| `web/` | interface web (React, TypeScript, Vite), servie par l'API sur `/rag/` ; mode vocal dans `web/src/voice/` et `Voice.tsx` |
| `client/` | notes pour le client |
| `tests/` | tests pytest |
| `deploy/` | déploiement pull sur la machine hôte (`install-timer.sh` l'installe, `compose.sh` pour l'exploitation) ; sauvegardes (`backup.sh`, `install-backup-timer.sh`, `restore-check.sh`) |
| `scripts/` | outils : benchmark du serveur de modèles, évaluation des réponses (`eval_ask.py`), du SQL généré (`eval_sql.py`) et de l'aiguillage (`eval_route.py`) |
| `eval/` | jeu de questions d'évaluation (modèle versionné, vraies questions et résultats ignorés) |
| `docs/` | résultats de mesures (`benchmarks/`) |
| `.github/workflows/` | CI et publication de l'image |
