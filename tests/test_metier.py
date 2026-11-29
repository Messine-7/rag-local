"""Base métier (phase 6.1) : rôles par table et rôle jetable par requête (app.metier).

Base « metier_test » sur le serveur de TEST_DATABASE_URL, avec deux petites tables : produit
(autorisée dans les tests) et salaire (interdite). Pas de Chinook ici : la CI n'a pas besoin
du réseau. Ces tests vérifient que c'est Postgres qui refuse, quelle que soit la requête.
"""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.audit import record
from app.config import load_settings
from app.db import migrate
from app.metier import (
    CHINOOK_SHA256,
    QUERY_ROLE,
    READER_ROLE,
    QueryDenied,
    QueryFailed,
    QueryTimeout,
    UnknownTable,
    business_tables,
    chinook_script,
    fetch_chinook,
    new_grant,
    owner_url,
    run_query,
    set_query_password,
    setup_roles,
    table_role,
)

METIER_DB = "metier_test"
METIER_PASSWORD = "testmetier"

SCHEMA = """
DROP TABLE IF EXISTS produit, salaire;
CREATE TABLE produit (id int PRIMARY KEY, nom text NOT NULL, prix numeric(10, 2) NOT NULL);
INSERT INTO produit VALUES (1, 'Guitare', 499.00), (2, 'Batterie', 899.00), (3, 'Micro', 99.90);
CREATE TABLE salaire (employe text NOT NULL, montant int NOT NULL);
INSERT INTO salaire VALUES ('Nancy', 5200), ('Steve', 3900);
"""


def arun(url: str, make: Callable[[psycopg.AsyncConnection], Coroutine[Any, Any, Any]]) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            return await make(conn)

    return asyncio.run(main())


@pytest.fixture
def metier(db_url) -> dict[str, str]:
    """Base métier de test prête : tables, rôles de tables, metier_query avec mot de passe.
    Renvoie les connexions du propriétaire (owner) et de metier_query (query)."""

    async def prepare_rag(conn: psycopg.AsyncConnection) -> None:
        await migrate(conn)  # migration 008 : rôle metier_query
        await set_query_password(conn, METIER_PASSWORD)

    with psycopg.connect(db_url, autocommit=True) as conn:
        asyncio.run(_with_async(db_url, prepare_rag))
        if (
            conn.execute("SELECT FROM pg_database WHERE datname = %s", (METIER_DB,)).fetchone()
            is None
        ):
            conn.execute(f"CREATE DATABASE {METIER_DB}")
    owner = make_conninfo(db_url, dbname=METIER_DB)
    with psycopg.connect(owner, autocommit=True) as conn:
        conn.execute(SCHEMA)
    arun(owner, _setup_and_commit)
    query = make_conninfo(db_url, dbname=METIER_DB, user=QUERY_ROLE, password=METIER_PASSWORD)
    return {"owner": owner, "query": query}


async def _with_async(url: str, make: Callable[[psycopg.AsyncConnection], Coroutine]) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await make(conn)


async def _setup_and_commit(conn: psycopg.AsyncConnection) -> list[str]:
    tables = await setup_roles(conn)
    await conn.commit()
    return tables


def query_as(metier: dict[str, str], tables: list[str], query: str, **kwargs: Any) -> Any:
    grant = new_grant(tables)
    options = {"max_rows": 100, "timeout_ms": 2000} | kwargs
    return arun(metier["query"], lambda conn: run_query(conn, grant, query, **options))


