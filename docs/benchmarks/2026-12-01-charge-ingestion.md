# Questions pendant une ingestion (2026-12-01)

Phase 7.4 : mesurer l'effet de l'ingestion sur les questions avant de décider une priorité.
Version déployée `57b00d2` (phase 7.3), PC fixe, `gemma4:12b` pour les réponses, `bge-m3` pour
les embeddings, tous deux dans le même Ollama sur le même GPU.

Protocole : `scripts/load_ask.py --users 1 5 10 --questions 3 --collections défaut`, lancé dans
le conteneur de l'API (`http://localhost:8000`), questions génériques (pas de
`eval/questions.csv` sur la machine hôte), collection `défaut` (3 PDF, 56 chunks).

1. Référence : questions seules.
2. Avec ingestion : 8 PDF synthétiques (120 pages chacun, 2 880 chunks) envoyés dans une
   collection jetable juste avant la charge. L'ingestion s'est terminée 82 s après le début de
   la charge : les paliers 1 et 5 l'ont subie, le palier 10 non (c'est le témoin).
   Collection supprimée ensuite.

## Côté client (`load_ask.py`)

| Série | Utilisateurs | Erreurs | Premier mot (s) méd. / p95 | Total (s) méd. / p95 | Questions / min | Écriture (tok/s) méd. |
|---|---|---|---|---|---|---|
| référence | 1 | 0 | 1.9 / 8.1 | 7.2 / 11.4 | 7.4 | 82 |
| référence | 5 | 0 | 1.8 / 5.6 | 12.1 / 14.1 | 24.1 | 41 |
| référence | 10 | 0 | 13.2 / 16.2 | 19.8 / 25.2 | 26.9 | 42 |
| **ingestion** | 1 | 0 | 2.4 / 11.6 | 13.5 / 22.8 | 4.2 | 45 |
| **ingestion** | 5 | 0 | 11.6 / 35.4 | 32.1 / 58.1 | 7.4 | 17 |
| après l'ingestion | 10 | 0 | 14.1 / 17.9 | 20.9 / 28.3 | 24.0 | 40 |

## Côté serveur (logs JSON de la phase 7.3)

Questions terminées pendant l'ingestion (8) comparées à la référence (48) :

| Étape | Référence méd. | Pendant l'ingestion méd. |
|---|---|---|
| embedding de la question | 0,0 s | 0,2 s |
| génération | 8,4 s | 19,2 s |
| total | 15,1 s | 24,9 s |
| vitesse d'écriture | 37 tok/s | 15 tok/s |

## Lecture

- Aucune erreur, aucune question perdue.
- La recherche n'est pas touchée (embedding de la question à 0,2 s) : c'est la **génération**
  qui ralentit, de moitié ou plus (15 à 17 tok/s au lieu de 37 à 41), parce que les lots
  d'embeddings de l'ingestion prennent le GPU entre deux tokens.
- À 5 utilisateurs, le débit tombe de 24 à 7 questions/min et le temps total triple.
- L'effet s'arrête avec l'ingestion : le palier 10, lancé après, retrouve les chiffres de
  référence.
- Ordre de grandeur : environ 35 chunks/s ingérés sous charge, donc environ 1 min 30 de réponses
  ralenties pour un millier de pages.

## Décision

Un envoi peut demander l'ingestion de nuit (`ingest=night`, fenêtre `INGEST_WINDOW`,
01:00-06:00 par défaut), quand presque personne n'interroge le RAG ; sans précision, elle se
fait tout de suite (`INGEST_DEFAULT=now`). À
l'envoi, la partie admin de l'interface demandera « maintenant ou cette nuit ». Voir
« Ingestion des PDF » dans le README.
