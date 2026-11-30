-- Phase 6.3 : questions sur la base métier (POST /ask, mode « sql »). La réponse garde la
-- requête exécutée et son résultat (colonnes, lignes : SQL_MAX_ROWS au plus), pour reprendre
-- la conversation et pour qu'une question de suivi parte de la requête précédente.
-- Comme le reste de la conversation : visible de son auteur seulement (RLS, migration 005).
ALTER TABLE messages ADD COLUMN sql jsonb;
