"""Évalue l'aiguillage du mode auto (POST /ask/route) : documents ou base métier ?

Questions dont la bonne source est connue, sans rien générer d'autre (rapide) :
- base : les questions de eval/sql_questions.toml qui ont une réponse dans Chinook ;
- documents : celles de eval/questions.csv (ou .toml), hors questions « hors-corpus ».
Seules les premières questions sont posées : une question de suivi ne se juge qu'avec sa
conversation (mesurée par eval_sql.py et eval_ask.py en mode auto).

Depuis le laptop, avec la clé API d'un compte qui lit les collections et les tables :

    RAG_TOKEN=rag_k_... python scripts/eval_route.py --url https://pc-fixe.<tailnet>.ts.net \\
        --model gemma4:12b --model mistral-small3.2:24b

Sortie : justesse par source et par modèle, questions mal aiguillées, détail en JSONL dans
eval/results/. Le mode auto ne devrait devenir le mode par défaut (ASK_DEFAULT_MODE=auto)
qu'avec un aiguillage quasi parfait sur ce jeu : une question mal aiguillée vers les
documents reçoit une réponse fausse ou vide.
"""

import argparse
import csv
import json
import os
import re
import statistics
import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import eval_ask
import eval_sql
from eval_ask import Api, ApiError, table_lines

ROOT = Path(__file__).resolve().parent.parent
SOURCES = {"sql": "base", "rag": "documents"}


@dataclass(frozen=True)
class Item:
    id: str
    question: str
    expected: str  # rag ou sql


def sql_items(path: Path) -> list[Item]:
    cases = eval_sql.load_cases(path.read_text(encoding="utf-8"))
    return [Item(f"sql:{c.id}", c.turns[0].question, "sql") for c in cases if c.turns[0].answerable]


def document_items(path: Path) -> list[Item]:
    cases = eval_ask.load_questions(path)
    return [Item(f"doc:{c.id}", c.turns[0].question, "rag") for c in cases if c.turns[0].answerable]


def route_items(api: Api, items: list[Item], model: str | None) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        payload: dict[str, Any] = {"question": item.question}
        if model:
            payload["model"] = model
        row: dict[str, Any] = {"id": item.id, "question": item.question, "expected": item.expected}
        start = time.perf_counter()
        try:
            response = api.call("POST", "/ask/route", payload)
        except ApiError as exc:
            row |= {"error": str(exc), "chosen": None, "ok": False}
        else:
            row |= {
                "chosen": response["chosen"],
                "reason": response["reason"],
                "ok": response["chosen"] == item.expected,
                "seconds": round(time.perf_counter() - start, 2),
            }
        rows.append(row)
    return rows


def _pct(hits: int, total: int) -> str:
    return f"{hits}/{total} ({100 * hits / total:.0f} %)" if total else "—"


def summarize(rows: list[dict[str, Any]]) -> dict[str, str]:
    out = {"Bien aiguillées": _pct(sum(r["ok"] for r in rows), len(rows))}
    for source, label in SOURCES.items():
        part = [r for r in rows if r["expected"] == source]
        out[f"Questions sur la {label}" if source == "sql" else "Questions sur les documents"] = (
            _pct(sum(r["ok"] for r in part), len(part))
        )
    reasons = sorted({r.get("reason") for r in rows if r.get("reason") not in (None, "model")})
    out["Sans avis du modèle"] = ", ".join(reasons) or "aucune"
    seconds = [r["seconds"] for r in rows if "seconds" in r]
    out["Temps (médiane)"] = f"{statistics.median(seconds):.2f} s" if seconds else "—"
    return out


def mistakes(rows: list[dict[str, Any]]) -> list[str]:
    lines = []
    for r in rows:
        if r["ok"]:
            continue
        got = SOURCES.get(r.get("chosen") or "", "erreur")
        detail = f" ({r['error']})" if r.get("error") else f" ({r.get('reason')})"
        lines.append(
            f"- **{r['id']}** — attendu {SOURCES[r['expected']]}, choisi {got}{detail} — "
            f"{r['question']}"
        )
    return lines


def report(runs: dict[str, list[dict[str, Any]]], header: list[str]) -> list[str]:
    lines = ["# Évaluation de l'aiguillage (mode auto)", "", *header]
    lines += table_lines("Mesure", {m: summarize(rows) for m, rows in runs.items()})
    for model, rows in runs.items():
        lines += ["", f"## Mal aiguillées — {model}", ""]
        lines += mistakes(rows) or ["aucune"]
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:8000", help="adresse de l'API")
    parser.add_argument("--token", default=os.environ.get("RAG_TOKEN", ""))
    parser.add_argument("--sql-questions", type=Path, default=ROOT / "eval" / "sql_questions.toml")
    parser.add_argument(
        "--questions",
        type=Path,
        help="questions sur les documents (défaut : eval/questions.csv, sinon .toml)",
    )
    parser.add_argument("--model", action="append", help="modèle évalué (option répétable)")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--out", type=Path, default=ROOT / "eval" / "results")
    args = parser.parse_args()
    if not args.token:
        parser.error("jeton requis : --token ou variable RAG_TOKEN")
    if args.questions is None:
        csv_file = ROOT / "eval" / "questions.csv"
        args.questions = csv_file if csv_file.exists() else ROOT / "eval" / "questions.toml"
    try:
        items = sql_items(args.sql_questions) + document_items(args.questions)
    except (OSError, ValueError, csv.Error, tomllib.TOMLDecodeError) as exc:
        parser.error(str(exc))
    counts = {s: sum(i.expected == s for i in items) for s in SOURCES}
    header = [
        f"- Questions : {counts['sql']} sur la base (`{args.sql_questions.name}`), "
        f"{counts['rag']} sur les documents (`{args.questions.name}`)",
        f"- API : {args.url}",
        f"- Date : {datetime.now():%Y-%m-%d %H:%M}",
    ]
    api = Api(args.url, args.token, args.timeout)
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    runs: dict[str, list[dict[str, Any]]] = {}
    for model in args.model or [None]:
        label = model or "défaut de l'API"
        print(f"{label} : {len(items)} questions", file=sys.stderr)
        rows = route_items(api, items, model)
        name = re.sub(r"[^\w.-]", "_", model or "defaut")
        details = args.out / f"{stamp}-route-{name}.jsonl"
        details.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        runs[label] = rows
        header.append(f"- Résultats ({label}) : `{details.name}`")
    text = "\n".join(report(runs, header)) + "\n"
    summary = args.out / f"{stamp}-route-synthese.md"
    summary.write_text(text, encoding="utf-8")
    print(text)
    print(f"Synthèse : {summary}", file=sys.stderr)


if __name__ == "__main__":
    main()
