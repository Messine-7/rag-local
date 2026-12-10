-- Base archivizai (app/archivizai.py) : deuxième base interrogée en SQL, réservée aux admins.
-- La couche sémantique (migration 014) distingue maintenant la base décrite : « metier »
-- (tout ce qui existe déjà) ou « archivizai ».

ALTER TABLE semantic_descriptions ADD COLUMN source text NOT NULL DEFAULT 'metier'
    CHECK (source IN ('metier', 'archivizai'));
ALTER TABLE semantic_descriptions DROP CONSTRAINT semantic_descriptions_pkey;
ALTER TABLE semantic_descriptions ADD PRIMARY KEY (source, table_name, column_name);

ALTER TABLE semantic_entries ADD COLUMN source text NOT NULL DEFAULT 'metier'
    CHECK (source IN ('metier', 'archivizai'));

-- Lue par tous pour la base métier ; par les admins seulement pour archivizai
DROP POLICY api_read ON semantic_descriptions;
CREATE POLICY api_read ON semantic_descriptions FOR SELECT TO rag_api
    USING (source = 'metier' OR (SELECT rag_is_admin()));
DROP POLICY api_read ON semantic_entries;
CREATE POLICY api_read ON semantic_entries FOR SELECT TO rag_api
    USING (source = 'metier' OR (SELECT rag_is_admin()));
