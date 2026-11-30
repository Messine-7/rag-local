"""Droits SQL par groupe (phase 6.2) : table sql_grants (migration 009), routes
/admin/sql/tables et /admin/groups/{id}/tables/{table}, liste des tables d'un appelant
(app.metier.allowed_tables).

Base métier de test : celle de test_metier.py (tables produit et salaire).
"""

import asyncio
import hashlib
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.config import get_settings
from app.metier import allowed_tables
from conftest import API_DB_PASSWORD, login_headers
from test_metier import metier  # noqa: F401  (fixture)


@pytest.fixture
def setup(anon_client, admin_headers, metier, monkeypatch):  # noqa: F811
    """API reliée à la base métier de test ; bob dans le groupe « ventes », carol sans groupe."""
    monkeypatch.setenv("METIER_DATABASE_URL", metier["query"])
    get_settings.cache_clear()
    c = anon_client
    users = {}
    for name in ("bob", "carol"):
        users[name] = c.post(
            "/admin/users",
            json={"username": name, "password": f"mot-de-passe-{name}"},
            headers=admin_headers,
        ).json()
    group = c.post("/admin/groups", json={"name": "ventes"}, headers=admin_headers).json()
    c.put(f"/admin/groups/{group['id']}/members/{users['bob']['id']}", headers=admin_headers)
    return {
        "admin": admin_headers,
        "bob": login_headers(c, "bob", "mot-de-passe-bob"),
        "carol": login_headers(c, "carol", "mot-de-passe-carol"),
        "group": group,
        "metier": metier,
    }


def tables_of(db_url: str, business: dict[str, str], headers: dict[str, str], *, is_admin=False):
    """allowed_tables() comme l'API l'appellera : connexion rag_api avec le jeton de
    l'appelant, et connexion de metier_query à la base métier."""
    token = headers["Authorization"].removeprefix("Bearer ")

    async def main() -> list[str]:
        rag_url = make_conninfo(db_url, user="rag_api", password=API_DB_PASSWORD)
        async with (
            await psycopg.AsyncConnection.connect(rag_url) as rag,
            await psycopg.AsyncConnection.connect(business["query"], autocommit=True) as conn,
        ):
            await rag.execute(
                "SELECT set_config('app.token_hash', %s, true)",
                (hashlib.sha256(token.encode()).hexdigest(),),
            )
            return await allowed_tables(rag, conn, is_admin=is_admin)

    return asyncio.run(main())


def grant(c, s: dict[str, Any], table: str, headers=None):
    return c.put(f"/admin/groups/{s['group']['id']}/tables/{table}", headers=headers or s["admin"])


# --- Routes d'administration ------------------------------------------------------------


def test_admin_lists_business_tables(anon_client, setup):
    response = anon_client.get("/admin/sql/tables", headers=setup["admin"])
    assert response.status_code == 200, response.text
    assert [(t["table"], t["ready"], t["groups"]) for t in response.json()] == [
        ("produit", True, []),
        ("salaire", True, []),
    ]


def test_grant_table_to_group(anon_client, setup, sql):
    response = grant(anon_client, setup, "produit")
    assert response.status_code == 200, response.text
    assert response.json()["tables"] == ["produit"]
    assert grant(anon_client, setup, "produit").json()["tables"] == ["produit"]  # idempotent
    listed = {
        t["table"]: t["groups"]
        for t in anon_client.get("/admin/sql/tables", headers=setup["admin"]).json()
    }
    assert listed == {"produit": ["ventes"], "salaire": []}
    groups = anon_client.get("/admin/groups", headers=setup["admin"]).json()
    assert groups[0]["tables"] == ["produit"]
    traced = sql(
        "SELECT detail FROM access_log WHERE action = 'admin' AND detail->>'op' = 'sql_grant'"
    )
    assert traced[-1][0] == {
        "op": "sql_grant",
        "group_id": setup["group"]["id"],
        "table": "produit",
    }


def test_revoke_table(anon_client, setup):
    grant(anon_client, setup, "produit")
    url = f"/admin/groups/{setup['group']['id']}/tables/produit"
    response = anon_client.delete(url, headers=setup["admin"])
    assert response.status_code == 200, response.text
    assert response.json()["tables"] == []
    assert anon_client.delete(url, headers=setup["admin"]).status_code == 404


def test_unknown_table_or_group(anon_client, setup):
    assert grant(anon_client, setup, "employe").status_code == 404
    assert (
        anon_client.put("/admin/groups/999/tables/produit", headers=setup["admin"]).status_code
        == 404
    )


