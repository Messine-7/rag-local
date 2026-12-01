-- Table users lisible d'un client SQL (DBeaver…) avec le rôle rag_readonly. Ce rôle lit
-- toutes les colonnes sauf password_hash (migration 003) ; or l'onglet « Données » de
-- DBeaver lance « SELECT * », qui est refusé en entier. Cette vue montre les mêmes colonnes,
-- sans le hachage.
--
-- security_invoker : la vue s'exécute avec les droits de celui qui la lit (privilèges par
-- colonne et RLS de users), elle n'élargit donc aucun droit. Pour la même raison, pas de
-- colonne « a un mot de passe » : elle lirait password_hash. Lecture accordée à rag_readonly
-- par ses privilèges par défaut (migration 003).
CREATE VIEW users_public WITH (security_invoker = true) AS
SELECT id, username, is_admin, disabled_at, created_at
FROM users;
