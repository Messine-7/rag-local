"""Évaluation de l'aiguillage (scripts/eval_route.py). Sans base ni modèle : faux client."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import eval_route  # noqa: E402
from eval_ask import ApiError  # noqa: E402


def test_items_come_from_both_question_files():
    sql = eval_route.sql_items(ROOT / "eval" / "sql_questions.toml")
    assert len(sql) == 19  # questions avec réponse, sans les suites ni le hors base
    assert {i.expected for i in sql} == {"sql"} and sql[0].id == "sql:clients"
    docs = eval_route.document_items(ROOT / "eval" / "questions.example.toml")
    assert docs and {i.expected for i in docs} == {"rag"}
    assert all(i.id.startswith("doc:") for i in docs)


class FakeApi:
    def call(self, method, path, payload=None):
        assert (method, path) == ("POST", "/ask/route")
        if "panne" in payload["question"]:
            raise ApiError("HTTP 503")
        chosen = "sql" if "combien" in payload["question"].lower() else "rag"
        return {"chosen": chosen, "reason": "model", "fallback": False}


def test_route_items_and_report():
    items = [
        eval_route.Item("sql:a", "Combien de clients ?", "sql"),
        eval_route.Item("sql:b", "Quel genre rapporte le plus ?", "sql"),
        eval_route.Item("doc:c", "Combien coûte le projet Alpha ?", "rag"),
        eval_route.Item("doc:d", "Que dit la procédure ?", "rag"),
        eval_route.Item("doc:e", "panne ?", "rag"),
    ]
    rows = eval_route.route_items(FakeApi(), items, "m")
    assert [r["ok"] for r in rows] == [True, False, False, True, False]
    summary = eval_route.summarize(rows)
    assert summary["Bien aiguillées"] == "2/5 (40 %)"
    assert summary["Questions sur la base"] == "1/2 (50 %)"
    assert summary["Questions sur les documents"] == "1/3 (33 %)"
    text = "\n".join(eval_route.report({"m": rows}, []))
    assert "**doc:c** — attendu documents, choisi base (model)" in text
    assert "**doc:e** — attendu documents, choisi erreur (HTTP 503)" in text