def test_table_without_role_cannot_be_granted(anon_client, setup, sql):
    with psycopg.connect(setup["metier"]["owner"], autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS fournisseur; CREATE TABLE fournisseur (id int)")
        conn.execute("DROP ROLE IF EXISTS metier_t_fournisseur")
    try:
        listed = anon_client.get("/admin/sql/tables", headers=setup["admin"]).json()
        assert {t["table"]: t["ready"] for t in listed}["fournisseur"] is False
        response = grant(anon_client, setup, "fournisseur")
        assert response.status_code == 409
        assert "metier-roles" in response.json()["detail"]
    finally:
        with psycopg.connect(setup["metier"]["owner"], autocommit=True) as conn:
            conn.execute("DROP TABLE fournisseur")


def test_reserved_to_admins(anon_client, setup):
    bob = setup["bob"]
    assert anon_client.get("/admin/sql/tables", headers=bob).status_code == 403
    assert grant(anon_client, setup, "produit", headers=bob).status_code == 403


def test_group_deletion_removes_its_tables(anon_client, setup, sql):
    grant(anon_client, setup, "produit")
    anon_client.delete(f"/admin/groups/{setup['group']['id']}", headers=setup["admin"])
    assert sql("SELECT count(*) FROM sql_grants") == [(0,)]


def test_without_business_database(anon_client, admin_headers, sql, monkeypatch):
    """Sans base métier : la liste répond 503, mais un droit peut toujours être retiré."""
    monkeypatch.setenv("METIER_DATABASE_URL", "")
    get_settings.cache_clear()
    group = anon_client.post("/admin/groups", json={"name": "g"}, headers=admin_headers).json()
    sql("INSERT INTO sql_grants (group_id, table_name) VALUES (%s, 'disparue')", (group["id"],))
    assert anon_client.get("/admin/sql/tables", headers=admin_headers).status_code == 503
    response = anon_client.delete(
        f"/admin/groups/{group['id']}/tables/disparue", headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["tables"] == []


# --- Tables d'un appelant ---------------------------------------------------------------


def test_allowed_tables_are_those_of_the_groups(anon_client, setup, db_url):
    grant(anon_client, setup, "produit")
    assert tables_of(db_url, setup["metier"], setup["bob"]) == ["produit"]
    assert tables_of(db_url, setup["metier"], setup["carol"]) == []


def test_admin_has_every_table(setup, db_url):
    assert tables_of(db_url, setup["metier"], setup["admin"], is_admin=True) == [
        "produit",
        "salaire",
    ]


def test_union_of_groups(anon_client, setup, db_url):
    grant(anon_client, setup, "produit")
    other = anon_client.post("/admin/groups", json={"name": "rh"}, headers=setup["admin"]).json()
    bob_id = next(
        u["id"]
        for u in anon_client.get("/admin/users", headers=setup["admin"]).json()
        if u["username"] == "bob"
    )
    anon_client.put(f"/admin/groups/{other['id']}/members/{bob_id}", headers=setup["admin"])
    anon_client.put(f"/admin/groups/{other['id']}/tables/salaire", headers=setup["admin"])
    assert tables_of(db_url, setup["metier"], setup["bob"]) == ["produit", "salaire"]


def test_dropped_table_is_no_longer_allowed(anon_client, setup, db_url, sql):
    """Un droit sur une table supprimée de la base métier reste listé, mais ne sert plus."""
    sql(
        "INSERT INTO sql_grants (group_id, table_name) VALUES (%s, 'produit'), (%s, 'disparue')",
        (setup["group"]["id"], setup["group"]["id"]),
    )
    assert tables_of(db_url, setup["metier"], setup["bob"]) == ["produit"]


# --- Row-Level Security, directement dans Postgres --------------------------------------


def test_api_role_cannot_grant_without_being_admin(setup, db_url):
    token = setup["bob"]["Authorization"].removeprefix("Bearer ")
    url = make_conninfo(db_url, user="rag_api", password=API_DB_PASSWORD)
    with psycopg.connect(url) as conn:
        conn.execute(
            "SELECT set_config('app.token_hash', %s, true)",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        assert conn.execute("SELECT count(*) FROM sql_grants").fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO sql_grants (group_id, table_name) VALUES (%s, 'salaire')",
                (setup["group"]["id"],),
            )


def test_no_token_no_table(anon_client, setup, db_url):
    grant(anon_client, setup, "produit")
    url = make_conninfo(db_url, user="rag_api", password=API_DB_PASSWORD)
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT rag_sql_tables()").fetchone() == ([],)


def test_table_name_length_is_checked(setup, sql):
    with pytest.raises(psycopg.errors.CheckViolation):
        sql(
            "INSERT INTO sql_grants (group_id, table_name) VALUES (%s, %s)",
            (setup["group"]["id"], "t" * 55),
        )
