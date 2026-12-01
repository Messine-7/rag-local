"""Test de charge de POST /ask : N utilisateurs simultanés, réponses en streaming (SSE).

Phase 7.1 : mesure de bout en bout, à travers l'API (connexion, recherche ou SQL, modèle),
là où scripts/bench_ollama.py mesure le serveur de modèles seul. Pour chaque palier (1, 5,
10, 20 utilisateurs par défaut), les utilisateurs démarrent ensemble et posent chacun
--questions questions à la suite, chacune dans une nouvelle conversation (supprimée ensuite).

Mesures par question :
- avant meta    : jusqu'à l'évènement meta (reformulation, recherche ou SQL faits) ;
- premier mot   : jusqu'au premier morceau de réponse (ce que l'utilisateur ressent) ;
- total         : jusqu'à l'évènement done ;
- erreurs       : HTTP (503, 401…), évènement error, délai dépassé (--timeout) ;
- mises en file : questions qui ont reçu l'évènement queued (attente annoncée, phase 7.2) ;
  « premier signe de vie » : premier évènement reçu, queued ou meta.

Questions : eval/questions.csv (mode rag) ou eval/sql_questions.toml (mode sql), sinon une
petite liste générique ; elles sont réparties entre les utilisateurs.

Depuis le laptop (chaque question ajoute une ligne au journal d'accès) :

    RAG_TOKEN=rag_k_... uv run scripts/load_ask.py --url https://pc-fixe.<tailnet>.ts.net \\
        --users 1 5 10 20 --questions 3

Le résultat est un tableau Markdown (aucun texte de question ni de réponse), à coller dans
docs/benchmarks/.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

GENERIC = [
    "De quoi parlent les documents ?",
    "Résume le document le plus récent.",
    "Quels sont les points principaux abordés ?",
    "Donne trois définitions importantes.",
]


@dataclass
class Result:
    meta_s: float | None = None
    first_token_s: float | None = None
    total_s: float | None = None
    completion_tokens: int = 0
    error: str | None = None
    route: str | None = None
    queued_s: float | None = None  # premier évènement queued (file d'attente, phase 7.2)
    queued_position: int | None = None  # position annoncée à ce moment


@dataclass
class Level:
    users: int
    results: list[Result] = field(default_factory=list)
    wall_s: float = 0.0


def load_questions(mode: str) -> list[str]:
    """Premières questions du jeu d'évaluation du mode ; liste générique sinon."""
    try:
        if mode == "sql":
            import eval_sql

            text = (ROOT / "eval" / "sql_questions.toml").read_text(encoding="utf-8")
            cases = eval_sql.load_cases(text)
        else:
            import eval_ask

            cases = eval_ask.load_questions(ROOT / "eval" / "questions.csv")
        questions = [c.turns[0].question for c in cases if c.turns[0].answerable]
    except (OSError, ValueError):
        questions = []
    return questions or GENERIC


async def ask_one(
    client: httpx.AsyncClient,
    question: str,
    mode: str,
    model: str | None,
    timeout: float,
    collections: list[str] | None = None,
) -> Result:
    result = Result()
    payload: dict = {"question": question, "mode": mode}
    if model:
        payload["model"] = model
    if collections:
        payload["collections"] = collections
    start = time.perf_counter()
    conversation_id = None
    try:
        async with asyncio.timeout(timeout):
            async with client.stream("POST", "/ask", json=payload) as response:
                if response.status_code != 200:
                    await response.aread()
                    result.error = f"HTTP {response.status_code}"
                    return result
                event = None
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                        continue
                    if not line.startswith("data: "):
                        continue
                    data = json.loads(line[6:])
                    now = time.perf_counter() - start
                    if event == "queued" and result.queued_s is None:
                        result.queued_s = now
                        result.queued_position = data.get("position")
                    elif event == "meta":
                        result.meta_s = now
                        conversation_id = data.get("conversation_id")
                        result.route = data.get("mode")
                    elif event == "token" and result.first_token_s is None:
                        result.first_token_s = now
                    elif event == "done":
                        result.total_s = now
                        result.completion_tokens = data.get("completion_tokens") or 0
                    elif event == "error":
                        result.error = "évènement error"
    except TimeoutError:
        result.error = f"délai dépassé ({timeout:.0f} s)"
    except httpx.HTTPError as exc:
        result.error = type(exc).__name__
    finally:
        if conversation_id is not None:
            try:
                await client.delete(f"/conversations/{conversation_id}")
            except httpx.HTTPError:
                pass
    if result.error is None and result.total_s is None:
        result.error = "réponse incomplète"
    return result


