"""Questions sur la base métier (phase 6.3) : POST /ask en mode sql, et app.text_to_sql.

Le modèle est remplacé par un faux qui renvoie les requêtes prévues par chaque test ; la
base métier est réelle (celle de test_metier.py : produit, autorisée à bob ; salaire, non).
"""

import dataclasses
import json
from datetime import date
from decimal import Decimal

import pytest

from app.config import get_settings
from app.llm import Generation, LLMError, Usage, get_llm
from app.main import app
from app.text_to_sql import (
    EMPTY_ANSWER,
    IMPOSSIBLE_ANSWER,
    NO_TABLE_ANSWER,
    InvalidQuery,
    extract_sql,
    jsonable,
    validate,
)
from conftest import login_headers
from test_metier import metier  # noqa: F401  (fixture)

BEST = "SELECT nom, prix FROM produit ORDER BY prix DESC LIMIT 1"


class FakeLLM:
    """chat : génère le SQL (réponses prévues dans self.sql, dans l'ordre) ; stream_chat :
    écrit la réponse finale."""

    def __init__(self) -> None:
        self.sql: list[str] = []
        self.generations: list[list[dict]] = []  # prompts de génération du SQL
        self.answers: list[list[dict]] = []  # prompts de la réponse
        self.fail = False

    async def chat(self, messages, *, model, max_tokens, temperature, reasoning_effort):
        self.generations.append(messages)
        if self.fail:
            raise LLMError("Ollama injoignable")
        return Generation(self.sql.pop(0), prompt_tokens=300, completion_tokens=20)

    async def stream_chat(self, messages, *, model, max_tokens, temperature, reasoning_effort):
        self.answers.append(messages)
        for part in ("Le plus cher ", "est la Batterie."):
            yield part
        yield Usage(prompt_tokens=100, completion_tokens=6)

    async def embed(self, texts, *, model):  # pragma: no cover - mode rag seulement
        raise AssertionError("pas d'embedding en mode sql")


@pytest.fixture
def fake_llm():
    fake = FakeLLM()
    app.dependency_overrides[get_llm] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_llm, None)


@pytest.fixture
def world(anon_client, admin_headers, metier, monkeypatch):  # noqa: F811
    """API reliée à la base métier de test ; bob (groupe « ventes » : produit), carol (rien)."""
    monkeypatch.setenv("METIER_DATABASE_URL", metier["query"])
    get_settings.cache_clear()
    c = anon_client
    ids = {}
    for name in ("bob", "carol"):
        ids[name] = c.post(
            "/admin/users",
            json={"username": name, "password": f"mot-de-passe-{name}"},
            headers=admin_headers,
        ).json()["id"]
    group = c.post("/admin/groups", json={"name": "ventes"}, headers=admin_headers).json()
    c.put(f"/admin/groups/{group['id']}/members/{ids['bob']}", headers=admin_headers)
    assert c.put(f"/admin/groups/{group['id']}/tables/produit", headers=admin_headers).is_success
    return {
        "admin": admin_headers,
        "bob": login_headers(c, "bob", "mot-de-passe-bob"),
        "carol": login_headers(c, "carol", "mot-de-passe-carol"),
    }


def ask_sql(c, headers, question="Quel est le produit le plus cher ?", **extra):
    body = {"question": question, "mode": "sql", "stream": False, **extra}
    return c.post("/ask", json=body, headers=headers)


def sql_log(sql_fixture) -> list[dict]:
    return [
        row[0]
        for row in sql_fixture("SELECT detail FROM access_log WHERE action = 'sql' ORDER BY id")
    ]


# --- De bout en bout ----------------------------------------------------------------------


