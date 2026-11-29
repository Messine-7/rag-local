-- Phase 6.1 : base métier (Text-to-SQL). Le SQL généré par le LLM est exécuté dans une
-- autre base du même serveur (METIER_DATABASE_URL, « metier » par défaut), par le rôle
-- metier_query. Détails dans app/metier.py.
--
-- metier_query n'a lui-même aucun droit sur les tables métier. Pour chaque question, il crée
-- un rôle jetable, lui donne les rôles des tables auxquelles l'utilisateur a droit (un rôle
-- par table : metier_t_<table>, créés par « python -m app.admin metier-roles »), exécute la
-- requête sous ce rôle, puis annule la transaction : le rôle disparaît avec elle. Même si le
-- SQL généré revenait à metier_query, il ne pourrait rien lire.
--
-- Les rôles sont communs à tout le serveur : celui-ci est créé une fois, depuis la base du RAG.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'metier_query') THEN
        -- CREATEROLE : pour les rôles jetables (PostgreSQL 16+ : il ne gère que les rôles
        -- qu'il crée ou dont il a l'option ADMIN). NOINHERIT : aucun droit hérité.
        -- LOGIN et mot de passe posés au démarrage de l'API (METIER_DB_PASSWORD, hors du repo).
        CREATE ROLE metier_query NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT CREATEROLE;
    END IF;
END
$$;

-- Journal d'accès : nouvelle action « sql ». Une ligne par requête exécutée sur la base
-- métier, écrite AVANT l'exécution, avec le rôle jetable et les tables qui lui ont été
-- données (trace de chaque GRANT temporaire), sans le texte de la question.
ALTER TABLE access_log DROP CONSTRAINT access_log_action_check;
ALTER TABLE access_log ADD CONSTRAINT access_log_action_check CHECK (action IN (
    'ask',              -- question : modèle, collections, chunks et documents lus
    'sql',              -- requête sur la base métier : rôle jetable, tables accordées
    'login',            -- connexion réussie
    'login_failed',     -- connexion refusée (nom tenté)
    'logout',
    'api_key_create',
    'api_key_revoke',
    'document_upload',
    'admin'             -- comptes, collections, groupes, membres, droits, base métier
));
