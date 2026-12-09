"""Envoi de PDF et worker d'ingestion, contre un vrai Postgres + pgvector.

Base de test : voir conftest.py (ignorés sans TEST_DATABASE_URL).
"""

from datetime import UTC, datetime, time, timedelta

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings, load_settings
from app.db import migrate
from app.llm import LLMError
from app.worker import run_once

DIMENSIONS = 1024


class FakeEmbedder:
    """Remplace bge-m3 : la CI n'a ni GPU ni Ollama."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def embed(self, texts, *, model):
        self.calls += 1
        if self.fail:
            raise LLMError("Ollama injoignable")
        return [[0.0] * (DIMENSIONS - 1) + [1.0] for _ in texts]


def make_pdf(*pages: str) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), text, fontsize=10)
    return doc.tobytes()


@pytest.fixture
def worker(run_db):
    """worker(embedder) : le worker traite un job ; True s'il en a trouvé un."""

    def run(embedder: FakeEmbedder) -> bool:
        return run_db(lambda conn: run_once(conn, embedder, get_settings()))

    return run


def upload(client: TestClient, content: bytes, name: str = "rapport.pdf"):
    return client.post("/documents", files={"file": (name, content, "application/pdf")})


def test_upload_queues_a_job(client, sql, tmp_path):
    response = upload(client, make_pdf("Bonjour"))
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"
    assert body["filename"] == "rapport.pdf"
    assert body["collection"] == "défaut"
    assert body["uploaded_by"] == "alice"
    assert (tmp_path / f"{body['sha256']}.pdf").exists()
    assert sql("SELECT status FROM jobs WHERE document_id = %s", (body["id"],)) == [("pending",)]


def test_documents_require_a_token(anon_client):
    assert anon_client.get("/documents").status_code == 401
    assert upload(anon_client, make_pdf("Bonjour")).status_code == 401


def test_same_pdf_is_not_queued_twice(client, sql):
    pdf = make_pdf("Bonjour")
    first = upload(client, pdf).json()
    second = upload(client, pdf, name="copie.pdf")
    assert second.status_code == 200
    assert second.json()["id"] == first["id"]
    assert sql("SELECT count(*) FROM jobs") == [(1,)]


def test_rejects_non_pdf(client):
    assert upload(client, b"pas un pdf", name="x.pdf").status_code == 415


def test_get_and_list(client):
    doc_id = upload(client, make_pdf("Bonjour")).json()["id"]
    assert client.get(f"/documents/{doc_id}").json()["id"] == doc_id
    assert [d["id"] for d in client.get("/documents").json()] == [doc_id]
    assert client.get("/documents/999999").status_code == 404


def test_worker_indexes_document(client, sql, worker):
    text = "Le RAG local indexe des PDF. " * 30
    doc_id = upload(client, make_pdf(text, "", "Troisième page.")).json()["id"]

    assert worker(FakeEmbedder()) is True
    assert worker(FakeEmbedder()) is False  # file vide

    body = client.get(f"/documents/{doc_id}").json()
    assert body["status"] == "ready"
    assert body["pages"] == 3
    assert body["chunks"] > 1
    rows = sql("SELECT DISTINCT page, embed_model FROM chunks ORDER BY page")
    assert rows == [(1, "bge-m3"), (3, "bge-m3")]
    assert sql("SELECT status FROM jobs") == [("done",)]
    # Recherche vectorielle possible : le vecteur stocké est bien un vector(1024)
    query_vec = "[" + ",".join(["0"] * (DIMENSIONS - 1) + ["1"]) + "]"
    nearest = sql("SELECT page FROM chunks ORDER BY embedding <=> %s::vector LIMIT 1", (query_vec,))
    assert len(nearest) == 1


def test_document_title_is_indexed_with_each_chunk(client, sql, worker):
    # Un CV qui ne nomme pas la personne : seul le nom du fichier la désigne
    upload(client, make_pdf("Expérience : Data Analyst chez EDF."), name="Guillaume DAUMUR.pdf")
    embedder = FakeEmbedder()
    texts: list[str] = []
    real_embed = embedder.embed

    async def spy(batch, *, model):
        texts.extend(batch)
        return await real_embed(batch, model=model)

    embedder.embed = spy
    assert worker(embedder) is True
    assert texts and all(t.startswith("Document : Guillaume DAUMUR\n\n") for t in texts)
    # Le contenu gardé (cité dans les réponses) reste celui du PDF
    assert sql("SELECT doc_title, content FROM chunks") == [
        ("Guillaume DAUMUR", "Expérience : Data Analyst chez EDF.")
    ]
    # La recherche plein texte trouve le chunk par le nom, absent du texte du PDF
    found = sql(
        "SELECT count(*) FROM chunks"
        " WHERE content_tsv @@ websearch_to_tsquery('french', 'Guillaume Daumur')"
    )
    assert found == [(1,)]


def test_pdf_without_text_fails_without_retry(client, sql, worker):
    doc_id = upload(client, make_pdf("")).json()["id"]
    worker(FakeEmbedder())
    body = client.get(f"/documents/{doc_id}").json()
    assert body["status"] == "failed"
    assert "aucun texte" in body["error"]
    assert sql("SELECT status, attempts FROM jobs") == [("failed", 1)]


def test_embedding_error_is_retried_later(client, sql, worker):
    doc_id = upload(client, make_pdf("Bonjour")).json()["id"]
    worker(FakeEmbedder(fail=True))
    assert client.get(f"/documents/{doc_id}").json()["status"] == "pending"
    status, attempts, delayed = sql("SELECT status, attempts, run_after > now() FROM jobs")[0]
    assert (status, attempts, delayed) == ("pending", 1, True)
    assert worker(FakeEmbedder()) is False  # pas avant le délai


