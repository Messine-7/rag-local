"""Évalue le Text-to-SQL (POST /ask, mode sql) : la requête du modèle donne-t-elle le bon
résultat ?

Sert à choisir le modèle du mode sql et à juger les prompts. Bibliothèque standard de Python
uniquement, comme scripts/eval_ask.py (dont il reprend le client HTTP).

Questions : eval/sql_questions.toml (versionné : Chinook est public). Chaque question a une
requête de référence et son résultat attendu. La requête du modèle est jugée sur son
résultat (« execution accuracy »), pas sur son texte : deux requêtes différentes peuvent
être justes. Comparaison ligne à ligne : les valeurs d'une ligne attendue (mots, nombres
arrondis à 0,1) doivent toutes se retrouver dans une ligne obtenue ; colonnes en plus et
noms concaténés (« Jane Peacock ») sont donc acceptés ; ordre des lignes vérifié si
ordered = true.

Verdicts :
  correct  autant de lignes que prévu, toutes retrouvées
  inclus   toutes les lignes attendues, plus d'autres (LIMIT oublié, jointure externe…)
  faux     résultat différent
  erreur   pas de requête valable (refus de sqlglot ou de Postgres, erreur SQL, délai)
  refus    le modèle dit ne pas pouvoir répondre alors que la base le permet
Question hors base (answerable = false) : correct si le modèle dit ne pas pouvoir répondre.

Depuis le laptop, avec la clé API d'un compte qui lit toutes les tables (un admin) :

    RAG_TOKEN=rag_k_... python scripts/eval_sql.py --url https://pc-fixe.<tailnet>.ts.net \\
        --model gemma4:12b --model mistral-small3.2:24b

Sortie : tableau Markdown par modèle (résultats justes, par difficulté, essais, temps), les
échecs avec la requête du modèle, et le détail en JSONL dans eval/results/ (non versionné).
--report refait la synthèse à partir de fichiers JSONL, sans reposer les questions.
"""

import argparse
import json
import os
import re
import statistics
import sys
import time
import tomllib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from eval_ask import Api, ApiError, table_lines

ROOT = Path(__file__).resolve().parent.parent
# Début des réponses fixes de l'API (app.text_to_sql)
IMPOSSIBLE = "Je ne peux pas répondre à cette question"
NO_TABLE = "Vous n'avez accès à aucune table"
VERDICTS = ("correct", "inclus", "faux", "erreur", "refus")


# --- Jeu de questions ---------------------------------------------------------------------


@dataclass(frozen=True)
class Turn:
    question: str
    answerable: bool = True
    sql: str = ""  # requête de référence (documentation, et pour recalculer expected)
    expected: tuple[tuple[Any, ...], ...] = ()
    ordered: bool = False


@dataclass(frozen=True)
class Case:
    id: str
    difficulty: str
    turns: tuple[Turn, ...]  # la question, puis ses questions de suivi


def _turn(raw: dict[str, Any], where: str) -> Turn:
    question = str(raw.get("question", "")).strip()
    if not question:
        raise ValueError(f"{where} : question manquante")
    answerable = bool(raw.get("answerable", True))
    expected = tuple(tuple(row) for row in raw.get("expected", []))
    if answerable and not expected:
        raise ValueError(f"{where} : expected manquant (ou answerable = false)")
    return Turn(
        question=question,
        answerable=answerable,
        sql=str(raw.get("sql", "")),
        expected=expected,
        ordered=bool(raw.get("ordered", False)),
    )


def load_cases(text: str) -> list[Case]:
    data = tomllib.loads(text)
    cases: list[Case] = []
    for n, raw in enumerate(data.get("case", []), start=1):
        case_id = str(raw.get("id", "")).strip()
        if not case_id:
            raise ValueError(f"question {n} : id manquant")
        if any(c.id == case_id for c in cases):
            raise ValueError(f"id en double : {case_id}")
        turns = [_turn(raw, case_id)]
        turns += [_turn(t, f"{case_id} (suite)") for t in raw.get("suite", [])]
        cases.append(Case(case_id, str(raw.get("difficulty", "")), tuple(turns)))
    if not cases:
        raise ValueError("aucune question ([[case]])")
    return cases


