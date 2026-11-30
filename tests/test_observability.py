"""Observabilité des questions (phase 7.3) : chronomètre, ligne JSON par question,
GET /admin/stats."""

import json
import logging
import time

import pytest

from app.llm_queue import LLMQueue
from app.main import app
from app.observability import AskStats, Timer, step, use_timer
from test_ask import fake_llm, world  # noqa: F401  (fixtures)


class Lines(logging.Handler):
    """Récupère les lignes du logger rag.questions (il ne remonte pas au logger racine)."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(record.getMessage()))


@pytest.fixture
def logged():
    handler = Lines()
    logger = logging.getLogger("rag.questions")
    logger.addHandler(handler)
    yield handler.lines
    logger.removeHandler(handler)


# --- Sans API -----------------------------------------------------------------------------


def test_timer_adds_up_repeated_steps_and_keeps_the_first_mark():
    timer = Timer()
    for _ in range(2):
        with timer.step("sql_generate"):
            time.sleep(0.01)
    timer.mark("first_token")
    first = timer.steps["first_token"]
    timer.mark("first_token")
    assert timer.steps["first_token"] == first
    timer.fields["mode"] = "sql"
    entry = timer.entry("ok", status=None)
    assert entry["outcome"] == "ok" and entry["mode"] == "sql" and entry["event"] == "question"
    assert entry["ms"]["sql_generate"] >= 20
    assert entry["ms"]["total"] >= entry["ms"]["sql_generate"]
    assert all(isinstance(v, int) for v in entry["ms"].values())


def test_step_outside_a_question_does_nothing():
    with step("search"):
        pass  # aucun chronomètre en cours : pas d'erreur


def test_summary_percentiles_and_outcomes(logged):
    stats = AskStats(size=3)
    for total in (100, 200, 300, 400):  # la plus ancienne sort (3 au plus)
        stats.record(
            {
                "at": f"t{total}",
                "outcome": "ok",
                "mode": "rag",
                "queued": total > 300,
                "ms": {"total": total, "search": total // 10},
            }
        )
    stats.record({"at": "t", "outcome": "error", "ms": {"total": 5}})
    summary = stats.summary()
    assert summary["questions"] == 3 and summary["since"] == "t300"
    assert summary["outcomes"] == {"ok": 2, "error": 1}
    assert summary["steps"]["total"] == {"count": 2, "p50_ms": 350, "p95_ms": 400}
    assert summary["queued"] == 1
    assert len(logged) == 5 and logged[0]["ms"]["total"] == 100


# --- À travers POST /ask ------------------------------------------------------------------


def ask(c, headers, **extra):
    body = {"question": "Où tourne Ollama ?", **extra}
    return c.post("/ask", json=body, headers=headers)


def test_each_question_is_measured_without_its_text(anon_client, world, fake_llm, logged):  # noqa: F811
    response = ask(anon_client, world["bob"], stream=False)
    assert response.status_code == 200
    [entry] = logged
    assert entry["outcome"] == "ok" and entry["mode"] == "rag" and entry["stream"] is False
    assert entry["requested_mode"] == "rag" and entry["passages"] == 1
    assert entry["prompt_tokens"] == 120 and entry["completion_tokens"] == 8
    for name in ("queue_wait", "embed", "search", "prepare", "first_token", "generate", "save"):
        assert name in entry["ms"], name
    assert entry["ms"]["first_token"] <= entry["ms"]["total"]
    assert "Ollama" not in json.dumps(entry)  # ni la question ni la réponse


def test_streaming_outcomes(anon_client, world, fake_llm, logged):  # noqa: F811
    ask(anon_client, world["bob"])
    fake_llm.fail = True
    ask(anon_client, world["bob"])
    assert [(e["outcome"], e.get("status")) for e in logged] == [("ok", None), ("error", 503)]
    assert logged[0]["stream"] is True and "first_token" in logged[0]["ms"]


def test_full_queue_is_recorded(anon_client, world, fake_llm, logged):  # noqa: F811
    saved = app.state.llm_queue
    app.state.llm_queue = queue = LLMQueue(slots=1, max_waiting=0)
    queue.active = 1
    try:
        assert ask(anon_client, world["bob"]).status_code == 503
    finally:
        app.state.llm_queue = saved
    assert [(e["outcome"], e["status"], e["queued"]) for e in logged] == [("queue_full", 503, True)]


def test_stats_route(anon_client, world, fake_llm):  # noqa: F811
    ask(anon_client, world["bob"], stream=False)
    response = anon_client.get("/admin/stats", headers=world["admin"])
    assert response.status_code == 200
    body = response.json()
    assert body["queue"] == {
        "slots": 4,
        "active": 0,
        "waiting": 0,
        "max_waiting": 30,
        "average_seconds": body["queue"]["average_seconds"],
    }
    assert body["outcomes"]["ok"] >= 1 and body["steps"]["search"]["count"] >= 1
    assert anon_client.get("/admin/stats", headers=world["bob"]).status_code == 403


def test_use_timer_is_per_task():
    import asyncio

    async def question(name: str) -> Timer:
        timer = Timer()
        use_timer(timer)
        await asyncio.sleep(0)
        with step(name):
            await asyncio.sleep(0.01)
        return timer

    async def go():
        return await asyncio.gather(question("search"), question("sql_execute"))

    a, b = asyncio.run(go())
    assert set(a.steps) == {"search"} and set(b.steps) == {"sql_execute"}
