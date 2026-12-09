-- Titre du document dans l'index : un PDF qui ne nomme pas son sujet (CV exporté de LinkedIn
-- sans le nom de la personne, par exemple) restait introuvable par son nom, présent seulement
-- dans le nom du fichier. Chaque chunk garde désormais ce titre (nom du fichier sans
-- extension) : la recherche plein texte le lit avec le contenu, et le worker le place en tête
-- du texte vectorisé.

ALTER TABLE chunks ADD COLUMN doc_title text NOT NULL DEFAULT '';
UPDATE chunks c SET doc_title = regexp_replace(d.filename, '\.pdf$', '', 'i')
FROM documents d WHERE d.id = c.document_id;

-- Une colonne générée ne se redéfinit pas : on la remplace, avec son index
DROP INDEX chunks_content_tsv_idx;
ALTER TABLE chunks DROP COLUMN content_tsv;
ALTER TABLE chunks ADD COLUMN content_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('french', doc_title || E'\n\n' || content)) STORED;
CREATE INDEX chunks_content_tsv_idx ON chunks USING gin (content_tsv);

-- Embeddings à refaire avec le titre : chaque document prêt repasse par le worker (il reste
-- interrogeable entre-temps, ses chunks n'étant remplacés qu'à la fin, en une transaction)
INSERT INTO jobs (document_id) SELECT id FROM documents WHERE status = 'ready';