# --- Comparaison des résultats ------------------------------------------------------------


def tokens(row: list[Any] | tuple[Any, ...]) -> Counter[str]:
    """Valeurs d'une ligne, comparables : mots en minuscules, nombres arrondis à 0,1."""
    found: Counter[str] = Counter()
    for value in row:
        if value is None:
            continue
        if isinstance(value, bool):
            found[str(value).lower()] += 1
        elif isinstance(value, int | float):
            rounded = round(float(value), 1)
            found[str(int(rounded)) if rounded.is_integer() else f"{rounded:.1f}"] += 1
        else:
            text = str(value).strip().lower()
            # Un nombre écrit en texte ("35.50") se compare comme un nombre
            try:
                found.update(tokens([float(text)]))
            except ValueError:
                found.update(text.split())
    return found


def _contains(got: Counter[str], want: Counter[str]) -> bool:
    return all(got[k] >= n for k, n in want.items())


def _match_unordered(got: list[Counter[str]], want: list[Counter[str]]) -> bool:
    """Chaque ligne attendue trouve une ligne obtenue différente qui la contient (couplage
    par recherche de chemins augmentants : quelques dizaines de lignes au plus)."""
    owner: dict[int, int] = {}  # ligne obtenue -> ligne attendue

    def place(i: int, seen: set[int]) -> bool:
        for j, row in enumerate(got):
            if j in seen or not _contains(row, want[i]):
                continue
            seen.add(j)
            if j not in owner or place(owner[j], seen):
                owner[j] = i
                return True
        return False

    return all(place(i, set()) for i in range(len(want)))


def compare(rows: list[list[Any]], expected: tuple[tuple[Any, ...], ...], ordered: bool) -> str:
    """correct, inclus ou faux (voir le docstring du module)."""
    got = [tokens(r) for r in rows]
    want = [tokens(r) for r in expected]
    if len(got) < len(want):
        return "faux"
    if ordered:
        ok = all(_contains(g, w) for g, w in zip(got, want, strict=False))
    else:
        ok = _match_unordered(got, want)
    if not ok:
        return "faux"
    return "correct" if len(got) == len(want) else "inclus"


def verdict(turn: Turn, response: dict[str, Any]) -> str:
    answer = response.get("answer", "")
    sql = response.get("sql")
    refused = answer.startswith((IMPOSSIBLE, NO_TABLE))
    if not turn.answerable:
        return "correct" if refused else "faux"
    if refused:
        return "refus"
    if not sql or sql.get("error"):
        return "erreur"
    return compare(sql.get("rows", []), turn.expected, turn.ordered)


# --- Déroulé ------------------------------------------------------------------------------


def ask_case(api: Api, case: Case, model: str | None, keep: bool) -> list[dict[str, Any]]:
    """Pose la question puis ses suites dans une même conversation ; une ligne par tour."""
    rows: list[dict[str, Any]] = []
    conversation_id = None
    for k, turn in enumerate(case.turns):
        payload: dict[str, Any] = {"question": turn.question, "mode": "sql", "stream": False}
        if model:
            payload["model"] = model
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        row: dict[str, Any] = {"case": case.id, "turn": k, "question": turn.question}
        start = time.perf_counter()
        try:
            response = api.call("POST", "/ask", payload)
        except ApiError as exc:
            row |= {"model": model, "api_error": str(exc), "verdict": "erreur"}
            rows.append(row)
            break  # suites sans objet
        conversation_id = response["conversation_id"]
        sql = response.get("sql") or {}
        row |= {
            "model": response.get("model"),
            "answer": response.get("answer", ""),
            "sql": sql,
            "seconds": round(time.perf_counter() - start, 2),
            "verdict": verdict(turn, response),
        }
        rows.append(row)
    if conversation_id is not None and not keep:
        try:
            api.call("DELETE", f"/conversations/{conversation_id}")
        except ApiError as exc:
            print(f"  conversation {conversation_id} non supprimée : {exc}", file=sys.stderr)
    return rows


