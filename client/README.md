# client

Client côté laptop (phase 8) : CLI pour poser des questions et envoyer des documents.

## À prévoir

- **Envoi d'un PDF (partie admin de l'interface)** : demander à chaque envoi s'il faut
  l'indexer maintenant ou le mettre dans la file de nuit (champ `ingest` de `POST /documents` :
  `now` ou `night`, `now` par défaut). Afficher ensuite l'heure prévue (`scheduled_for`) des
  documents qui attendent la nuit, avec un bouton « indexer maintenant » (renvoi du même PDF
  avec `ingest=now`).
