"""Rôle rag_readonly (migration 003) : lecture sans écriture, secrets exclus.

Base de test : voir conftest.py (ignorés sans TEST_DATABASE_URL).
"""

import psycopg
import pytest


@pytest.fixture
def as_reader(anon_client, db_url):
    """Exécute une requête sous le rôle rag_readonly (SET ROLE, dans une transaction annulée)."""

    def run(statement: str):
        with psycopg.connect(db_url) as conn:
            conn.execute("SET ROLE rag_readonly")
            try:
                return conn.execute(statement).fetchall()
            finally:
                conn.rollback()

    return run


def test_reader_can_read_documents_and_users(as_reader):
    assert as_reader("SELECT count(*) FROM documents") == [(0,)]
    assert as_reader("SELECT count(*) FROM chunks") == [(0,)]
    assert as_reader("SELECT id, username, is_admin FROM users") == []


def test_reader_can_select_star_from_users_public(as_reader, sql):
    """Vue users_public (migration 011) : « SELECT * » de DBeaver, sans password_hash."""
    sql("INSERT INTO users (username, password_hash) VALUES ('bob', 'secret')")
    rows = as_reader("SELECT * FROM users_public")
    assert [row[1] for row in rows] == ["bob"]
    assert "secret" not in rows[0]
    columns = as_reader(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'users_public'"
    )
    assert "password_hash" not in {c for (c,) in columns}


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT password_hash FROM users",
        "SELECT * FROM users",  # comprend password_hash
        "SELECT token_hash FROM tokens",
        "INSERT INTO collections (name) VALUES ('pirate')",
        "DELETE FROM documents",
        "DROP TABLE chunks",
    ],
)
def test_reader_cannot_see_secrets_or_write(as_reader, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_reader(statement)
