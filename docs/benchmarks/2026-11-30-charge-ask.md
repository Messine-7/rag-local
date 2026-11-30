# Test de charge de POST /ask (2026-11-30)

Phase 7.1. Mesure de bout en bout à travers l'API déployée (version `a7e9ab5`), depuis le
laptop par Tailscale, avec [scripts/load_ask.py](../../scripts/load_ask.py) :

```bash
uv run scripts/load_ask.py --url https://pc-fixe.<tailnet>.ts.net --users 1 5 10 20 --questions 3
```

- Mode `rag`, `gemma4:12b`, réponses en streaming ; Ollama : `OLLAMA_NUM_PARALLEL=4`,
  `OLLAMA_CONTEXT_LENGTH=8192`, `OLLAMA_MAX_LOADED_MODELS=2`.
- Par palier, les utilisateurs démarrent ensemble et posent 3 questions à la suite, chacune
  dans une nouvelle conversation ; 27 questions différentes (jeu d'évaluation), sans
  question de suivi (donc sans reformulation).
- Un seul compte (clé API d'un admin) pour tous les utilisateurs simulés.

| Utilisateurs | Questions | Erreurs | Avant meta (s) méd. / p95 | Premier mot (s) méd. / p95 | Total (s) méd. / p95 | Questions / min | Débit global (tok/s) |
|---|---|---|---|---|---|---|---|
| 1 | 3 | 0 | 0.1 / 5.9 | 1.4 / 6.3 | 1.7 / 6.5 | 18.6 | 15 |
| 5 | 15 | 0 | 0.1 / 0.4 | 2.9 / 3.8 | 6.0 / 10.9 | 37.1 | 54 |
| 10 | 30 | 0 | 0.1 / 0.3 | 9.2 / 10.7 | 12.4 / 17.2 | 44.8 | 57 |
| 20 | 60 | 0 | 0.1 / 0.7 | 20.5 / 23.8 | 23.6 / 27.3 | 47.0 | 63 |

« Avant meta » : connexion, embedding de la question, recherche hybride. « Premier mot » :
ce que l'utilisateur ressent.
« Débit global » : tous les tokens écrits pendant le palier, divisés par sa durée (attentes
comprises) : un débit du serveur, **pas** la vitesse à laquelle une réponse défile. Le
script mesure depuis la vitesse d'écriture par réponse ; pour gemma4:12b, d'après le
benchmark Ollama du 2026-11-25 : environ 100 tok/s seul, 65 à 4 requêtes simultanées.

## Lecture

- **Aucune erreur jusqu'à 20 utilisateurs** : pas de timeout en cascade. Ollama ne refuse
  rien, il met les requêtes en file.
- **L'API et Postgres ne sont pas le goulot** : 0,1 s avant meta à tous les paliers. Le p95
  de 5,9 s à 1 utilisateur est un rechargement de modèle en début de test.
- **Le goulot est le GPU** : le débit plafonne vers 45 questions / min dès 10 utilisateurs.
  Au-delà, chaque utilisateur ajoute environ 1 s d'attente avant le premier mot (file
  d'Ollama, 4 requêtes traitées à la fois).
- **Le problème est l'attente silencieuse** : à 20 utilisateurs, 20 s sans aucun signe de
  vie avant le premier mot.
- Réponses courtes (environ 80 tokens) : le temps GPU d'une question est surtout la lecture
  du prompt (6 extraits, environ 2 500 tokens), pas l'écriture de la réponse.

## Modèle froid

Juste avant ce test, une question isolée a mis 16 s avant le premier mot : `gemma4:12b`
avait été déchargé par une évaluation de `mistral-small3.2:24b`. Avec `bge-m3` toujours
chargé, `OLLAMA_MAX_LOADED_MODELS=2` ne laisse qu'une place pour un modèle de génération :
utiliser mistral une seule fois coûte environ 15 s à la question suivante.
