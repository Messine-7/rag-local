"""Qualité des réponses (app.quality) : signaler une réponse incorrecte, et publier ou lire
les résultats du jeu d'évaluation.

- PUT /messages/{id}/report : signaler une de ses réponses (commentaire facultatif) ; à
  nouveau : remplace le commentaire. DELETE : retirer le signalement.
- POST /admin/evaluations : mesures d'un passage de scripts/eval_ask.py (--publish) ;
  GET /admin/evaluations : les dernières, pour la supervision.
Les signalements eux-mêmes sont lus par la supervision (GET /admin/monitoring/questions).
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from app.auth import CallerDB, CurrentUser
from app.quality import (
    MAX_COMMENT,
    UnknownMessage,
    add_evaluation,
    list_evaluations,
    report_answer,
    withdraw_report,
)

router = APIRouter(tags=["qualité"])
admin_router = APIRouter(prefix="/admin", tags=["qualité"])

MessageId = Annotated[int, Path(ge=1)]


class ReportIn(BaseModel):
    comment: str = Field(default="", max_length=MAX_COMMENT, description="Ce qui ne va pas")


class ReportOut(BaseModel):
    message_id: int
    comment: str
    at: datetime


@router.put("/messages/{message_id}/report")
async def report(
    message_id: MessageId, req: ReportIn, conn: CallerDB, user: CurrentUser
) -> ReportOut:
    """Signale une de ses réponses comme incorrecte. La question et la réponse deviennent
    lisibles par les admins (supervision)."""
    try:
        return ReportOut(**await report_answer(conn, user.id, message_id, req.comment))
    except UnknownMessage as exc:
        raise HTTPException(status_code=404, detail="réponse inconnue") from exc


@router.delete("/messages/{message_id}/report", status_code=204)
async def withdraw(message_id: MessageId, conn: CallerDB) -> None:
    if not await withdraw_report(conn, message_id):
        raise HTTPException(status_code=404, detail="aucun signalement sur cette réponse")


Fraction = Annotated[float | None, Field(ge=0, le=1)]


class EvaluationMetrics(BaseModel):
    """Mesures d'un passage du jeu d'évaluation ; parts entre 0 et 1, None : non mesuré."""

    model_config = ConfigDict(extra="forbid")

    questions: int = Field(ge=0, description="Tours de question posés (suites comprises)")
    errors: int = Field(default=0, ge=0)
    k: float | None = Field(default=None, ge=0, description="Extraits par question (médiane)")
    recall: Fraction = None  # rappel@k : part des pages (ou documents) attendues retrouvées
    precision: Fraction = None  # précision@k : part des extraits venant d'une page attendue
    mrr: Fraction = None  # moyenne de 1 / rang du premier bon extrait
    hit_rate: Fraction = None  # un bon document au moins parmi les extraits
    cites_expected: Fraction = None
    correct: Fraction = None
    correct_or_partial: Fraction = None
    refusal_ok: Fraction = None  # hors documents : l'assistant dit ne pas savoir
    keywords: Fraction = None
    latency_p50_s: float | None = Field(default=None, ge=0)
    retrieval_cases: int | None = Field(default=None, ge=0)  # tours mesurés pour la recherche
    judged_cases: int | None = Field(default=None, ge=0)


class EvaluationIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    questions: str = Field(default="", max_length=200, description="Fichier de questions")
    judge: str = Field(default="", max_length=200, description="Modèle juge ; vide : aucun")
    metrics: EvaluationMetrics


class EvaluationOut(BaseModel):
    id: int
    at: datetime
    model: str
    questions: str
    judge: str
    metrics: dict[str, Any]


@admin_router.post("/evaluations", status_code=201)
async def publish_evaluation(req: EvaluationIn, conn: CallerDB, user: CurrentUser) -> EvaluationOut:
    row = await add_evaluation(
        conn,
        user.id,
        model=req.model,
        questions=req.questions,
        judge=req.judge,
        metrics=req.metrics.model_dump(),
    )
    return EvaluationOut(**row)


@admin_router.get("/evaluations")
async def evaluations(
    conn: CallerDB, limit: Annotated[int, Query(ge=1, le=200)] = 20
) -> list[EvaluationOut]:
    """Dernières évaluations publiées (scripts/eval_ask.py --publish)."""
    return [EvaluationOut(**row) for row in await list_evaluations(conn, limit)]
