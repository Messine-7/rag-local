"""Aiguillage des questions (phase 6.5) : POST /ask en mode auto, POST /ask/route, app.routing.

Faux modèle à trois rôles : aiguillage (réponse prévue dans route_text), écriture du SQL
(requêtes prévues dans sql), réponse finale (stream_chat). Base métier de test_metier.py ;
bob lit la table produit et la collection « tech » ; carol n'a aucune table.
"""

from datetime import UTC, datetime

import pytest

from app.config import get_settings, load_settings
from app.conversations import Message
from app.llm import Generation, Usage, get_llm
from app.main import app
from app.metier import BusinessTable
from app.routing import ROUTE_PROMPT, build_route_messages, parse_route
from app.text_to_sql import SQL_PROMPT
from conftest import login_headers
from test_metier import metier  # noqa: F401  (fixture)

VECTOR = [0.0] * 1023 + [1.0]
VECTOR_SQL = "[" + ",".join(str(x) for x in VECTOR) + "]"
BEST = "SELECT nom, prix FROM produit ORDER BY prix DESC LIMIT 1"


class FakeLLM:
    def __init__(self) -> None:
        self.route_text = "base"
        self.sql: list[str] = []
        self.routes: list[list[dict]] = []
        self.generations: list[list[dict]] = []
        self.answers: list[list[dict]] = []

    async def chat(self, messages, *, model, max_tokens, temperature, reasoning_effort):
        system = messages[0]["content"]
        if system.startswith(ROUTE_PROMPT[:30]):
            self.routes.append(messages)
            return Generation(self.route_text, prompt_tokens=200, completion_tokens=2)
        if system.startswith(SQL_PROMPT[:30]):
            self.generations.append(messages)
            return Generation(self.sql.pop(0), prompt_tokens=300, completion_tokens=20)
        return Generation(messages[-1]["content"], prompt_tokens=50, completion_tokens=10)

    async def embed(self, texts, *, model):
        return [VECTOR for _ in texts]

    async def stream_chat(self, messages, *, model, max_tokens, temperature, reasoning_effort):
        self.answers.append(messages)
        yield "Réponse."
        yield Usage(prompt_tokens=100, completion_tokens=2)


@pytest.fixture
def fake_llm():
    fake = FakeLLM()
    app.dependency_overrides[get_llm] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_llm, None)


@pytest.fixture
def world(anon_client, admin_headers, metier, monkeypatch, sql):  # noqa: F811
    monkeypatch.setenv("METIER_DATABASE_URL", metier["query"])
    get_settings.cache_clear()
    c, admin = anon_client, admin_headers
    ids = {}
    for name in ("bob", "carol"):
        ids[name] = c.post(
            "/admin/users",
            json={"username": name, "password": f"mot-de-passe-{name}"},
            headers=admin,
        ).json()["id"]
    group = c.post("/admin/groups", json={"name": "ventes"}, headers=admin).json()
    c.put(f"/admin/groups/{group['id']}/members/{ids['bob']}", headers=admin)
    c.put(f"/admin/groups/{group['id']}/tables/produit", headers=admin)
    return {
        "admin": admin,
        "group": group,
        "bob": login_headers(c, "bob", "mot-de-passe-bob"),
        "carol": login_headers(c, "carol", "mot-de-passe-carol"),
    }


@pytest.fixture
def with_documents(anon_client, world, sql):
    """Collection « tech » lisible par bob (et carol), avec un document et un chunk."""
    tech = anon_client.post(
        "/admin/collections", json={"name": "tech"}, headers=world["admin"]
    ).json()
    readers = anon_client.post(
        "/admin/groups", json={"name": "lecteurs"}, headers=world["admin"]
    ).json()
    for user in ("bob", "carol"):
        sql(
            "INSERT INTO group_members SELECT %s, id FROM users WHERE username = %s",
            (readers["id"], user),
        )
    anon_client.put(
        f"/admin/groups/{readers['id']}/collections/{tech['id']}",
        json={"permission": "read"},
        headers=world["admin"],
    )
    sql(
        """
        WITH d AS (
            INSERT INTO documents (collection_id, filename, sha256, size_bytes, status)
            VALUES (%s, 'architecture.pdf', 'abc', 1, 'ready') RETURNING id, collection_id)
        INSERT INTO chunks (document_id, collection_id, chunk_index, page, content, embedding,
                            embed_model)
        SELECT id, collection_id, 0, 1, 'Le serveur GPU héberge Ollama.', %s::vector, 'bge-m3'
        FROM d
        """,
        (tech["id"], VECTOR_SQL),
    )
    return world


