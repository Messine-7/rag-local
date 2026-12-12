"""Qualité des réponses (migration 018) : réponses signalées comme incorrectes, et résultats
publiés du jeu d'évaluation, lus dans la supervision.

Base de test : voir conftest.py (ignorés sans TEST_DATABASE_URL). Le modèle est le faux de
test_ask.py.
"""

import psycopg
import pytest

from test_ask import ask, fake_llm, world  # noqa: F401 (fixtures)
from test_governance import api_query

METRICS = {
    "questions": 30,
    "errors": 0,
    "k": 6,
    "recall": 0.9,
    "precision": 0.4,
    "mrr": 0.8,
    "correct": 0.95,
}


@pytest.fixture
def answered(anon_client, world, fake_llm):  # noqa: F811
    """bob a posé une question : (conversation_id, message_id de la réponse)."""
    body = ask(anon_client, world["bob"], "Où est hébergée la base ?").json()
    return body["conversation_id"], body["message_id"]


def report(c, headers, message_id, comment=""):
    return c.put(f"/messages/{message_id}/report", json={"comment": comment}, headers=headers)


def test_report_own_answer_and_change_comment(anon_client, world, answered, sql):  # noqa: F811
    conversation_id, message_id = answered
    first = report(anon_client, world["bob"], message_id)
    assert first.status_code == 200, first.text
    assert first.json()["comment"] == ""
    again = report(anon_client, world["bob"], message_id, "  La base est sur le serveur GPU.  ")
    assert again.json()["comment"] == "La base est sur le serveur GPU."
    # Une seule ligne, avec la question et la réponse copiées
    [(question, answer, mode, citations)] = sql(
        "SELECT question, answer, mode, citations FROM answer_reports"
    )
    assert question == "Où est hébergée la base ?"
    assert answer == "D'après le document [1]."
    assert mode == "rag"
    assert citations == [{"n": 1, "filename": "architecture.pdf", "page": 2}]
    # Visible en rouvrant la conversation, sur la réponse seulement
    history = anon_client.get(f"/conversations/{conversation_id}", headers=world["bob"]).json()
    reports = [m["report"] for m in history["history"]]
    assert reports[0] is None
    assert reports[1]["comment"] == "La base est sur le serveur GPU."


def test_withdraw_report(anon_client, world, answered, sql):  # noqa: F811
    _, message_id = answered
    report(anon_client, world["bob"], message_id)
    url = f"/messages/{message_id}/report"
    assert anon_client.delete(url, headers=world["bob"]).status_code == 204
    assert anon_client.delete(url, headers=world["bob"]).status_code == 404
    assert sql("SELECT count(*) FROM answer_reports") == [(0,)]


def test_cannot_report_someone_elses_answer_or_a_question(anon_client, world, answered, sql):  # noqa: F811
    conversation_id, message_id = answered
    # Celle d'un autre : même réponse qu'une réponse inexistante, admins compris
    assert report(anon_client, world["admin"], message_id).status_code == 404
    assert report(anon_client, world["carol"], message_id).status_code == 404
    assert report(anon_client, world["bob"], 99999).status_code == 404
    # La question elle-même ne se signale pas
    assert report(anon_client, world["bob"], message_id - 1).status_code == 404
    assert sql("SELECT count(*) FROM answer_reports") == [(0,)]
    # Ni le signalement d'un autre à retirer
    report(anon_client, world["bob"], message_id)
    url = f"/messages/{message_id}/report"
    assert anon_client.delete(url, headers=world["carol"]).status_code == 404
    assert sql("SELECT count(*) FROM answer_reports") == [(1,)]


def test_comment_is_limited(anon_client, world, answered):  # noqa: F811
    _, message_id = answered
    assert report(anon_client, world["bob"], message_id, "x" * 2001).status_code == 422


def test_rls_forbids_reporting_for_others(anon_client, world, answered, db_url, sql):  # noqa: F811
    """Même par une requête SQL directe sous rag_api, avec le jeton de carol."""
    _, message_id = answered
    ids = dict(sql("SELECT username, id FROM users"))
    insert = (
        "INSERT INTO answer_reports (message_id, user_id, question, answer) VALUES (%s, %s, '', '')"
    )
    for user in ("carol", "bob"):  # la réponse de bob, en son nom ou au nom de bob
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            api_query(db_url, world["carol"], insert, (message_id, ids[user]))
    # Les signalements des autres restent invisibles, sauf pour un admin
    report(anon_client, world["bob"], message_id)
    count = "SELECT count(*) FROM answer_reports"
    assert api_query(db_url, world["carol"], count) == [(0,)]
    assert api_query(db_url, world["bob"], count) == [(1,)]
    assert api_query(db_url, world["admin"], count) == [(1,)]


def test_monitoring_lists_reports_with_their_text(anon_client, world, answered):  # noqa: F811
    conversation_id, message_id = answered
    report(anon_client, world["bob"], message_id, "Faux : c'est sur le NAS.")
    # Supprimer la conversation ne retire pas le signalement
    assert (
        anon_client.delete(f"/conversations/{conversation_id}", headers=world["bob"]).status_code
        == 204
    )
    data = anon_client.get("/admin/monitoring/questions?hours=1", headers=world["admin"]).json()
    assert data["totals"]["reported"] == 1
    [entry] = data["reports"]
    assert entry["username"] == "bob"
    assert entry["comment"] == "Faux : c'est sur le NAS."
    assert entry["question"] == "Où est hébergée la base ?"
    assert entry["conversation_deleted"] is True
    # Réservé aux admins
    refused = anon_client.get("/admin/monitoring/questions", headers=world["bob"])
    assert refused.status_code == 403


def test_evaluations_are_published_and_read_by_admins(anon_client, world):  # noqa: F811
    body = {"model": "gemma4:12b", "questions": "questions.csv", "metrics": METRICS}
    created = anon_client.post("/admin/evaluations", json=body, headers=world["admin"])
    assert created.status_code == 201, created.text
    assert created.json()["metrics"]["recall"] == 0.9
    later = {**body, "model": "gemma4:26b", "metrics": {**METRICS, "recall": 0.95}}
    anon_client.post("/admin/evaluations", json=later, headers=world["admin"])
    listed = anon_client.get("/admin/evaluations", headers=world["admin"]).json()
    assert [e["model"] for e in listed] == ["gemma4:26b", "gemma4:12b"]
    assert listed[1]["metrics"]["precision"] == 0.4
    assert listed[1]["metrics"]["hit_rate"] is None  # non mesuré
    # Non-admin : refusé, dans les deux sens
    assert anon_client.get("/admin/evaluations", headers=world["bob"]).status_code == 403
    assert (
        anon_client.post("/admin/evaluations", json=body, headers=world["bob"]).status_code == 403
    )


@pytest.mark.parametrize(
    "metrics",
    [
        {**METRICS, "recall": 1.5},  # une part reste entre 0 et 1
        {**METRICS, "question_text": "Quel est le salaire de…"},  # aucun champ libre
        {"recall": 0.5},  # nombre de questions obligatoire
    ],
)
def test_evaluation_metrics_are_checked(anon_client, world, metrics):  # noqa: F811
    body = {"model": "gemma4:12b", "metrics": metrics}
    response = anon_client.post("/admin/evaluations", json=body, headers=world["admin"])
    assert response.status_code == 422
