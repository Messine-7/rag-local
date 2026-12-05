-- Phase 8.2 : administration depuis l'interface. Un admin peut supprimer un document (ses
-- chunks et ses jobs partent avec lui, ON DELETE CASCADE) et une collection vide.
-- Phase 8.3 : trace des sauvegardes (deploy/backup.sh), lue par la supervision.

GRANT DELETE ON documents, collections TO rag_api;
CREATE POLICY api_admin_delete ON documents FOR DELETE TO rag_api
    USING ((SELECT rag_is_admin()));
CREATE POLICY api_admin_delete ON collections FOR DELETE TO rag_api
    USING ((SELECT rag_is_admin()));

-- Une ligne par sauvegarde, écrite par le script (propriétaire rag) au début puis à la fin.
-- ok NULL : en cours (ou interrompue) ; detail : fichiers, tailles, durée, erreur.
CREATE TABLE backup_runs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    ok          boolean,
    target      text NOT NULL,            -- dossier de destination (côté Windows)
    detail      jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX backup_runs_started_idx ON backup_runs (started_at DESC);

GRANT SELECT ON backup_runs TO rag_api;
ALTER TABLE backup_runs ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_admin_read ON backup_runs FOR SELECT TO rag_api
    USING ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON backup_runs FOR SELECT TO rag_readonly USING (true);