async def run_level(
    url: str, token: str, users: int, questions: list[str], per_user: int, args: argparse.Namespace
) -> Level:
    level = Level(users)
    limits = httpx.Limits(max_connections=users + 5)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        base_url=url, headers=headers, timeout=None, limits=limits
    ) as client:

        async def user(u: int) -> None:
            for k in range(per_user):
                question = questions[(u * per_user + k) % len(questions)]
                level.results.append(
                    await ask_one(
                        client, question, args.mode, args.model, args.timeout, args.collections
                    )
                )

        start = time.perf_counter()
        await asyncio.gather(*(user(u) for u in range(users)))
        level.wall_s = time.perf_counter() - start
    return level


def _stats(values: list[float]) -> str:
    if not values:
        return "—"
    values = sorted(values)
    p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
    return f"{statistics.median(values):.1f} / {p95:.1f}"


def table(levels: list[Level]) -> list[str]:
    lines = [
        "| Utilisateurs | Questions | Erreurs | Mises en file | Premier signe de vie (s) méd."
        " / p95 | Avant meta (s) méd. / p95 | Premier mot (s) méd. / p95 | Total (s) méd. / p95"
        " | Questions / min | Vitesse d'écriture (tok/s) méd. |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for lv in levels:
        ok = [r for r in lv.results if r.error is None]
        speeds = [s for r in ok if (s := writing_speed(r)) is not None]
        lines.append(
            f"| {lv.users} | {len(lv.results)} | {len(lv.results) - len(ok)} "
            f"| {sum(r.queued_s is not None for r in lv.results)} "
            f"| {_stats([s for r in ok if (s := first_sign(r)) is not None])} "
            f"| {_stats([r.meta_s for r in ok if r.meta_s is not None])} "
            f"| {_stats([r.first_token_s for r in ok if r.first_token_s is not None])} "
            f"| {_stats([r.total_s for r in ok if r.total_s is not None])} "
            f"| {60 * len(ok) / lv.wall_s:.1f} "
            f"| {f'{statistics.median(speeds):.0f}' if speeds else '—'} |"
        )
    return lines


def first_sign(r: Result) -> float | None:
    """Premier évènement reçu : queued (mise en file annoncée) ou meta."""
    times = [t for t in (r.queued_s, r.meta_s) if t is not None]
    return min(times) if times else None


def writing_speed(r: Result) -> float | None:
    """Vitesse à laquelle l'utilisateur voit défiler la réponse : tokens écrits entre le
    premier mot et la fin. None si la réponse est arrivée d'un bloc (trop court pour mesurer)."""
    if r.first_token_s is None or r.total_s is None or r.completion_tokens < 2:
        return None
    seconds = r.total_s - r.first_token_s
    if seconds < 0.05:
        return None
    # Le premier morceau est déjà arrivé au début de l'intervalle
    return (r.completion_tokens - 1) / seconds


def errors(levels: list[Level]) -> list[str]:
    lines = []
    for lv in levels:
        counts: dict[str, int] = {}
        for r in lv.results:
            if r.error:
                counts[r.error] = counts.get(r.error, 0) + 1
        if counts:
            detail = ", ".join(f"{e} × {n}" for e, n in counts.items())
            lines.append(f"- {lv.users} utilisateurs : {detail}")
    return lines


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8000", help="adresse de l'API")
    parser.add_argument("--token", default=os.environ.get("RAG_TOKEN", ""))
    parser.add_argument("--users", type=int, nargs="+", default=[1, 5, 10, 20])
    parser.add_argument("--questions", type=int, default=3, help="questions par utilisateur")
    parser.add_argument("--mode", choices=["rag", "sql", "auto"], default="rag")
    parser.add_argument("--model", help="modèle (défaut : celui de l'API)")
    parser.add_argument("--timeout", type=float, default=300.0, help="délai max par question (s)")
    parser.add_argument("--pause", type=float, default=5.0, help="pause entre deux paliers (s)")
    parser.add_argument(
        "--collections", nargs="+", help="limiter la recherche à ces collections (défaut : toutes)"
    )
    args = parser.parse_args()
    if not args.token:
        parser.error("jeton requis : --token ou variable RAG_TOKEN")
    questions = load_questions(args.mode)
    levels = []
    for i, users in enumerate(args.users):
        if i:
            await asyncio.sleep(args.pause)
        print(f"{users} utilisateurs × {args.questions} questions…", file=sys.stderr)
        level = await run_level(args.url, args.token, users, questions, args.questions, args)
        print(f"  en {level.wall_s:.0f} s", file=sys.stderr)
        levels.append(level)
    lines = [
        f"# Test de charge de POST /ask ({datetime.now():%Y-%m-%d %H:%M})",
        "",
        f"- API : {args.url} ; mode {args.mode} ; modèle : {args.model or 'défaut de l API'}"
        + (f" ; collections : {', '.join(args.collections)}" if args.collections else ""),
        f"- {args.questions} questions par utilisateur, {len(questions)} questions différentes",
        "",
        *table(levels),
    ]
    if errs := errors(levels):
        lines += ["", "Erreurs :", *errs]
    print("\n".join(lines))


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