def role_exists(metier: dict[str, str], role: str) -> bool:
    with psycopg.connect(metier["owner"]) as conn:
        return (
            conn.execute("SELECT FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None
        )


# --- Rôles de tables -----------------------------------------------------------------------


def test_setup_creates_one_role_per_table(metier):
    tables = arun(metier["owner"], _setup_and_commit)  # relancé : sans effet sur l'existant
    assert tables == ["produit", "salaire"]
    with psycopg.connect(metier["owner"]) as conn:
        rows = conn.execute(
            "SELECT r.rolname, m.admin_option, m.inherit_option, m.set_option"
            " FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
            " JOIN pg_roles q ON q.oid = m.member"
            " WHERE q.rolname = %s AND r.rolname IN ('metier_t_produit', 'metier_t_salaire')"
            " ORDER BY 1",
            (QUERY_ROLE,),
        ).fetchall()
    # metier_query peut accorder les rôles de tables, sans en avoir les droits ni s'en servir
    assert rows == [
        ("metier_t_produit", True, False, False),
        ("metier_t_salaire", True, False, False),
    ]


def test_query_role_has_no_rights_of_its_own(metier):
    """Même si le SQL généré revenait au rôle de connexion, il ne lirait rien."""
    with psycopg.connect(metier["query"]) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM produit")


def test_sql_client_reads_everything_and_writes_nothing(metier):
    """Un compte create-db-reader (membre de rag_readonly) lit toute la base métier."""
    with psycopg.connect(metier["owner"], autocommit=True) as conn:
        conn.execute("DROP ROLE IF EXISTS lecteur_test")
        conn.execute(f"CREATE ROLE lecteur_test LOGIN PASSWORD 'lecteur1' IN ROLE {READER_ROLE}")
    reader = make_conninfo(metier["owner"], user="lecteur_test", password="lecteur1")
    try:
        with psycopg.connect(reader) as conn:
            assert conn.execute("SELECT count(*) FROM produit").fetchone() == (3,)
            assert conn.execute("SELECT count(*) FROM salaire").fetchone() == (2,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("DELETE FROM produit")
    finally:
        with psycopg.connect(metier["owner"], autocommit=True) as conn:
            conn.execute("DROP ROLE lecteur_test")


# --- Rôle jetable ---------------------------------------------------------------------------


def test_allowed_table_is_readable(metier):
    result = query_as(metier, ["produit"], "SELECT nom, prix FROM produit ORDER BY id")
    assert result.columns == ["nom", "prix"]
    assert [r[0] for r in result.rows] == ["Guitare", "Batterie", "Micro"]
    assert result.truncated is False


def test_forbidden_table_is_refused_by_postgres(metier):
    with pytest.raises(QueryDenied, match="salaire"):
        query_as(metier, ["produit"], "SELECT * FROM salaire")


def test_union_of_tables(metier):
    """Utilisateur de plusieurs groupes : le rôle jetable reçoit toutes ses tables."""
    result = query_as(metier, ["produit", "salaire"], "SELECT count(*) FROM produit, salaire")
    assert result.rows == [(6,)]


def test_sql_hidden_in_a_string_is_refused(metier):
    """Un parseur ne voit pas la table dans la chaîne ; Postgres, si."""
    with pytest.raises(QueryDenied):
        query_as(
            metier, ["produit"], "SELECT query_to_xml('SELECT * FROM salaire', true, false, '')"
        )


def test_no_table_means_nothing_readable(metier):
    with pytest.raises(QueryDenied):
        query_as(metier, [], "SELECT * FROM produit")


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM produit",
        "UPDATE produit SET prix = 0",
        "INSERT INTO produit VALUES (9, 'x', 1)",
        "CREATE TABLE piege (id int)",
        "CREATE ROLE piege",
    ],
)
def test_writes_are_refused(metier, statement):
    with pytest.raises(QueryDenied):
        query_as(metier, ["produit"], statement)
    assert query_as(metier, ["produit"], "SELECT count(*) FROM produit").rows == [(3,)]


def test_only_one_statement(metier):
    with pytest.raises(QueryFailed):
        query_as(metier, ["produit"], "SELECT 1; SELECT * FROM salaire")


def test_percent_sign_is_not_a_parameter(metier):
    result = query_as(metier, ["produit"], "SELECT nom FROM produit WHERE nom LIKE '%ar%'")
    assert result.rows == [("Guitare",)]


