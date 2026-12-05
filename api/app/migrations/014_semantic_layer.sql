-- Couche sémantique de la base métier (phase 8.5) : ce que les admins ajoutent au schéma
-- pour que le modèle comprenne le vocabulaire de l'entreprise. Gérée depuis l'interface
-- (admins), montrée au modèle avec le schéma des tables autorisées.
--
-- semantic_descriptions : description d'une table (column_name = '') ou d'une colonne, qui
-- remplace le COMMENT ON de la base métier (metier_query ne peut pas les modifier).
-- semantic_entries : synonymes (« écouté » = acheté), indicateurs (« chiffre d'affaires »
-- = sum(invoice.total)), jointures recommandées, règles. tables : celles que l'entrée
-- concerne ; elle n'est montrée qu'à qui peut interroger toutes ces tables (vide : à tous).

CREATE TABLE semantic_descriptions (
    table_name  text NOT NULL,
    column_name text NOT NULL DEFAULT '',  -- '' : la table elle-même
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 1000),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    updated_by  bigint REFERENCES users (id) ON DELETE SET NULL,
    PRIMARY KEY (table_name, column_name)
);

CREATE TABLE semantic_entries (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL CHECK (kind IN ('synonym', 'metric', 'join', 'rule')),
    term       text NOT NULL CHECK (length(term) BETWEEN 1 AND 200),
    definition text NOT NULL CHECK (length(definition) BETWEEN 1 AND 2000),
    tables     text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by bigint REFERENCES users (id) ON DELETE SET NULL
);
CREATE INDEX semantic_entries_kind_idx ON semantic_entries (kind, term);

GRANT SELECT, INSERT, UPDATE, DELETE ON semantic_descriptions, semantic_entries TO rag_api;
GRANT SELECT ON semantic_descriptions, semantic_entries TO rag_readonly;

-- Lue pour chaque question (filtrée ensuite par tables autorisées) ; écrite par les admins
ALTER TABLE semantic_descriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE semantic_entries ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_read ON semantic_descriptions FOR SELECT TO rag_api USING (true);
CREATE POLICY api_admin_write ON semantic_descriptions FOR ALL TO rag_api
    USING ((SELECT rag_is_admin())) WITH CHECK ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON semantic_descriptions FOR SELECT TO rag_readonly USING (true);
CREATE POLICY api_read ON semantic_entries FOR SELECT TO rag_api USING (true);
CREATE POLICY api_admin_write ON semantic_entries FOR ALL TO rag_api
    USING ((SELECT rag_is_admin())) WITH CHECK ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON semantic_entries FOR SELECT TO rag_readonly USING (true);
