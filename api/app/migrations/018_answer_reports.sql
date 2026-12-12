-- Qualité des réponses : réponses signalées par les utilisateurs, et résultats publiés du jeu
-- d'évaluation (scripts/eval_ask.py --publish), lus dans la supervision.
--
-- answer_reports : une réponse jugée incorrecte par celui qui a posé la question, avec un
-- commentaire facultatif. Une réponse non signalée est considérée comme bonne. Exception
-- voulue à la règle « jamais le texte » de la supervision : en signalant, l'utilisateur
-- partage la question et la réponse avec les admins (l'interface le lui dit). Elles sont
-- copiées ici, et restent donc lisibles si la conversation est supprimée ensuite.

CREATE TABLE answer_reports (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- UNIQUE : une réponse se signale une fois (le commentaire peut changer)
    message_id   bigint UNIQUE REFERENCES messages (id) ON DELETE SET NULL,
    user_id      bigint REFERENCES users (id) ON DELETE SET NULL,
    at           timestamptz NOT NULL DEFAULT now(),
    comment      text NOT NULL DEFAULT '' CHECK (length(comment) <= 2000),
    question     text NOT NULL,
    answer       text NOT NULL,
    model        text,
    mode         text,            -- rag ou sql
    search_query text,            -- question reformulée pour la recherche
    citations    jsonb            -- extraits envoyés au modèle : n, fichier, page
);
CREATE INDEX answer_reports_at_idx ON answer_reports (at DESC);

GRANT SELECT, INSERT, DELETE, UPDATE (comment, at) ON answer_reports TO rag_api;
GRANT SELECT ON answer_reports TO rag_readonly;

ALTER TABLE answer_reports ENABLE ROW LEVEL SECURITY;
-- On ne signale que les réponses de ses propres conversations (la sous-requête sur messages
-- est elle-même filtrée par la RLS), à son nom
CREATE POLICY api_insert ON answer_reports FOR INSERT TO rag_api
    WITH CHECK (
        user_id = (SELECT rag_current_user_id())
        AND message_id IN (SELECT id FROM messages WHERE role = 'assistant')
    );
CREATE POLICY api_own_update ON answer_reports FOR UPDATE TO rag_api
    USING (user_id = (SELECT rag_current_user_id()))
    WITH CHECK (user_id = (SELECT rag_current_user_id()));
CREATE POLICY api_own_delete ON answer_reports FOR DELETE TO rag_api
    USING (user_id = (SELECT rag_current_user_id()));
-- Lecture : ses propres signalements, ou tous pour un admin
CREATE POLICY api_read ON answer_reports FOR SELECT TO rag_api
    USING (user_id = (SELECT rag_current_user_id()) OR (SELECT rag_is_admin()));
CREATE POLICY readonly_all ON answer_reports FOR SELECT TO rag_readonly USING (true);

-- evaluations : un passage du jeu d'évaluation pour un modèle (mesures chiffrées seulement,
-- jamais les questions ni les réponses, qui citent les documents). Admins seulement.
CREATE TABLE evaluations (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at        timestamptz NOT NULL DEFAULT now(),
    user_id   bigint REFERENCES users (id) ON DELETE SET NULL,
    model     text NOT NULL,
    questions text NOT NULL DEFAULT '',  -- nom du fichier de questions
    judge     text NOT NULL DEFAULT '',  -- modèle juge (vide : pas de juge)
    metrics   jsonb NOT NULL             -- rappel, précision, MRR, réponses correctes…
);
CREATE INDEX evaluations_at_idx ON evaluations (at DESC);

GRANT SELECT, INSERT ON evaluations TO rag_api;
GRANT SELECT ON evaluations TO rag_readonly;

ALTER TABLE evaluations ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_admin_insert ON evaluations FOR INSERT TO rag_api
    WITH CHECK ((SELECT rag_is_admin()) AND user_id = (SELECT rag_current_user_id()));
CREATE POLICY api_admin_read ON evaluations FOR SELECT TO rag_api
    USING ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON evaluations FOR SELECT TO rag_readonly USING (true);

GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO rag_api;