def test_question_answered_from_an_allowed_table(anon_client, world, fake_llm, sql):
    fake_llm.sql = [f"```sql\n{BEST};\n```"]
    response = ask_sql(anon_client, world["bob"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "sql"
    assert body["answer"] == "Le plus cher est la Batterie."
    assert body["citations"] == []
    assert body["sql"] == {
        "query": BEST,
        "source": "metier",
        "columns": ["nom", "prix"],
        "rows": [["Batterie", 899]],
        "truncated": False,
        "tables": ["produit"],
        "attempts": 1,
        "error": None,
        "chart": None,  # pas de graphique demandé
    }
    assert "Graphique" not in fake_llm.generations[0][0]["content"]
    assert body["prompt_tokens"] == 400 and body["completion_tokens"] == 26
    # Le LLM n'a vu que le schéma des tables autorisées
    schema = fake_llm.generations[0][0]["content"]
    assert "Table produit" in schema and "prix numeric(10,2) NOT NULL" in schema
    assert "PRIMARY KEY (id)" in schema
    assert "salaire" not in schema
    # La réponse s'appuie sur le résultat
    assert "| Batterie | 899 |" in fake_llm.answers[0][0]["content"]
    # Trace avant exécution : rôle jetable et tables accordées, sans la question
    [traced] = sql_log(sql)
    assert traced["tables_granted"] == ["produit"]
    assert traced["temp_role"].startswith("metier_q_")
    assert traced["attempt"] == 1 and traced["model"] == body["model"]
    assert "plus cher" not in json.dumps(traced)
    # Requête et résultat gardés avec la réponse
    detail = anon_client.get(
        f"/conversations/{body['conversation_id']}", headers=world["bob"]
    ).json()
    assert detail["history"][1]["sql"]["rows"] == [["Batterie", 899]]


def test_forbidden_table_is_refused_before_execution(anon_client, world, fake_llm, sql):
    fake_llm.sql = ["SELECT * FROM salaire", "SELECT employe FROM salaire"]
    body = ask_sql(anon_client, world["bob"], "Qui gagne le plus ?").json()
    assert body["sql"]["attempts"] == 2
    assert "salaire" in body["sql"]["error"]
    assert body["answer"].startswith("Je n'ai pas réussi")
    assert "non autorisée" in fake_llm.generations[1][-1]["content"]  # erreur renvoyée au LLM
    assert fake_llm.answers == []  # pas de réponse inventée
    assert sql_log(sql) == []  # rien d'exécuté


def test_sql_error_is_sent_back_for_a_new_attempt(anon_client, world, fake_llm, sql):
    fake_llm.sql = ["SELECT nom, prixx FROM produit", BEST]
    body = ask_sql(anon_client, world["bob"]).json()
    assert body["sql"]["attempts"] == 2
    assert body["sql"]["rows"] == [["Batterie", 899]]
    retry = fake_llm.generations[1]
    assert retry[-2]["content"] == "```sql\nSELECT nom, prixx FROM produit LIMIT 201\n```"
    assert "prixx" in retry[-1]["content"]
    assert [t["attempt"] for t in sql_log(sql)] == [1, 2]  # chaque exécution tracée


def test_postgres_refuses_what_sqlglot_cannot_see(anon_client, world, fake_llm, sql):
    """Table cachée dans une chaîne : sqlglot n'y voit rien, Postgres refuse. Pas de nouvelle
    tentative après un refus."""
    fake_llm.sql = ["SELECT query_to_xml('SELECT * FROM salaire', true, true, '')"]
    body = ask_sql(anon_client, world["bob"]).json()
    assert "accès refusé" in body["sql"]["error"]
    assert body["sql"]["attempts"] == 1 and len(fake_llm.generations) == 1
    assert body["answer"].startswith("La requête n'a pas pu être exécutée")
    assert sql_log(sql)[0]["tables_granted"] == []  # trace écrite malgré l'échec


def test_user_without_table_gets_no_model_call(anon_client, world, fake_llm):
    body = ask_sql(anon_client, world["carol"]).json()
    assert body["answer"] == NO_TABLE_ANSWER
    assert body["sql"] is None
    assert fake_llm.generations == [] and fake_llm.answers == []


def test_impossible_question(anon_client, world, fake_llm):
    fake_llm.sql = ["IMPOSSIBLE"]
    body = ask_sql(anon_client, world["bob"], "Quel temps fait-il ?").json()
    assert body["answer"] == IMPOSSIBLE_ANSWER
    assert fake_llm.answers == []


def test_empty_result_needs_no_answer_from_the_model(anon_client, world, fake_llm):
    fake_llm.sql = ["SELECT nom FROM produit WHERE prix > 10000"]
    body = ask_sql(anon_client, world["bob"]).json()
    assert body["answer"] == EMPTY_ANSWER
    assert body["sql"]["columns"] == ["nom"] and body["sql"]["rows"] == []
    assert fake_llm.answers == []


def test_admin_has_every_table(anon_client, world, fake_llm):
    fake_llm.sql = ["SELECT employe, montant FROM salaire ORDER BY montant DESC"]
    body = ask_sql(anon_client, world["admin"]).json()
    assert body["sql"]["rows"] == [["Nancy", 5200], ["Steve", 3900]]
    assert "Table salaire" in fake_llm.generations[0][0]["content"]


def test_rows_are_capped(anon_client, world, fake_llm, monkeypatch):
    monkeypatch.setenv("SQL_MAX_ROWS", "2")
    get_settings.cache_clear()
    fake_llm.sql = ["SELECT nom FROM produit ORDER BY nom"]
    body = ask_sql(anon_client, world["bob"]).json()
    assert body["sql"]["query"].endswith("LIMIT 3")
    assert body["sql"]["rows"] == [["Batterie"], ["Guitare"]]
    assert body["sql"]["truncated"] is True
    assert "tronqué" in fake_llm.answers[0][0]["content"]


def test_follow_up_sees_the_previous_query(anon_client, world, fake_llm):
    fake_llm.sql = [BEST, "SELECT nom, prix FROM produit ORDER BY prix LIMIT 1"]
    first = ask_sql(anon_client, world["bob"]).json()
    ask_sql(
        anon_client, world["bob"], "Et le moins cher ?", conversation_id=first["conversation_id"]
    )
    history = fake_llm.generations[1]
    assert history[-1]["content"] == "Et le moins cher ?"
    assert BEST in history[-2]["content"]  # réponse précédente, avec sa requête


def test_streaming_meta_carries_the_query_and_rows(anon_client, world, fake_llm):
    fake_llm.sql = [BEST]
    body = {"question": "Le plus cher ?", "mode": "sql"}
    response = anon_client.post("/ask", json=body, headers=world["bob"])
    events = [
        (b.split("\n")[0].removeprefix("event: "), json.loads(b.split("data: ", 1)[1]))
        for b in response.text.strip().split("\n\n")
    ]
    assert [e for e, _ in events] == ["meta", "token", "token", "done"]
    meta = events[0][1]
    assert meta["mode"] == "sql" and meta["sql"]["rows"] == [["Batterie", 899]]


def test_model_failure(anon_client, world, fake_llm):
    fake_llm.fail = True
    assert ask_sql(anon_client, world["bob"]).status_code == 503


def test_without_business_database(anon_client, client, fake_llm, monkeypatch):
    monkeypatch.setenv("METIER_DATABASE_URL", "")
    get_settings.cache_clear()
    response = ask_sql(client, None)
    assert response.status_code == 503
    assert "base métier" in response.json()["detail"]


# --- Validation (sans base) -----------------------------------------------------------------

ALLOWED = ["produit", "album"]


def test_validate_imposes_a_limit():
    assert validate("SELECT nom FROM produit", ALLOWED, max_rows=200).sql.endswith("LIMIT 201")
    assert validate(BEST, ALLOWED, max_rows=200).sql.endswith("LIMIT 1")  # plus petit : gardé
    big = validate("SELECT nom FROM produit LIMIT 5000", ALLOWED, max_rows=200)
    assert big.sql.endswith("LIMIT 201")
    union = validate("SELECT 1 UNION SELECT 2", ALLOWED, max_rows=10)
    assert union.sql.endswith("LIMIT 11") and union.tables == ()


def test_validate_lists_tables_without_ctes():
    query = (
        "WITH chers AS (SELECT * FROM produit WHERE prix > 100) "
        "SELECT c.nom FROM chers c JOIN album a ON a.id = c.id"
    )
    assert validate(query, ALLOWED, max_rows=10).tables == ("album", "produit")


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("SELECT * FROM salaire", "non autorisée"),
        ("SELECT * FROM pg_catalog.pg_roles", "non autorisée"),
        ("SELECT * FROM pg_roles", "non autorisée"),
        ("SELECT * FROM public.salaire", "non autorisée"),
        ("DELETE FROM produit", "SELECT"),
        ("UPDATE produit SET prix = 0", "SELECT"),
        ("WITH d AS (DELETE FROM produit RETURNING *) SELECT * FROM d", "lecture seule"),
        ("SELECT * INTO copie FROM produit", "lecture seule"),
        ("SELECT 1; SELECT 2", "une seule"),
        ("SET ROLE metier_query", "SELECT"),
        ("SELECT pg_sleep(10)", "pg_sleep"),
        ("SELECT set_config('role', 'metier_query', true)", "set_config"),
        ("SELECT nom FROM produit WHERE", "syntaxe"),
    ],
)
def test_validate_refuses(query, message):
    with pytest.raises(InvalidQuery, match=message):
        validate(query, ALLOWED, max_rows=10)


