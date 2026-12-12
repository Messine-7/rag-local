"""Qualité des réponses : réponses signalées comme incorrectes, et résultats publiés du jeu
d'évaluation (migration 018).

- Signalement : celui qui a posé la question juge une réponse incorrecte, avec un
  commentaire facultatif. Une réponse non signalée est considérée comme bonne. La question,
  la réponse, le modèle et les extraits sont copiés avec le signalement : l'utilisateur les
  partage ainsi avec les admins (exception voulue à la règle « métadonnées seulement » de la
  supervision, annoncée dans l'interface).
- Évaluations : mesures chiffrées d'un passage de scripts/eval_ask.py (rappel, précision,
  MRR, réponses correctes…), envoyées par --publish ; jamais les questions ni les réponses.

Toutes les fonctions reçoivent la connexion de l'appelant (Row-Level Security) : on ne
signale que ses propres réponses ; seuls les admins lisent tous les signalements et publient
ou lisent les évaluations.
"""

from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

MAX_COMMENT = 2000


class UnknownMessage(Exception):
    """Réponse inexistante, ou dans la conversation d'un autre : même erreur."""


async def report_answer(
    conn: psycopg.AsyncConnection, user_id: int, message_id: int, comment: str
) -> dict[str, Any]:
    """Signale une de ses réponses comme incorrecte ; déjà signalée : remplace le
    commentaire. Renvoie le signalement (message_id, comment, at)."""
    cur = await conn.execute(
        "SELECT conversation_id, content, model, citations, search_query, sql IS NOT NULL"
        " FROM messages WHERE id = %s AND role = 'assistant'",
        (message_id,),
    )
    found = await cur.fetchone()
    if found is None:
        raise UnknownMessage(message_id)
    conversation_id, answer, model, citations, search_query, is_sql = found
    cur = await conn.execute(
        "SELECT content FROM messages WHERE conversation_id = %s AND id < %s AND role = 'user'"
        " ORDER BY id DESC LIMIT 1",
        (conversation_id, message_id),
    )
    question = await cur.fetchone()
    extracts = [
        {"n": c.get("n"), "filename": c.get("filename"), "page": c.get("page")}
        for c in citations or []
    ]
    cur = await conn.execute(
        """INSERT INTO answer_reports (message_id, user_id, comment, question, answer, model,
                                       mode, search_query, citations)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (message_id) DO UPDATE SET comment = EXCLUDED.comment, at = now()
           RETURNING message_id, comment, at""",
        (
            message_id,
            user_id,
            comment.strip()[:MAX_COMMENT],
            question[0] if question else "",
            answer,
            model,
            "sql" if is_sql else "rag",
            search_query,
            Jsonb(extracts),
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return {"message_id": row[0], "comment": row[1], "at": row[2]}


async def withdraw_report(conn: psycopg.AsyncConnection, message_id: int) -> bool:
    """Retire son signalement ; False : aucun signalement de sa part sur cette réponse."""
    cur = await conn.execute(
        "DELETE FROM answer_reports WHERE message_id = %s AND user_id = rag_current_user_id()",
        (message_id,),
    )
    return cur.rowcount == 1


async def _rows(conn: psycopg.AsyncConnection, query: str, params: Any) -> list[dict[str, Any]]:
    cur = await conn.execute(query, params)
    names = [c.name for c in cur.description or []]
    return [dict(zip(names, row, strict=True)) for row in await cur.fetchall()]


async def recent_reports(
    conn: psycopg.AsyncConnection, since: datetime, limit: int = 50
) -> list[dict[str, Any]]:
    """Signalements depuis `since`, du plus récent au plus ancien (admins : tous)."""
    return await _rows(
        conn,
        """SELECT r.id, r.at, u.username, r.comment, r.question, r.answer, r.model, r.mode,
                  r.search_query, r.citations, r.message_id IS NULL AS conversation_deleted
           FROM answer_reports r LEFT JOIN users u ON u.id = r.user_id
           WHERE r.at >= %(since)s ORDER BY r.at DESC LIMIT %(limit)s""",
        {"since": since, "limit": limit},
    )


async def count_reports(conn: psycopg.AsyncConnection, since: datetime) -> int:
    cur = await conn.execute("SELECT count(*) FROM answer_reports WHERE at >= %s", (since,))
    row = await cur.fetchone()
    return row[0] if row else 0


async def add_evaluation(
    conn: psycopg.AsyncConnection,
    user_id: int,
    *,
    model: str,
    questions: str,
    judge: str,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    [row] = await _rows(
        conn,
        """INSERT INTO evaluations (user_id, model, questions, judge, metrics)
           VALUES (%s, %s, %s, %s, %s)
           RETURNING id, at, model, questions, judge, metrics""",
        (user_id, model, questions, judge, Jsonb(metrics)),
    )
    return row


async def list_evaluations(conn: psycopg.AsyncConnection, limit: int) -> list[dict[str, Any]]:
    """Dernières évaluations publiées, de la plus récente à la plus ancienne."""
    return await _rows(
        conn,
        "SELECT id, at, model, questions, judge, metrics FROM evaluations"
        " ORDER BY at DESC, id DESC LIMIT %s",
        (limit,),
    )
