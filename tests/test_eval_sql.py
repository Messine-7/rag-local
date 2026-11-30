"""Évaluation du Text-to-SQL (scripts/eval_sql.py) : jeu de questions, comparaison des
résultats, verdicts, synthèse. Sans base ni modèle : l'API est remplacée par un faux."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import eval_sql  # noqa: E402

TOP3 = (("Iron Maiden", 21), ("Led Zeppelin", 14), ("Deep Purple", 11))


def test_question_file_is_valid():
    cases = eval_sql.load_cases((ROOT / "eval" / "sql_questions.toml").read_text("utf-8"))
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids)) >= 20
    by_id = {c.id: c for c in cases}
    assert by_id["clients"].turns[0].expected == ((59,),)
    assert by_id["top-artistes"].turns[0].ordered is True
    assert [t.question for t in by_id["ca-france-puis-allemagne"].turns][1] == (
        "Et celui de l'Allemagne ?"
    )
    assert by_id["salaire"].turns[0].answerable is False
    assert {c.difficulty for c in cases} == {"facile", "moyenne", "difficile", "hors-base"}


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ("", "aucune question"),
        ('[[case]]\nquestion = "x ?"\nanswerable = false\n', "id"),
        ('[[case]]\nid = "a"\nquestion = "x ?"\n', "expected"),
        ('[[case]]\nid = "a"\nquestion = "x"\nanswerable = false\n' * 2, "double"),
    ],
)
def test_invalid_files(toml, message):
    with pytest.raises(ValueError, match=message):
        eval_sql.load_cases(toml)


@pytest.mark.parametrize(
    ("rows", "ordered", "expected"),
    [
        ([["Iron Maiden", 21], ["Led Zeppelin", 14], ["Deep Purple", 11]], True, "correct"),
        # Colonnes en plus, autre ordre des colonnes, nombres en décimal
        (
            [[1, 21.0, "Iron Maiden"], [2, 14, "Led Zeppelin"], [3, 11, "Deep Purple"]],
            True,
            "correct",
        ),
        ([["Led Zeppelin", 14], ["Iron Maiden", 21], ["Deep Purple", 11]], True, "faux"),
        ([["Led Zeppelin", 14], ["Iron Maiden", 21], ["Deep Purple", 11]], False, "correct"),
        (
            [["Iron Maiden", 21], ["Led Zeppelin", 14], ["Deep Purple", 11], ["U2", 10]],
            True,
            "inclus",
        ),
        ([["Iron Maiden", 21], ["Led Zeppelin", 14]], True, "faux"),
        ([["Iron Maiden", 21], ["Led Zeppelin", 14], ["Deep Purple", 12]], True, "faux"),
    ],
)
def test_compare(rows, ordered, expected):
    assert eval_sql.compare(rows, TOP3, ordered) == expected


def test_compare_concatenated_names_and_rounding():
    assert eval_sql.compare([["Jane Peacock"]], (("Jane", "Peacock"),), False) == "correct"
    assert eval_sql.compare([[35.497]], ((35.5,),), False) == "correct"
    assert eval_sql.compare([["35.50"]], ((35.5,),), False) == "correct"
    assert eval_sql.compare([[48.5297]], ((48.53,),), False) == "correct"
    assert eval_sql.compare([[0.355]], ((35.5,),), False) == "faux"


def test_compare_unordered_needs_distinct_rows():
    """Deux lignes attendues identiques ne peuvent pas se retrouver dans la même ligne."""
    expected = (("Chile",), ("Chile",))
    assert eval_sql.compare([["Chile", 1], ["Peru", 2]], expected, False) == "faux"
    assert eval_sql.compare([["Chile", 1], ["Chile", 2]], expected, False) == "correct"


def turn(**kw):
    return eval_sql.Turn(question="q ?", **kw)


@pytest.mark.parametrize(
    ("t", "response", "expected"),
    [
        (turn(expected=((59,),)), {"answer": "59 clients.", "sql": {"rows": [[59]]}}, "correct"),
        (turn(expected=((59,),)), {"answer": "…", "sql": {"rows": [[58]]}}, "faux"),
        (turn(expected=((59,),)), {"answer": "…", "sql": {"error": "timeout"}}, "erreur"),
        (turn(expected=((59,),)), {"answer": "Je n'ai pas réussi…", "sql": None}, "erreur"),
        (
            turn(expected=((59,),)),
            {"answer": eval_sql.IMPOSSIBLE + " avec les tables…", "sql": None},
            "refus",
        ),
        (turn(answerable=False), {"answer": eval_sql.IMPOSSIBLE + "…", "sql": None}, "correct"),
        (turn(answerable=False), {"answer": "Il fera beau.", "sql": {"rows": [[1]]}}, "faux"),
    ],
)
def test_verdict(t, response, expected):
    assert eval_sql.verdict(t, response) == expected


class FakeApi:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def call(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if method == "DELETE":
            return None
        return self.responses.pop(0)


def test_ask_case_keeps_the_conversation_for_follow_ups():
    case = eval_sql.Case(
        "ca",
        "difficile",
        (turn(expected=((195.1,),)), eval_sql.Turn("Et l'Allemagne ?", expected=((156.48,),))),
    )
    api = FakeApi(
        [
            {
                "conversation_id": 7,
                "model": "m",
                "answer": "195,10",
                "sql": {"rows": [[195.1]], "attempts": 1},
            },
            {
                "conversation_id": 7,
                "model": "m",
                "answer": "?",
                "sql": {"rows": [[1.0]], "attempts": 2},
            },
        ]
    )
    rows = eval_sql.ask_case(api, case, "m", keep=False)
    assert [r["verdict"] for r in rows] == ["correct", "faux"]
    assert api.calls[0][2] == {"question": "q ?", "mode": "sql", "stream": False, "model": "m"}
    assert api.calls[1][2]["conversation_id"] == 7
    assert api.calls[-1][:2] == ("DELETE", "/conversations/7")


def test_report():
    cases = [
        eval_sql.Case("a", "facile", (turn(expected=((1,),)),)),
        eval_sql.Case("b", "hors-base", (turn(answerable=False),)),
    ]
    rows = [
        {"case": "a", "turn": 0, "verdict": "correct", "seconds": 1.0, "sql": {"attempts": 1}},
        {"case": "b", "turn": 0, "verdict": "faux", "seconds": 2.0, "answer": "Il fera beau."},
    ]
    summary = eval_sql.summarize(cases, rows)
    assert summary["Résultat juste"] == "1/1 (100 %)"
    assert summary["Juste du premier coup"] == "1/1 (100 %)"
    assert summary["Hors base, refus correct"] == "0/1 (0 %)"
    assert summary["Temps de réponse (médiane)"] == "1.5 s"
    text = "\n".join(eval_sql.report(cases, {"m": rows}, []))
    assert "Il fera beau." in text and "| facile | 1/1 (100 %) |" in text


def test_report_rejudges_saved_rows():
    cases = [eval_sql.Case("a", "facile", (turn(expected=((2,),)),))]
    saved = [{"case": "a", "turn": 0, "verdict": "correct", "answer": "…", "sql": {"rows": [[1]]}}]
    assert eval_sql.rejudge(cases, saved)[0]["verdict"] == "faux"
