"""Test de charge (scripts/load_ask.py) : lecture du flux SSE, erreurs, tableau. Sans réseau :
l'API est remplacée par un faux transport httpx."""

import asyncio
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import load_ask  # noqa: E402

SSE = (
    'event: queued\ndata: {"position": 2, "wait_s": 1.5}\n\n'
    'event: meta\ndata: {"conversation_id": 7, "mode": "rag"}\n\n'
    'event: token\ndata: {"text": "Bon"}\n\n'
    'event: token\ndata: {"text": "jour"}\n\n'
    'event: done\ndata: {"message_id": 1, "completion_tokens": 12}\n\n'
)


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url="http://api", transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


def test_stream_is_measured_and_conversation_deleted():
    deleted = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deleted.append(request.url.path)
            return httpx.Response(204)
        return httpx.Response(200, text=SSE, headers={"content-type": "text/event-stream"})

    async def go():
        async with client_for(handler) as client:
            return await load_ask.ask_one(client, "q ?", "rag", None, 10)

    result = run(go())
    assert result.error is None
    assert result.meta_s is not None and result.first_token_s is not None
    assert result.meta_s <= result.first_token_s <= result.total_s
    assert result.completion_tokens == 12 and result.route == "rag"
    assert result.queued_position == 2 and result.queued_s <= result.meta_s
    assert deleted == ["/conversations/7"]


def test_http_error_and_incomplete_stream():
    def busy(request):
        return httpx.Response(503, json={"detail": "occupé"})

    def cut(request):
        return httpx.Response(200, text=SSE.split("event: done")[0])

    async def go(handler):
        async with client_for(handler) as client:
            return await load_ask.ask_one(client, "q ?", "rag", None, 10)

    assert run(go(busy)).error == "HTTP 503"
    assert run(go(cut)).error == "réponse incomplète"


def test_table_and_errors():
    level = load_ask.Level(
        2,
        [
            load_ask.Result(
                queued_s=0.3,
                queued_position=1,
                meta_s=0.5,
                first_token_s=1.0,
                total_s=4.0,
                completion_tokens=100,
            ),
            load_ask.Result(meta_s=0.7, first_token_s=3.0, total_s=6.0, completion_tokens=100),
            load_ask.Result(error="HTTP 503"),
        ],
        wall_s=10.0,
    )
    [_, _, row] = load_ask.table([level])
    assert row == "| 2 | 3 | 1 | 1 | 0.5 / 0.7 | 0.6 / 0.7 | 2.0 / 3.0 | 5.0 / 6.0 | 12.0 | 33 |"
    assert load_ask.errors([level]) == ["- 2 utilisateurs : HTTP 503 × 1"]


def test_questions_fall_back_to_a_generic_list(monkeypatch, tmp_path):
    monkeypatch.setattr(load_ask, "ROOT", tmp_path)  # aucun fichier de questions
    assert load_ask.load_questions("rag") == load_ask.GENERIC
    monkeypatch.setattr(load_ask, "ROOT", ROOT)
    assert len(load_ask.load_questions("sql")) == 19


def test_writing_speed():
    speed = load_ask.writing_speed
    assert speed(load_ask.Result(first_token_s=1.0, total_s=3.0, completion_tokens=101)) == 50
    # Réponse arrivée d'un bloc, ou trop courte : rien à mesurer
    assert speed(load_ask.Result(first_token_s=1.0, total_s=1.01, completion_tokens=80)) is None
    assert speed(load_ask.Result(first_token_s=1.0, total_s=2.0, completion_tokens=1)) is None
    assert speed(load_ask.Result(error="HTTP 503")) is None
