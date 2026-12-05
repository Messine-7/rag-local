"""Observabilité des questions (phase 7.3) : durée de chaque étape de POST /ask.

Pour chaque question, un chronomètre (Timer) relève la durée des étapes : attente dans la
file, aiguillage, reformulation, embedding, recherche, schéma et génération du SQL,
exécution du SQL, préparation, premier mot, écriture de la réponse, enregistrement. À la
fin, une ligne JSON par question sur le logger « rag.questions » (lisible par
« docker compose logs api »), et l'entrée est gardée en mémoire pour GET /admin/stats
(médiane et p95 de chaque étape sur les dernières questions), et en base dans
question_stats (save_entry, phase 8.4) pour la supervision.

Métadonnées seulement, comme le journal d'accès : jamais le texte de la question ni de la
réponse. Durées en millisecondes.
"""

import json
import logging
import statistics
import sys
import time
from collections import Counter, deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

# Une ligne JSON par question, sans préfixe : facile à filtrer (grep, jq)
question_log = logging.getLogger("rag.questions")
if not question_log.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    question_log.addHandler(_handler)
    question_log.setLevel(logging.INFO)
    question_log.propagate = False

# Ordre d'affichage des étapes (GET /admin/stats)
STEPS = (
    "queue_wait",
    "route",
    "rewrite",
    "embed",
    "search",
    "schema",
    "sql_generate",
    "sql_execute",
    "prepare",
    "first_token",
    "generate",
    "save",
    "total",
)


class Timer:
    """Chronomètre d'une question : durées par étape (cumulées si l'étape se répète, comme
    une nouvelle tentative de SQL), instants depuis l'envoi, et champs descriptifs."""

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.steps: dict[str, float] = {}
        self.fields: dict[str, Any] = {}

    def elapsed(self) -> float:
        return time.perf_counter() - self.start

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        begin = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = self.steps.get(name, 0.0) + time.perf_counter() - begin

    def mark(self, name: str) -> None:
        """Instant depuis l'envoi (premier mot, fin de l'attente) ; gardé la première fois."""
        self.steps.setdefault(name, self.elapsed())

    def entry(self, outcome: str, **fields: Any) -> dict[str, Any]:
        steps = {name: round(seconds * 1000) for name, seconds in self.steps.items()}
        steps["total"] = round(self.elapsed() * 1000)
        return {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "event": "question",
            "outcome": outcome,
            **self.fields,
            **fields,
            "ms": steps,
        }


# Chronomètre de la question en cours : les fonctions appelées (recherche, SQL…) mesurent
# leurs étapes sans le recevoir en paramètre. Propre à chaque tâche asyncio, donc à chaque
# question ; None hors d'une question (POST /ask/route, scripts) : les mesures sont ignorées.
_current: ContextVar[Timer | None] = ContextVar("rag_question_timer", default=None)


def use_timer(timer: Timer) -> None:
    _current.set(timer)


@contextmanager
def step(name: str) -> Iterator[None]:
    """Mesure une étape de la question en cours (sans effet hors d'une question)."""
    timer = _current.get()
    if timer is None:
        yield
        return
    with timer.step(name):
        yield


def _percentile(values: list[int], share: float) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


class AskStats:
    """Dernières questions en mémoire (processus de l'API ; vidé au redémarrage)."""

    def __init__(self, size: int = 500) -> None:
        self.entries: deque[dict[str, Any]] = deque(maxlen=size)

    def record(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)
        question_log.info(json.dumps(entry, ensure_ascii=False))

    def summary(self) -> dict[str, Any]:
        entries = list(self.entries)
        done = [e for e in entries if e["outcome"] == "ok"]
        steps: dict[str, dict[str, int]] = {}
        for name in STEPS:
            values = [e["ms"][name] for e in done if name in e["ms"]]
            if values:
                steps[name] = {
                    "count": len(values),
                    "p50_ms": round(statistics.median(values)),
                    "p95_ms": _percentile(values, 0.95),
                }
        return {
            "questions": len(entries),
            "since": entries[0]["at"] if entries else None,
            "outcomes": dict(Counter(e["outcome"] for e in entries)),
            "modes": dict(Counter(e.get("mode") for e in done if e.get("mode"))),
            "queued": sum(1 for e in entries if e.get("queued")),
            "steps": steps,
        }


# Champs de l'entrée qui ont leur colonne dans question_stats ; le reste va dans detail
_COLUMNS = ("outcome", "status", "mode", "model", "security")
_SKIPPED = ("at", "event", "user_id", "ms")


async def save_entry(conn: psycopg.AsyncConnection, entry: dict[str, Any]) -> None:
    """Mesures d'une question dans question_stats (migration 013), au nom de l'appelant."""
    detail = {k: v for k, v in entry.items() if k not in _COLUMNS and k not in _SKIPPED}
    await conn.execute(
        "INSERT INTO question_stats (user_id, outcome, status, mode, model, security, ms, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            entry.get("user_id"),
            entry["outcome"],
            entry.get("status"),
            entry.get("mode"),
            entry.get("model"),
            entry.get("security"),
            Jsonb(entry.get("ms", {})),
            Jsonb(detail),
        ),
    )
