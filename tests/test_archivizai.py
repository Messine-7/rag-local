"""Base archivizai (app.archivizai) : admins seulement, lecture seule, couche sémantique à part.

La base de test metier_test (produit, salaire) joue le rôle d'archivizai, avec le compte
propriétaire, superutilisateur comme en production : c'est le cas le plus risqué.
"""

import asyncio

import httpx
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from app import archivizai
from app.config import get_settings
from app.main import app
from app.metier import QueryDenied, QueryFailed, QueryTimeout
from app.routes_archivizai import media_client
from app.text_to_sql import InvalidQuery, validate
from test_metier import metier  # noqa: F401  (fixture)
from test_routing import FakeLLM, ask_auto, fake_llm  # noqa: F401  (fixtures)
from test_text_to_sql import ask_sql, sql_log, world  # noqa: F401  (fixtures)

PAID = "SELECT employe, montant FROM salaire ORDER BY montant DESC LIMIT 1"


@pytest.fixture
def linked(world, metier, monkeypatch):  # noqa: F811
    info = conninfo_to_dict(metier["owner"])
    monkeypatch.setenv("ARCHIVIZAI_HOST", str(info["host"]))
    monkeypatch.setenv("ARCHIVIZAI_PORT", str(info.get("port") or 5432))
    monkeypatch.setenv("ARCHIVIZAI_DB", str(info["dbname"]))
    monkeypatch.setenv("ARCHIVIZAI_USER", str(info["user"]))
    monkeypatch.setenv("ARCHIVIZAI_PASSWORD", str(info["password"]))
    get_settings.cache_clear()
    return world


def run(query: str, timeout_ms: int = 2000):
    async def main():
        async with archivizai.connection(get_settings()) as conn:
            return await archivizai.run_query(conn, query, max_rows=10, timeout_ms=timeout_ms)

    return asyncio.run(main())


# --- Lecture seule ------------------------------------------------------------------------


def test_reads_every_table(linked):
    assert run("SELECT count(*) FROM salaire").rows == [(2,)]


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM produit RETURNING id",
        "WITH x AS (DELETE FROM produit RETURNING id) SELECT * FROM x",
        "SELECT pg_read_file('postgresql.conf')",  # réservé aux superutilisateurs
    ],
)
def test_a_superuser_account_cannot_write_nor_use_its_powers(linked, metier, query):  # noqa: F811
    with pytest.raises(QueryDenied):
        run(query)
    with psycopg.connect(metier["owner"]) as conn:
        assert conn.execute("SELECT count(*) FROM produit").fetchone() == (3,)


def test_timeout(linked):
    with pytest.raises(QueryTimeout):
        run("SELECT pg_sleep(5)", timeout_ms=100)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT query_to_xml('SELECT 1', true, true, '')",  # SQL caché dans une chaîne
        "SELECT set_config('role', 'postgres', true)",  # reprendre le rôle superutilisateur
        # Lisible avec pg_read_all_data : c'est validate qui l'arrête
        "SELECT rolpassword FROM pg_authid",
        "SELECT rolpassword FROM pg_catalog.pg_authid",
    ],
)
def test_refused_before_execution(query):
    with pytest.raises(InvalidQuery):
        validate(
            query,
            ["produit"],
            max_rows=10,
            forbidden=archivizai.FORBIDDEN_FUNCTIONS,
        )


# --- Secrets masqués ------------------------------------------------------------------------


@pytest.fixture
def secrets(linked, metier):  # noqa: F811
    with psycopg.connect(metier["owner"], autocommit=True) as conn:
        conn.execute(
            "DROP TABLE IF EXISTS users_user, authtoken_token;"
            "CREATE TABLE users_user (id int, username text, email text, password text);"
            "INSERT INTO users_user VALUES (1, 'nancy', 'nancy@exemple.fr', 'HACHAGE');"
            "CREATE TABLE authtoken_token (key text, user_id int);"
            "INSERT INTO authtoken_token VALUES ('JETON', 1)"
        )
        yield linked
        conn.execute("DROP TABLE users_user, authtoken_token")


def masked(query: str):
    """Comme /ask : tables visibles, masque, vérification, exécution."""

    async def main():
        async with archivizai.connection(get_settings()) as conn:
            names = [t.name for t in await archivizai.tables(conn)]
            mask = await archivizai.load_mask(conn)
            valid = validate(
                query,
                names,
                max_rows=10,
                forbidden=archivizai.FORBIDDEN_FUNCTIONS,
                reserved=mask.relations,
                visible=mask.columns,
            )
            return await archivizai.run_query(conn, valid.sql, max_rows=10, timeout_ms=2000)

    return asyncio.run(main())