def ask_auto(c, headers, question="Quel est le produit le plus cher ?", **extra):
    body = {"question": question, "mode": "auto", "stream": False, **extra}
    response = c.post("/ask", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- De bout en bout ----------------------------------------------------------------------


def test_routed_to_the_database(anon_client, with_documents, fake_llm, sql):
    fake_llm.sql = [BEST]
    body = ask_auto(anon_client, with_documents["bob"])
    assert body["mode"] == "sql"
    assert body["route"] == {"chosen": "sql", "reason": "model", "fallback": False}
    assert body["sql"]["rows"] == [["Batterie", 899]]
    assert body["prompt_tokens"] == 200 + 300 + 100  # aiguillage compris
    # Le modèle a vu les collections (avec les documents) et les tables autorisées seulement
    prompt = fake_llm.routes[0][0]["content"]
    assert "- tech : architecture.pdf" in prompt
    assert "- produit" in prompt and "salaire" not in prompt
    [traced] = sql("SELECT detail FROM access_log WHERE action = 'sql'")
    assert traced[0]["route"] == {"chosen": "sql", "reason": "model", "fallback": False}


def test_routed_to_the_documents(anon_client, with_documents, fake_llm, sql):
    fake_llm.route_text = "Documents."
    body = ask_auto(anon_client, with_documents["bob"], "Où tourne Ollama ?")
    assert body["mode"] == "rag"
    assert body["route"]["chosen"] == "rag"
    assert [c["filename"] for c in body["citations"]] == ["architecture.pdf"]
    assert fake_llm.generations == []
    [traced] = sql("SELECT detail FROM access_log WHERE action = 'ask'")
    assert traced[0]["route"]["chosen"] == "rag"


def test_impossible_in_sql_falls_back_to_the_documents(anon_client, with_documents, fake_llm, sql):
    fake_llm.sql = ["IMPOSSIBLE"]
    body = ask_auto(anon_client, with_documents["bob"], "Où tourne Ollama ?")
    assert body["mode"] == "rag"
    assert body["route"] == {"chosen": "sql", "reason": "model", "fallback": True}
    assert body["citations"] and body["sql"] is None
    assert body["prompt_tokens"] == 200 + 300 + 100
    detail = anon_client.get(
        f"/conversations/{body['conversation_id']}", headers=with_documents["bob"]
    ).json()
    assert [m["role"] for m in detail["history"]] == ["user", "assistant"]  # question une fois


def test_no_table_means_documents_without_asking_the_model(anon_client, with_documents, fake_llm):
    body = ask_auto(anon_client, with_documents["carol"], "Où tourne Ollama ?")
    assert body["route"] == {"chosen": "rag", "reason": "no_table", "fallback": False}
    assert fake_llm.routes == []


def test_no_collection_means_the_database(anon_client, world, fake_llm):
    fake_llm.sql = [BEST]
    body = ask_auto(anon_client, world["bob"])
    assert body["route"]["reason"] == "no_collection" and body["mode"] == "sql"
    assert fake_llm.routes == []


def test_collections_filter_means_documents(anon_client, with_documents, fake_llm):
    body = ask_auto(anon_client, with_documents["bob"], "Où tourne Ollama ?", collections=["tech"])
    assert body["route"]["reason"] == "collections_filter"
    assert fake_llm.routes == []


def test_unreadable_answer_means_documents(anon_client, with_documents, fake_llm):
    fake_llm.route_text = "je ne sais pas"
    body = ask_auto(anon_client, with_documents["bob"], "Où tourne Ollama ?")
    assert body["route"] == {"chosen": "rag", "reason": "unreadable", "fallback": False}


def test_follow_up_shows_the_previous_source(anon_client, with_documents, fake_llm):
    fake_llm.sql = [BEST, BEST]
    first = ask_auto(anon_client, with_documents["bob"])
    ask_auto(
        anon_client,
        with_documents["bob"],
        "Et le moins cher ?",
        conversation_id=first["conversation_id"],
    )
    question = fake_llm.routes[1][-1]["content"]
    assert "Assistant (source : base) : Réponse." in question
    assert question.endswith("Question : Et le moins cher ?")


def test_default_mode_setting(anon_client, with_documents, fake_llm, monkeypatch):
    monkeypatch.setenv("ASK_DEFAULT_MODE", "auto")
    get_settings.cache_clear()
    fake_llm.sql = [BEST]
    body = {"question": "Le plus cher ?", "stream": False}
    response = anon_client.post("/ask", json=body, headers=with_documents["bob"]).json()
    assert response["route"]["chosen"] == "sql"
    # Mode explicite : pas d'aiguillage
    response = anon_client.post(
        "/ask", json=body | {"mode": "rag"}, headers=with_documents["bob"]
    ).json()
    assert response["route"] is None and response["mode"] == "rag"


def test_rag_stays_the_default(anon_client, with_documents, fake_llm):
    body = {"question": "Où tourne Ollama ?", "stream": False}
    response = anon_client.post("/ask", json=body, headers=with_documents["bob"]).json()
    assert response["mode"] == "rag" and response["route"] is None
    assert fake_llm.routes == []


def test_streaming_meta_has_the_route(anon_client, with_documents, fake_llm):
    fake_llm.sql = [BEST]
    body = {"question": "Le plus cher ?", "mode": "auto"}
    text = anon_client.post("/ask", json=body, headers=with_documents["bob"]).text
    assert '"route": {"chosen": "sql", "reason": "model", "fallback": false}' in text


def test_route_endpoint_answers_without_recording(anon_client, with_documents, fake_llm, sql):
    response = anon_client.post(
        "/ask/route", json={"question": "Combien de produits ?"}, headers=with_documents["bob"]
    )
    assert response.json() == {"chosen": "sql", "reason": "model", "fallback": False}
    assert sql("SELECT count(*) FROM conversations") == [(0,)]
    assert fake_llm.answers == [] and fake_llm.generations == []


def test_route_endpoint_checks_the_conversation(anon_client, with_documents, fake_llm):
    response = anon_client.post(
        "/ask/route", json={"question": "?", "conversation_id": 999}, headers=with_documents["bob"]
    )
    assert response.status_code == 404


# --- Sans base ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "route"),
    [
        ("base", "sql"),
        ("Base.", "sql"),
        ("**base**", "sql"),
        ("documents", "rag"),
        ("Documents", "rag"),
        ("document", "rag"),
        ("La source est : base", "sql"),
        ("bases de données", "sql"),
        ("", None),
        ("je ne sais pas", None),
    ],
)
def test_parse_route(text, route):
    assert parse_route(text) == route