def test_failed_document_can_be_sent_again(client, worker):
    pdf = make_pdf("")
    doc_id = upload(client, pdf).json()["id"]
    worker(FakeEmbedder())
    again = upload(client, pdf)
    assert again.status_code == 202
    assert again.json()["id"] == doc_id
    assert again.json()["status"] == "pending"


def test_migrations_are_applied_once(anon_client, run_db):
    assert run_db(migrate) == []


# --- Ingestion de nuit (phase 7.4) --------------------------------------------------------


def window(open_now: bool) -> str:
    """Fenêtre INGEST_WINDOW (en UTC) ouverte ou fermée en ce moment."""
    now = datetime.now(UTC)
    if open_now:
        start, stop = now - timedelta(hours=1), now + timedelta(hours=1)
    else:
        start, stop = now + timedelta(hours=1), now + timedelta(hours=2)
    return f"{start:%H:%M}-{stop:%H:%M}"


@pytest.fixture
def night(monkeypatch):
    """night(open_now) : envois « night » par défaut, fenêtre ouverte ou fermée."""

    def set_window(open_now: bool) -> None:
        monkeypatch.setenv("INGEST_DEFAULT", "night")
        monkeypatch.setenv("INGEST_WINDOW", window(open_now))
        monkeypatch.setenv("INGEST_TIMEZONE", "UTC")
        get_settings.cache_clear()

    return set_window


def test_upload_waits_for_the_night_by_default(client, night, worker):
    night(open_now=False)
    body = upload(client, make_pdf("Bonjour")).json()
    assert body["ingest"] == "night"
    scheduled = datetime.fromisoformat(body["scheduled_for"])
    assert timedelta(minutes=59) < scheduled - datetime.now(UTC) < timedelta(hours=1, minutes=1)
    assert worker(FakeEmbedder()) is False  # fenêtre fermée : rien n'est pris
    listed = client.get("/documents").json()[0]
    assert (listed["status"], listed["scheduled_for"]) == ("pending", body["scheduled_for"])


def test_night_document_is_indexed_when_the_window_opens(client, night, worker):
    night(open_now=False)
    doc_id = upload(client, make_pdf("Bonjour")).json()["id"]
    night(open_now=True)
    assert worker(FakeEmbedder()) is True
    body = client.get(f"/documents/{doc_id}").json()
    assert (body["status"], body["scheduled_for"]) == ("ready", None)


def test_now_is_indexed_at_once_and_goes_first(client, night, worker, sql):
    night(open_now=True)
    night_id = upload(client, make_pdf("La nuit")).json()["id"]
    now = client.post(
        "/documents",
        files={"file": ("vite.pdf", make_pdf("Tout de suite"), "application/pdf")},
        data={"ingest": "now"},
    ).json()
    assert (now["ingest"], now["scheduled_for"]) == ("now", None)
    worker(FakeEmbedder())
    statuses = dict(sql("SELECT id, status FROM documents"))
    assert statuses == {now["id"]: "ready", night_id: "pending"}


def test_sending_again_with_now_skips_the_night(client, night, worker):
    night(open_now=False)
    pdf = make_pdf("Bonjour")
    doc_id = upload(client, pdf).json()["id"]
    again = client.post(
        "/documents",
        files={"file": ("rapport.pdf", pdf, "application/pdf")},
        data={"ingest": "now"},
    )
    assert again.status_code == 200
    assert (again.json()["id"], again.json()["ingest"]) == (doc_id, "now")
    assert again.json()["scheduled_for"] is None
    assert worker(FakeEmbedder()) is True


def test_rejects_unknown_ingest_choice(client):
    response = client.post(
        "/documents",
        files={"file": ("x.pdf", make_pdf("Bonjour"), "application/pdf")},
        data={"ingest": "demain"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("start", "stop", "at", "expected"),
    [
        ("01:00", "06:00", "03:00", True),
        ("01:00", "06:00", "06:00", False),  # fin exclue
        ("01:00", "06:00", "12:00", False),
        ("23:00", "05:00", "00:30", True),  # passage de minuit
        ("23:00", "05:00", "23:00", True),
        ("23:00", "05:00", "12:00", False),
    ],
)
def test_window_open(sql, start, stop, at, expected):
    # Même calcul que rag_ingest_window_open, à une heure donnée plutôt qu'à now()
    rows = sql(
        "SELECT CASE WHEN %s::time < %s::time THEN t >= %s::time AND t < %s::time"
        " ELSE t >= %s::time OR t < %s::time END FROM (SELECT %s::time AS t) s",
        (start, stop, start, stop, start, stop, at),
    )
    assert rows == [(expected,)]
    # Et la fonction elle-même, pour une fenêtre ouverte et une fermée en ce moment
    query = "SELECT rag_ingest_window_open(%s, %s, 'UTC')"
    assert sql(query, tuple(window(True).split("-"))) == [(True,)]
    assert sql(query, tuple(window(False).split("-"))) == [(False,)]


def test_ingest_settings():
    settings = load_settings({})
    assert settings.ingest_default == "now"
    assert (settings.ingest_window_start, settings.ingest_window_stop) == (time(1), time(6))
    assert settings.ingest_timezone == "Europe/Paris"
    custom = load_settings({"INGEST_DEFAULT": " NIGHT ", "INGEST_WINDOW": "23:30 - 05:00"})
    assert custom.ingest_default == "night"
    assert (custom.ingest_window_start, custom.ingest_window_stop) == (time(23, 30), time(5))
    invalid = (
        {"INGEST_DEFAULT": "demain"},
        {"INGEST_WINDOW": "1h-6h"},
        {"INGEST_WINDOW": "02:00-02:00"},
    )
    for env in invalid:
        with pytest.raises(ValueError):
            load_settings(env)