def test_rows_are_capped(metier):
    result = query_as(metier, ["produit"], "SELECT id FROM produit ORDER BY id", max_rows=2)
    assert result.rows == [(1,), (2,)]
    assert result.truncated is True


def test_timeout(metier):
    with pytest.raises(QueryTimeout):
        query_as(metier, ["produit"], "SELECT pg_sleep(2)", timeout_ms=100)


def test_sql_error_is_reported(metier):
    with pytest.raises(QueryFailed, match="colonne_inconnue"):
        query_as(metier, ["produit"], "SELECT colonne_inconnue FROM produit")


def test_unknown_table(metier):
    with pytest.raises(UnknownTable):
        query_as(metier, ["table_inexistante"], "SELECT 1")


def test_temporary_role_disappears(metier):
    """Le ROLLBACK annule CREATE ROLE et GRANT : rien ne reste, que la requête réussisse ou non."""
    for statement in ("SELECT * FROM produit", "SELECT * FROM salaire"):
        grant = new_grant(["produit"])
        try:
            arun(
                metier["query"],
                lambda conn, g=grant, s=statement: run_query(
                    conn, g, s, max_rows=10, timeout_ms=2000
                ),
            )
        except QueryDenied:
            pass
        assert not role_exists(metier, grant.role)


def test_role_cannot_be_changed_back_by_the_query(metier):
    """set_config('role', …) dans la requête : annulé avec la transaction, la connexion
    revient à metier_query sans droits."""
    query_as(metier, ["produit"], "SELECT set_config('role', 'none', false)")
    with psycopg.connect(metier["query"]) as conn:
        assert conn.execute("SELECT current_user").fetchone() == (QUERY_ROLE,)


# --- Journal d'accès --------------------------------------------------------------------------


def test_temporary_grant_is_traced_in_access_log(db_url, sql):
    """Action « sql » (migration 008) : rôle jetable et tables accordées, avant exécution."""
    grant = new_grant(["salaire", "produit", "produit"])
    assert grant.role.startswith("metier_q_")
    assert grant.trace() == {"temp_role": grant.role, "tables_granted": ["produit", "salaire"]}

    async def write(conn: psycopg.AsyncConnection) -> None:
        await migrate(conn)
        await record(conn, "sql", user_id=None, detail=grant.trace())

    asyncio.run(_with_async(db_url, write))
    rows = sql(
        "SELECT detail FROM access_log WHERE action = 'sql' AND detail->>'temp_role' = %s",
        (grant.role,),
    )
    assert rows == [({"temp_role": grant.role, "tables_granted": ["produit", "salaire"]},)]


# --- Sans base ----------------------------------------------------------------------------------


def test_table_role_name():
    assert table_role("invoice_line") == "metier_t_invoice_line"
    with pytest.raises(UnknownTable):
        table_role("x" * 60)


def test_owner_url_uses_the_business_database_name():
    url = owner_url(
        "postgresql://rag:secret@db:5432/rag", "postgresql://metier_query:pw@db:5432/metier"
    )
    assert "dbname=metier" in url and "user=rag" in url and "password=secret" in url


def test_chinook_script_without_database_commands():
    script = (
        "DROP DATABASE IF EXISTS chinook;\nCREATE DATABASE chinook;\n"
        "\\c chinook;\nCREATE TABLE a (id int);\n"
    )
    assert chinook_script(script).strip() == "CREATE TABLE a (id int);"


def test_fetch_chinook_rejects_another_file(tmp_path):
    other = tmp_path / "Chinook_PostgreSql.sql"
    other.write_text("CREATE TABLE piege (id int);", encoding="utf-8")
    with pytest.raises(ValueError, match=CHINOOK_SHA256):
        fetch_chinook(other)


def test_metier_settings_defaults():
    settings = load_settings({})
    assert settings.metier_database_url == ""
    assert settings.sql_max_rows == 200
    assert settings.sql_timeout_ms == 5000


def test_business_tables_lists_the_public_schema(metier):
    assert arun(metier["owner"], business_tables) == ["produit", "salaire"]
