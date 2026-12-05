-- Supervision (phase 8.4) : mesures de chaque question gardées en base, tentatives interdites
-- au journal d'accès.
--
-- question_stats : une ligne par question (issue, mode, modèle, durée de chaque étape en ms,
-- tokens), comme la ligne JSON du logger rag.questions (phase 7.3), mais qui survit aux
-- redémarrages de l'API. Métadonnées seulement : jamais le texte de la question ni de la
-- réponse. Lue par les admins (GET /admin/monitoring/questions).

CREATE TABLE question_stats (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at       timestamptz NOT NULL DEFAULT now(),
    user_id  bigint REFERENCES users (id) ON DELETE SET NULL,
    outcome  text NOT NULL,              -- ok, error, cancelled, queue_full
    status   integer,                    -- code HTTP de l'échec
    mode     text,                       -- rag, sql, blocked (mode effectif)
    model    text,
    security text,                       -- tentative interdite reconnue (app.security)
    ms       jsonb NOT NULL DEFAULT '{}', -- durée de chaque étape, dont total
    detail   jsonb NOT NULL DEFAULT '{}'  -- tokens, aiguillage, file, voix, erreur…
);
CREATE INDEX question_stats_at_idx ON question_stats (at DESC);
CREATE INDEX question_stats_user_idx ON question_stats (user_id, at DESC);

-- Ajout seul pour l'API, comme le journal d'accès
GRANT SELECT, INSERT ON question_stats TO rag_api;
GRANT SELECT ON question_stats TO rag_readonly;

ALTER TABLE question_stats ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_insert ON question_stats FOR INSERT TO rag_api
    WITH CHECK (user_id IS NOT DISTINCT FROM (SELECT rag_current_user_id()));
CREATE POLICY api_admin_read ON question_stats FOR SELECT TO rag_api
    USING ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON question_stats FOR SELECT TO rag_readonly USING (true);

-- Journal d'accès : nouvelle action « security » (tentative d'injection, demande de
-- modification, requête refusée, route réservée), avec le motif reconnu, sans la question.
ALTER TABLE access_log DROP CONSTRAINT access_log_action_check;
ALTER TABLE access_log ADD CONSTRAINT access_log_action_check CHECK (action IN (
    'ask',              -- question : modèle, collections, chunks et documents lus
    'sql',              -- requête sur la base métier : rôle jetable, tables accordées
    'security',         -- tentative interdite : type, motif reconnu, conversation ou route
    'login',            -- connexion réussie
    'login_failed',     -- connexion refusée (nom tenté)
    'logout',
    'api_key_create',
    'api_key_revoke',
    'document_upload',
    'admin'             -- comptes, collections, groupes, membres, droits, base métier
));