def test_validate_allows_functions_in_from():
    assert validate("SELECT * FROM generate_series(1, 3) g", ALLOWED, max_rows=10).tables == ()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("```sql\nSELECT 1;\n```", "SELECT 1"),
        ("Voici :\n```postgresql\nSELECT 2\n```\nExplication…", "SELECT 2"),
        ("SELECT 3;", "SELECT 3"),
        ("IMPOSSIBLE", None),
        ("```\nIMPOSSIBLE\n```", None),
        ("", None),
    ],
)
def test_extract_sql(text, expected):
    assert extract_sql(text) == expected


def test_jsonable():
    assert jsonable(Decimal("899.00")) == 899
    assert jsonable(Decimal("99.90")) == 99.9
    assert jsonable(date(2026, 11, 30)) == "2026-11-30"
    assert jsonable(b"\x00") == "<binaire>"
    assert jsonable(None) is None


def test_settings_defaults():
    from app.config import load_settings

    settings = load_settings({})
    assert (settings.sql_max_attempts, settings.sql_max_tokens, settings.sql_prompt_rows) == (
        2,
        800,
        50,
    )
    assert load_settings({"SQL_MAX_ATTEMPTS": "0"}).sql_max_attempts == 1
    assert dataclasses.is_dataclass(settings)