def rejudge(cases: list[Case], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Verdicts recalculés avec les questions et les règles actuelles (--report)."""
    turns = {(c.id, k): t for c in cases for k, t in enumerate(c.turns)}
    out = []
    for r in rows:
        turn = turns.get((r["case"], r["turn"]))
        if turn is None:
            continue
        if "answer" in r:
            r = r | {"verdict": verdict(turn, {"answer": r["answer"], "sql": r.get("sql")})}
        out.append(r)
    return out


# --- Synthèse -----------------------------------------------------------------------------


def _pct(hits: int, total: int) -> str:
    return f"{hits}/{total} ({100 * hits / total:.0f} %)" if total else "—"


def summarize(cases: list[Case], rows: list[dict[str, Any]]) -> dict[str, str]:
    turns = {(c.id, k): t for c in cases for k, t in enumerate(c.turns)}
    answerable = [r for r in rows if turns[(r["case"], r["turn"])].answerable]
    outside = [r for r in rows if not turns[(r["case"], r["turn"])].answerable]
    count = Counter(r["verdict"] for r in answerable)
    attempts = [r["sql"].get("attempts", 0) for r in answerable if r.get("sql")]
    first = sum(
        1 for r in answerable if r["verdict"] == "correct" and r["sql"].get("attempts") == 1
    )
    seconds = [r["seconds"] for r in rows if "seconds" in r]
    return {
        "Résultat juste": _pct(count["correct"], len(answerable)),
        "Juste, lignes en plus": _pct(count["inclus"], len(answerable)),
        "Résultat faux": _pct(count["faux"], len(answerable)),
        "Pas de requête valable": _pct(count["erreur"], len(answerable)),
        "Refus à tort": _pct(count["refus"], len(answerable)),
        "Juste du premier coup": _pct(first, len(answerable)),
        "Essais par requête (moyenne)": f"{statistics.mean(attempts):.2f}" if attempts else "—",
        "Hors base, refus correct": _pct(
            sum(r["verdict"] == "correct" for r in outside), len(outside)
        ),
        "Temps de réponse (médiane)": f"{statistics.median(seconds):.1f} s" if seconds else "—",
    }


def by_difficulty(cases: list[Case], rows: list[dict[str, Any]]) -> dict[str, str]:
    level = {c.id: c.difficulty or "—" for c in cases}
    groups: dict[str, list[str]] = {}
    for r in rows:
        groups.setdefault(level[r["case"]], []).append(r["verdict"])
    return {
        name: _pct(sum(v == "correct" for v in verdicts), len(verdicts))
        for name, verdicts in groups.items()
    }


def failures(cases: list[Case], rows: list[dict[str, Any]]) -> list[str]:
    turns = {(c.id, k): t for c in cases for k, t in enumerate(c.turns)}
    lines = []
    for r in rows:
        if r["verdict"] == "correct":
            continue
        turn = turns[(r["case"], r["turn"])]
        sql = r.get("sql") or {}
        label = f"{r['case']}" + (f" (suite {r['turn']})" if r["turn"] else "")
        lines.append(f"- **{label}** — {r['verdict']} — {turn.question}")
        if r.get("api_error"):
            lines.append(f"  - API : {r['api_error']}")
        if sql.get("query"):
            lines.append(f"  - requête : `{sql['query']}`")
        if sql.get("error"):
            lines.append(f"  - erreur : {sql['error']}")
        if r["verdict"] == "refus" or not turn.answerable:
            lines.append(f"  - réponse : {r.get('answer', '')[:200]}")
        elif r["verdict"] in ("faux", "inclus"):
            got = sql.get("rows", [])
            lines.append(
                f"  - obtenu ({len(got)} lignes) : {json.dumps(got[:3], ensure_ascii=False)}"
            )
            lines.append(f"  - attendu : {json.dumps(turn.expected[:3], ensure_ascii=False)}")
    return lines


def report(
    cases: list[Case], runs: dict[str, list[dict[str, Any]]], header: list[str]
) -> list[str]:
    lines = ["# Évaluation du Text-to-SQL (POST /ask, mode sql)", "", *header]
    lines += table_lines("Mesure", {m: summarize(cases, rows) for m, rows in runs.items()})
    lines += table_lines(
        "Résultat juste, par difficulté",
        {m: by_difficulty(cases, rows) for m, rows in runs.items()},
    )
    for model, rows in runs.items():
        lines += ["", f"## Échecs — {model}", ""]
        lines += failures(cases, rows) or ["aucun"]
    return lines


def load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8000", help="adresse de l'API")
    parser.add_argument(
        "--token",
        default=os.environ.get("RAG_TOKEN", ""),
        help="jeton ou clé API d'un compte qui lit toutes les tables (défaut : RAG_TOKEN)",
    )
    parser.add_argument("--questions", type=Path, default=ROOT / "eval" / "sql_questions.toml")
    parser.add_argument(
        "--model", action="append", help="modèle évalué (option répétable ; défaut : de l'API)"
    )
    parser.add_argument("--only", action="append", help="seulement ces questions (id)")
    parser.add_argument("--keep", action="store_true", help="garder les conversations créées")
    parser.add_argument("--timeout", type=float, default=600.0, help="délai max par requête (s)")
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "results")
    parser.add_argument(
        "--report",
        type=Path,
        nargs="+",
        metavar="JSONL",
        help="refaire la synthèse à partir de résultats enregistrés, sans reposer les questions",
    )
    args = parser.parse_args()
    if not args.token and not args.report:
        parser.error("jeton requis : --token ou variable RAG_TOKEN (l'API exige une connexion)")
    try:
        cases = load_cases(args.questions.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        parser.error(f"{args.questions} : {exc}")
    if args.only:
        cases = [c for c in cases if c.id in args.only]
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    total = sum(len(c.turns) for c in cases)
    header = [f"- Questions : `{args.questions.name}` ({len(cases)}, {total} avec les suites)"]

    runs: dict[str, list[dict[str, Any]]] = {}
    if args.report:
        for path in args.report:
            try:
                rows = rejudge(cases, load_rows(path))
            except (OSError, ValueError, KeyError) as exc:
                parser.error(f"{path} : {exc}")
            model = next((r["model"] for r in rows if r.get("model")), path.stem)
            runs[model] = rows
            header.append(f"- Résultats : `{path.name}`")
    else:
        api = Api(args.url, args.token, args.timeout)
        header += [f"- API : {args.url}", f"- Date : {datetime.now():%Y-%m-%d %H:%M}"]
        for model in args.model or [None]:
            label = model or "défaut de l'API"
            print(f"{label} : {len(cases)} questions", file=sys.stderr)
            rows = []
            start = time.perf_counter()
            for i, case in enumerate(cases, start=1):
                rows += ask_case(api, case, model, args.keep)
                print(f"  {i}/{len(cases)} {case.id} : {rows[-1]['verdict']}", file=sys.stderr)
            print(f"  en {time.perf_counter() - start:.0f} s", file=sys.stderr)
            name = re.sub(r"[^\w.-]", "_", model or "defaut")
            details = args.out / f"{stamp}-sql-{name}.jsonl"
            details.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
            )
            print(f"  détail : {details}", file=sys.stderr)
            runs[label] = rows
            header.append(f"- Résultats ({label}) : `{details.name}`")

    text = "\n".join(report(cases, runs, header)) + "\n"
    summary = args.out / f"{stamp}-sql-synthese.md"
    summary.write_text(text, encoding="utf-8")
    print(text)
    print(f"Synthèse : {summary}", file=sys.stderr)


if __name__ == "__main__":
    main()
