"""File d'attente devant le serveur de modèles (phase 7.2) : app.llm_queue seule, puis à
travers POST /ask (évènement queued, 503 quand elle est pleine, place toujours rendue)."""

import asyncio
import json
import threading
import time

import pytest

from app.config import load_settings
from app.llm_queue import LLMQueue, QueueFull
from app.main import app
from test_ask import fake_llm, world  # noqa: F401  (fixtures)


def run(coro):
    return asyncio.run(coro)


# --- La file seule ------------------------------------------------------------------------


def test_places_then_waiting_in_order():
    async def go():
        queue = LLMQueue(slots=2, max_waiting=5)
        a, b, c, d = (queue.join() for _ in range(4))
        assert (a.granted, b.granted, c.granted, d.granted) == (True, True, False, False)
        assert (queue.position(c), queue.position(d)) == (1, 2)
        queue.leave(a)  # c passe, d avance
        assert c.granted and await c.wait(timeout=0) is True
        assert queue.position(d) == 1 and queue.active == 2
        queue.leave(d)  # d abandonne avant son tour
        assert queue.waiting == 0
        queue.leave(b)
        queue.leave(c)
        assert queue.active == 0

    run(go())


def test_full_queue_is_refused_with_an_estimate():
    async def go():
        queue = LLMQueue(slots=1, max_waiting=2, initial_seconds=4.0)
        queue.check()  # place libre
        tickets = [queue.join() for _ in range(3)]  # 1 en cours, 2 en attente
        with pytest.raises(QueueFull) as exc:
            queue.check()
        assert exc.value.retry_after == 12  # 3e position × 4 s / 1 place
        queue.leave(tickets[0])
        queue.check()  # une place s'est libérée dans la file

    run(go())


def test_no_waiting_allowed():
    async def go():
        queue = LLMQueue(slots=1, max_waiting=0)
        queue.join()
        with pytest.raises(QueueFull):
            queue.check()

    run(go())


def test_turn_gives_back_the_place_even_on_error_or_cancel():
    async def go():
        queue = LLMQueue(slots=1, max_waiting=5)
        with pytest.raises(RuntimeError):
            async with queue.turn():
                raise RuntimeError
        assert queue.active == 0

        first = queue.join()

        async def waiter():
            async with queue.turn():
                pass

        task = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert queue.waiting == 1
        task.cancel()  # client parti pendant l'attente
        with pytest.raises(asyncio.CancelledError):
            await task
        assert queue.waiting == 0
        queue.leave(first)
        assert queue.active == 0

    run(go())


def test_average_duration_follows_the_answers():
    async def go():
        queue = LLMQueue(slots=1, max_waiting=1, initial_seconds=10.0)
        ticket = queue.join()
        ticket.granted_at -= 5.0  # place gardée 5 s
        queue.leave(ticket)
        assert queue.average_seconds == pytest.approx(9.0, abs=0.01)  # 0,8 × 10 + 0,2 × 5

    run(go())


def test_settings():
    settings = load_settings({})
    assert (settings.llm_max_concurrent, settings.llm_max_queue) == (4, 30)
    custom = load_settings({"LLM_MAX_CONCURRENT": "0", "LLM_MAX_QUEUE": "-3"})
    assert (custom.llm_max_concurrent, custom.llm_max_queue) == (1, 0)


# --- À travers POST /ask ------------------------------------------------------------------


def ask_stream(client, headers):
    response = client.post("/ask", json={"question": "Où tourne Ollama ?"}, headers=headers)
    events = []
    for block in response.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return response, events


@pytest.fixture
def small_queue(anon_client):
    """Une seule place, deux questions en attente au plus."""
    saved = app.state.llm_queue
    app.state.llm_queue = LLMQueue(slots=1, max_waiting=2, initial_seconds=2.0)
    yield app.state.llm_queue
    app.state.llm_queue = saved


def test_place_is_given_back_after_each_answer(anon_client, world, fake_llm, small_queue):  # noqa: F811
    _, events = ask_stream(anon_client, world["bob"])
    assert [e for e, _ in events][0] == "meta"  # place libre : pas d'évènement queued
    anon_client.post(
        "/ask", json={"question": "Où ?", "stream": False}, headers=world["bob"]
    ).raise_for_status()
    fake_llm.fail = True
    _, events = ask_stream(anon_client, world["bob"])
    assert events[-1][0] == "error"
    assert (small_queue.active, small_queue.waiting) == (0, 0)


def test_full_queue_answers_503_at_once(anon_client, world, fake_llm, small_queue):  # noqa: F811
    small_queue.active = 1  # place prise
    small_queue._waiting.extend([object(), object()])  # deux questions en attente
    try:
        response = anon_client.post("/ask", json={"question": "?"}, headers=world["bob"])
    finally:
        small_queue.active = 0
        small_queue._waiting.clear()
    assert response.status_code == 503
    assert response.headers["retry-after"] == "6"  # 3e position × 2 s / 1 place
    assert "réessayez" in response.json()["detail"]
    assert fake_llm.calls == []


def test_waiting_question_is_told_its_position(anon_client, world, fake_llm, small_queue):  # noqa: F811
    """Une place occupée : la question attend, reçoit queued, puis sa réponse dès que la
    place se libère."""
    portal = anon_client.portal
    busy = portal.call(lambda: _join(small_queue))
    result = {}

    def question():
        result["response"], result["events"] = ask_stream(anon_client, world["bob"])

    thread = threading.Thread(target=question)
    thread.start()
    deadline = time.monotonic() + 5
    while small_queue.waiting == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert small_queue.waiting == 1
    portal.call(small_queue.leave, busy)  # la place se libère
    thread.join(timeout=10)
    names = [e for e, _ in result["events"]]
    assert names[:2] == ["queued", "meta"] and names[-1] == "done"
    assert result["events"][0][1] == {"position": 1, "wait_s": 2.0}
    assert (small_queue.active, small_queue.waiting) == (0, 0)


async def _join(queue: LLMQueue):
    return queue.join()