@pytest.mark.parametrize(
    "query",
    [
        "SELECT username, email FROM users_user",
        "SELECT u.username, u.email FROM users_user AS u WHERE u.id = 1",
        "SELECT username, email FROM public.users_user",
        "WITH x AS (SELECT * FROM users_user) SELECT username, email FROM x",
        "SELECT u.username, u.email FROM produit p LEFT JOIN users_user u ON u.id = p.id"
        " WHERE p.id = 1",
    ],
)
def test_names_and_emails_stay_readable(secrets, query):
    assert masked(query).rows == [("nancy", "nancy@exemple.fr")]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM users_user",
        "SELECT u.* FROM users_user u",
        "SELECT u FROM users_user u",
        "SELECT to_jsonb(u) FROM users_user u",
        "SELECT row_to_json(users_user) FROM users_user",
        "WITH x AS (SELECT * FROM users_user) SELECT * FROM x",
        "SELECT * FROM (produit p JOIN users_user u ON u.id = p.id)",
        "SELECT * FROM produit p, LATERAL (SELECT * FROM users_user) u",
        "SELECT username FROM users_user UNION SELECT to_jsonb(u)::text FROM users_user u",
    ],
)
def test_the_password_never_comes_out(secrets, query):
    result = masked(query)
    assert result.rows and "HACHAGE" not in str(result.rows)
    assert "nancy" in str(result.rows)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT password FROM users_user",
        "SELECT username FROM users_user WHERE password LIKE 'H%'",
        "SELECT * FROM authtoken_token",
        "SELECT * FROM public.authtoken_token",
        'SELECT * FROM "authtoken_token"',
        "SELECT * FROM AUTHTOKEN_TOKEN",
        # Un WITH du même nom que la table cacherait sa lecture
        "WITH authtoken_token AS (SELECT * FROM authtoken_token) SELECT * FROM authtoken_token",
        "WITH users_user AS (SELECT * FROM users_user) SELECT * FROM users_user",
        "WITH pg_authid AS (SELECT * FROM pg_authid) SELECT * FROM pg_authid",
        "SELECT table_to_xml('users_user', true, true, '')",
    ],
)
def test_secrets_are_refused(secrets, query):
    with pytest.raises((InvalidQuery, QueryFailed)):
        masked(query)


def test_secrets_hidden_from_the_model_and_the_page(anon_client, secrets, fake_llm):  # noqa: F811
    fake_llm.sql = ["SELECT * FROM users_user"]
    r = ask_sql(anon_client, secrets["admin"], "Qui ?", collections=["archivizai"])
    assert "nancy@exemple.fr" in r.text and "HACHAGE" not in r.text
    prompt = fake_llm.generations[0][0]["content"]
    assert "email text" in prompt and "password" not in prompt and "authtoken" not in prompt
    for path in ("/admin/semantic", "/admin/semantic/preview"):
        page = anon_client.get(f"{path}?source=archivizai", headers=secrets["admin"]).text
        assert "users_user" in page and "password" not in page and "authtoken" not in page


def test_sql_context_only_for_archivizai(anon_client, linked, fake_llm):  # noqa: F811
    fake_llm.sql = ["SELECT nom FROM produit", "SELECT nom FROM produit"]
    ask_sql(anon_client, linked["bob"])
    ask_sql(anon_client, linked["admin"], collections=["archivizai"])
    prompts = [m[0]["content"] for m in fake_llm.generations]
    assert archivizai.SQL_CONTEXT not in prompts[0] and archivizai.SQL_CONTEXT in prompts[1]


# --- Questions ----------------------------------------------------------------------------


def test_collection_archivizai_for_an_admin(anon_client, linked, fake_llm, sql):  # noqa: F811
    fake_llm.sql = [PAID]
    r = ask_sql(anon_client, linked["admin"], "Qui gagne le plus ?", collections=["archivizai"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "sql" and body["sql"]["source"] == "archivizai"
    assert body["sql"]["rows"] == [["Nancy", 5200]]
    [traced] = sql_log(sql)
    assert traced["source"] == "archivizai" and traced["tables_read"] == ["salaire"]


def test_auto_mode_sends_an_admin_to_archivizai(anon_client, linked, fake_llm):  # noqa: F811
    fake_llm.route_text, fake_llm.sql = "archivizai", [PAID]
    body = ask_auto(anon_client, linked["admin"], "Dans Archivizai, qui gagne le plus ?")
    assert body["route"]["chosen"] == "archivizai" and body["sql"]["source"] == "archivizai"
    assert "Tables d'archivizai" in fake_llm.routes[0][0]["content"]


def test_an_ordinary_user_never_reaches_it(anon_client, linked, fake_llm):  # noqa: F811
    # Même si le modèle répond « archivizai », même en nommant la collection
    fake_llm.route_text, fake_llm.sql = "archivizai", [PAID, PAID]
    body = ask_auto(anon_client, linked["bob"], "Dans Archivizai, qui gagne le plus ?")
    assert body["sql"] is None or body["sql"]["source"] == "metier"
    assert "Nancy" not in str(body)
    assert not any("archivizai" in m[0]["content"] for m in fake_llm.routes)
    body = ask_auto(anon_client, linked["bob"], "Qui gagne le plus ?", collections=["archivizai"])
    assert body["mode"] == "rag" and body["sql"] is None
    # Mode sql : la base métier, avec ses droits
    fake_llm.sql = [PAID, PAID]
    r = ask_sql(anon_client, linked["bob"], "Qui gagne le plus ?", collections=["archivizai"])
    assert "Nancy" not in r.text


def test_unreachable_database_does_not_break_auto_mode(
    anon_client,
    linked,
    fake_llm,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setenv("ARCHIVIZAI_PORT", "1")
    get_settings.cache_clear()
    fake_llm.route_text, fake_llm.sql = "base", ["SELECT nom FROM produit"]
    assert ask_auto(anon_client, linked["admin"])["mode"] in ("sql", "rag")


# --- Images -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../secret.jpg",
        "generated/../x.jpg",
        "generated/a/b.jpg",
        "/generated/a.jpg",
        "https://exemple.fr/a.jpg",
        "generated/a.jpg?x=1",
        "generated/%2e%2e.jpg",
        "generated/a.svg",
        "profile/a.jpg",
        "generated/a.jpg\n",
    ],
)
def test_only_expected_image_paths(path):
    assert archivizai.is_image("generated/generated_1.jpg")
    assert archivizai.is_image("original/source_image_nuJ1wd4.png")
    assert not archivizai.is_image(path)


@pytest.fixture
def media(linked, monkeypatch):
    """Faux site d'images : generated/ok.jpg existe, page.jpg renvoie du HTML."""
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.path.endswith("/ok.jpg"):
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"JPEG")
        if request.url.path.endswith("/page.jpg"):
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<script>")
        return httpx.Response(404)

    monkeypatch.setenv("ARCHIVIZAI_MEDIA_URL", "https://images.test/media/")
    get_settings.cache_clear()
    app.dependency_overrides[media_client] = lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )
    yield asked
    app.dependency_overrides.pop(media_client, None)


