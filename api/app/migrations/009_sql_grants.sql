-- Phase 6.2 : droits SQL par groupe. Quelles tables de la base métier chaque groupe peut
-- interroger (Text-to-SQL), comme collection_grants pour les collections.
--
-- La base métier est une autre base (app/metier.py) : pas de clé étrangère possible vers ses
-- tables. L'API vérifie qu'une table existe (et a son rôle metier_t_<table>) avant de
-- l'accorder ; un droit sur une table supprimée depuis reste listé, et peut être retiré.
--
-- Cette table ne fait que décrire les droits : ce sont les GRANT du rôle jetable de chaque
-- requête (app.metier.run_query) que Postgres applique dans la base métier.

CREATE TABLE sql_grants (
    group_id   bigint NOT NULL REFERENCES groups (id) ON DELETE CASCADE,
    -- 54 octets au plus : le rôle metier_t_<table> doit tenir dans les 63 de Postgres
    table_name text NOT NULL CHECK (octet_length(table_name) BETWEEN 1 AND 54),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (group_id, table_name)
);

-- Tables de la base métier accordées à l'appelant : union de ses groupes. Vide sans jeton
-- valable. Les admins ne passent pas par cette fonction (toutes les tables, app.metier).
CREATE FUNCTION rag_sql_tables() RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT coalesce(array_agg(DISTINCT s.table_name ORDER BY s.table_name), '{}')
    FROM group_members m JOIN sql_grants s ON s.group_id = m.group_id
    WHERE m.user_id = rag_current_user_id()
$$;
REVOKE EXECUTE ON FUNCTION rag_sql_tables() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION rag_sql_tables() TO rag_api;

GRANT SELECT, INSERT, DELETE ON sql_grants TO rag_api;

-- Réservé aux admins, comme les autres droits ; rag_readonly lit tout (privilèges par défaut
-- de la migration 003 pour SELECT)
ALTER TABLE sql_grants ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_admin ON sql_grants FOR ALL TO rag_api
    USING ((SELECT rag_is_admin())) WITH CHECK ((SELECT rag_is_admin()));
CREATE POLICY readonly_all ON sql_grants FOR SELECT TO rag_readonly USING (true);