def test_route_prompt():
    history = [
        Message(
            1, "user", "Le plus cher ?", None, None, None, None, None, None, None, datetime.now(UTC)
        ),
        Message(
            2,
            "assistant",
            "La Batterie.",
            "m",
            None,
            None,
            None,
            None,
            None,
            {"query": "SELECT 1"},
            datetime.now(UTC),
        ),
    ]
    messages = build_route_messages(
        "Et le moins cher ?",
        [("rh", ["contrat.pdf", "grille.pdf"]), ("vide", [])],
        [BusinessTable("invoice", "Factures.", True), BusinessTable("genre", None, True)],
        history,
    )
    system, user = messages[0]["content"], messages[1]["content"]
    assert "- rh : contrat.pdf, grille.pdf\n- vide" in system
    assert "- invoice : Factures.\n- genre" in system
    assert "Utilisateur : Le plus cher ?" in user
    assert "Assistant (source : base) : La Batterie." in user


def test_default_mode_is_checked():
    assert load_settings({}).ask_default_mode == "rag"
    assert load_settings({"ASK_DEFAULT_MODE": " Auto "}).ask_default_mode == "auto"
    with pytest.raises(ValueError, match="ASK_DEFAULT_MODE"):
        load_settings({"ASK_DEFAULT_MODE": "hybride"})