def test_image_proxy(anon_client, linked, media):
    def get(path, who="admin"):
        return anon_client.get(
            "/admin/archivizai/image", params={"path": path}, headers=linked[who]
        )

    r = get("generated/ok.jpg")
    assert r.status_code == 200 and r.content == b"JPEG"
    assert r.headers["content-type"] == "image/jpeg"
    assert "private" in r.headers["cache-control"]
    assert media == ["https://images.test/media/generated/ok.jpg"]
    assert get("generated/absente.jpg").status_code == 404
    assert get("generated/page.jpg").status_code == 502  # pas une image : jamais relayée
    asked = len(media)
    assert get("../secret.jpg").status_code == 400
    assert get("generated/ok.jpg", "bob").status_code == 403
    assert len(media) == asked  # refusées sans rien demander au site


def test_answer_knows_that_images_are_shown(anon_client, linked, fake_llm):  # noqa: F811
    fake_llm.sql = ["SELECT 'generated/ok.jpg' AS image FROM produit LIMIT 1"]
    r = ask_sql(anon_client, linked["admin"], "Montre une image", collections=["archivizai"])
    assert r.json()["sql"]["rows"] == [["generated/ok.jpg"]]
    assert archivizai.IMAGES_HINT in fake_llm.answers[0][0]["content"]


# --- Couche sémantique ----------------------------------------------------------------------


def test_semantic_layers_are_separate(anon_client, linked, fake_llm, sql):  # noqa: F811
    c, admin = anon_client, linked["admin"]
    url = "/admin/semantic/entries?source=archivizai"
    entry = {"kind": "rule", "term": "secret", "definition": "règle archivizai", "tables": []}
    created = c.post(url, json=entry, headers=admin)
    assert created.status_code == 201, created.text
    try:
        layer = c.get("/admin/semantic?source=archivizai", headers=admin).json()
        assert [e["term"] for e in layer["entries"]] == ["secret"]
        assert all(t["ready"] for t in layer["tables"])
        terms = [e["term"] for e in c.get("/admin/semantic", headers=admin).json()["entries"]]
        assert "secret" not in terms

        c.put(
            "/admin/semantic/descriptions?source=archivizai",
            json={"table": "produit", "column": "prix", "description": "prix archivizai"},
            headers=admin,
        )
        preview = c.get("/admin/semantic/preview?source=archivizai", headers=admin).json()
        assert "prix archivizai" in preview["schema"]
        preview = c.get("/admin/semantic/preview", headers=admin).json()
        assert "prix archivizai" not in preview["schema"]

        # Le modèle ne reçoit que la couche de la base interrogée
        fake_llm.sql = ["SELECT nom FROM produit", "SELECT nom FROM produit"]
        ask_sql(c, linked["bob"])
        ask_sql(c, admin, collections=["archivizai"])
        prompts = [m[0]["content"] for m in fake_llm.generations]
        assert "règle archivizai" not in prompts[0] and "règle archivizai" in prompts[1]

        for method, path in (("GET", "/admin/semantic?source=archivizai"), ("POST", url)):
            r = c.request(
                method, path, json=entry if method == "POST" else None, headers=linked["bob"]
            )
            assert r.status_code == 403
    finally:
        sql("DELETE FROM semantic_entries WHERE source = 'archivizai'")
        sql("DELETE FROM semantic_descriptions WHERE source = 'archivizai'")


def test_not_configured(anon_client, admin_headers):
    r = anon_client.get("/admin/semantic?source=archivizai", headers=admin_headers)
    assert r.status_code == 503 and "archivizai" in r.json()["detail"]
