"""Questions sur les documents (phase 5.3) ou sur la base métier (phase 6.3), et historique
des conversations.

POST /ask, mode "rag" (par défaut), dans l'ordre :
1. conversation reprise (conversation_id) ou créée ; question enregistrée ;
2. question de suivi : reformulée pour se comprendre seule (phase 5.4, app.rewrite) ;
3. embedding de cette question (bge-m3), puis recherche hybride parmi les chunks que
   l'appelant peut lire (Row-Level Security) ;
4. prompt : consignes, extraits numérotés, historique récent, question d'origine ;
5. réponse du modèle au fil de l'eau (Server-Sent Events), puis enregistrée avec ses
   citations, ses tokens et sa durée.

Mode "sql" : les étapes 2 et 3 sont remplacées par la génération et l'exécution d'une
requête sur les tables autorisées de la base métier (app.text_to_sql) ; pas de
reformulation, l'historique (requêtes précédentes comprises) est donné au LLM qui écrit le
SQL. La requête, ses colonnes et ses lignes sont renvoyées et gardées avec la réponse.

Mode "auto" (phase 6.5, app.routing) : le modèle choisit d'abord entre documents et base
métier ; une question aiguillée vers la base à laquelle il répond IMPOSSIBLE repart vers
les documents. Le choix est renvoyé (route) et inscrit au journal d'accès. Sans mode dans
la requête : ASK_DEFAULT_MODE (auto avec docker compose).

Base archivizai (app.archivizai), admins seulement : collections=["archivizai"], ou choix du
mode auto. Même déroulement que le mode sql, sur cette base.

Évènements SSE (stream=true, par défaut) :
  meta  {"conversation_id", "model", "mode", "route", "search_query", "citations": [...],
         "sql", "security"}
                                                            avant le premier mot
  token {"text"}                                            morceaux de la réponse
  done  {"message_id", "prompt_tokens", "completion_tokens", "latency_ms"}
  error {"detail"}                                          le modèle a échoué en route
                                                            (ou "status" : 404, 503…)
Avant meta, tant que la question attend sa place dans la file du serveur de modèles
(phase 7.2, app.llm_queue) :
  queued {"position", "wait_s"}                             à chaque changement de position
File pleine (LLM_MAX_QUEUE) : 503 tout de suite, avec Retry-After.
stream=false : une seule réponse JSON, quand tout est fini (scripts, tests).

Tentatives interdites (phase 8.4, app.security) : une question qui tente de détourner les
consignes ou demande de modifier les données reçoit un refus tout fait (mode « blocked »,
sans appel au modèle) ; elle est inscrite au journal d'accès (action « security ») et
signalée dans meta.security {"kind", "reason", "match"}. Une requête SQL de modification
écrite quand même par le modèle, ou refusée par Postgres, est signalée de la même façon.

Chaque question laisse ses mesures dans question_stats (supervision, GET /admin/monitoring).
"""

import asyncio
import dataclasses
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import archivizai
from app.audit import Auditor, client_address
from app.auth import Caller, CallerDB, CurrentCaller, caller_connection
from app.charts import answer_hint, build_chart, chart_request, sql_hint
from app.config import Settings, get_settings
from app.conversations import (
    NO_PASSAGE_ANSWER,
    Message,
    UnknownConversation,
    add_message,
    build_messages,
    citations_of,
    create_conversation,
    delete_conversation,
    get_conversation,
    get_messages,
    list_conversations,
    readable_documents,
)
from app.llm import LLMClient, LLMError, Usage, get_llm
from app.llm_queue import LLMQueue, QueueFull
from app.metier import (
    BusinessTable,
    MetierUnavailable,
    QueryDenied,
    QueryFailed,
    QueryTimeout,
    UnknownTable,
    allowed_tables,
    describe_tables,
    new_grant,
    query_connection,
    run_query,
)
from app.observability import AskStats, Timer, save_entry, step, use_timer
from app.retrieval import search
from app.rewrite import rewrite_question
from app.routing import RouteChoice, accessible_collections, choose_route
from app.security import REFUSALS, Flag, inspect_question, sql_flag
from app.semantic import load_layer, semantic_text, vocabulary_text
from app.text_to_sql import (
    EMPTY_ANSWER,
    IMPOSSIBLE_ANSWER,
    NO_TABLE_ANSWER,
    InvalidQuery,
    build_answer_messages,
    build_sql_messages,
    extract_sql,
    result_rows,
    schema_text,
    validate,
)
from app.voice import oral

log = logging.getLogger(__name__)
router = APIRouter(tags=["questions"])
# Pendant l'attente dans la file : nouvelle position envoyée au plus toutes les secondes
QUEUE_UPDATE_S = 1.0

# Enregistrements de mesures en cours (question_stats) : gardés jusqu'à leur fin
_persisting: set[asyncio.Task[None]] = set()


async def _persist(pool: Any, caller: Caller, entry: dict[str, Any]) -> None:
    try:
        async with caller_connection(pool, caller.token_hash) as conn:
            await save_entry(conn, entry)
    except Exception:  # la supervision ne doit jamais faire échouer une question
        log.exception("mesures de la question non enregistrées")


def _record(stats: AskStats, pool: Any, caller: Caller, entry: dict[str, Any]) -> None:
    """Mesures de la question : en mémoire et dans les logs (stats), et en base, sur une
    connexion à part, sans faire attendre la réponse (même après déconnexion du client)."""
    stats.record(entry)
    task = asyncio.create_task(_persist(pool, caller, entry))
    _persisting.add(task)
    task.add_done_callback(_persisting.discard)


LLM = Annotated[LLMClient, Depends(get_llm)]
Config = Annotated[Settings, Depends(get_settings)]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = Field(default=None, description="Absent : nouvelle conversation")
    model: str | None = Field(
        default=None, description="Un des modèles autorisés ; LLM_MODEL sinon"
    )
    mode: Literal["rag", "sql", "auto"] | None = Field(
        default=None,
        description="rag : documents ; sql : base métier (Text-to-SQL) ; auto : le modèle"
        " choisit. Absent : ASK_DEFAULT_MODE",
    )
    collections: list[str] | None = Field(
        default=None, description="Limiter la recherche à ces collections (parmi les accessibles)"
    )
    stream: bool = Field(default=True, description="Réponse au fil de l'eau (SSE) ou en un bloc")
    voice: bool = Field(
        default=False, description="Mode vocal : réponse courte, faite pour être lue à voix haute"
    )


class Citation(BaseModel):
    n: int  # numéro cité dans la réponse : [n]
    chunk_id: int
    document_id: int
    filename: str
    collection: str
    page: int
    score: float
    excerpt: str


class SqlResult(BaseModel):
    """Mode sql : la requête exécutée (ou la dernière essayée) et son résultat."""

    query: str | None
    source: str = "metier"  # base interrogée : metier ou archivizai
    columns: list[str] = []
    rows: list[list[Any]] = []
    truncated: bool = False  # plus de SQL_MAX_ROWS lignes : seules les premières sont gardées
    tables: list[str] = []  # tables lues, accordées au rôle jetable
    attempts: int
    error: str | None = None  # requête refusée ou en échec
    # Graphique demandé dans la question (app.charts.build_chart), dessiné sous la réponse
    chart: dict[str, Any] | None = None


class RouteOut(BaseModel):
    """Mode auto : source choisie, pourquoi, et repli vers les documents."""

    chosen: str  # rag, sql ou archivizai
    reason: str  # model, no_table, no_collection, collections_filter, unreadable…
    fallback: bool = False  # aiguillée vers la base, qui n'a pas pu répondre


class AskResponse(BaseModel):
    conversation_id: int
    message_id: int
    answer: str
    model: str
    mode: str  # mode effectif : rag, sql, ou blocked (tentative interdite, refusée)
    route: RouteOut | None  # mode auto seulement
    search_query: str | None  # question reformulée pour la recherche, si question de suivi
    citations: list[Citation]
    sql: SqlResult | None
    security: dict[str, str] | None = None  # tentative interdite : kind, reason, match
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


class ConversationOut(BaseModel):
    id: int
    title: str
    messages: int
    created_at: datetime
    updated_at: datetime


class MessageReport(BaseModel):
    comment: str
    at: datetime


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    model: str | None
    citations: list[Citation] | None
    prompt_tokens: int | None
    completion_tokens: int | None
    latency_ms: int | None
    search_query: str | None
    sql: SqlResult | None
    created_at: datetime
    report: MessageReport | None = None  # signalée comme incorrecte par l'utilisateur


class ConversationDetail(ConversationOut):
    history: list[MessageOut]


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _unavailable(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=f"serveur de modèles indisponible : {exc}")


@dataclass
class Plan:
    """Ce qu'il reste à faire après la recherche (rag) ou l'exécution du SQL (sql)."""

    messages: list[dict[str, str]] | None  # prompt de la réponse ; None : réponse toute faite
    fixed_answer: str | None = None  # réponse sans appel au modèle
    citations: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    search_query: str | None = None
    sql: dict[str, Any] | None = None
    model_called: bool = False  # le modèle a servi (génération du SQL comprise)
    usage: Usage = Usage(0, 0)  # tokens déjà consommés (génération du SQL)
    unanswerable: bool = False  # sql : aucune table, ou le modèle a répondu IMPOSSIBLE
    security: dict[str, Any] | None = None  # tentative interdite reconnue (app.security)


@dataclass
class AskContext:
    """Ce que la question connaît avant d'avoir sa place dans la file (aucune connexion)."""

    req: AskRequest
    caller: Caller
    client: str | None
    llm: LLMClient
    settings: Settings
    model: str
    pool: Any
    timer: Timer  # durée de chaque étape (phase 7.3)

    @property
    def start(self) -> float:
        return self.timer.start

    def auditor(self, conn: psycopg.AsyncConnection) -> Auditor:
        return Auditor(conn, self.caller.user.id, self.caller.token_id, self.client)


@dataclass
class Prepared:
    """Après la préparation : conversation, mode effectif, aiguillage, plan de la réponse."""

    conversation_id: int
    mode: str
    route: dict[str, Any] | None
    plan: Plan


@router.post(
    "/ask",
    responses={
        200: {
            "description": "Flux text/event-stream (stream=true) ou AskResponse (stream=false)",
            "content": {"text/event-stream": {}},
        },
        404: {"description": "conversation inconnue"},
        503: {
            "description": "file d'attente pleine (Retry-After), serveur de modèles ou base"
            " métier indisponible"
        },
    },
)
async def ask(
    req: AskRequest,
    request: Request,
    caller: CurrentCaller,
    llm: LLM,
    settings: Config,
) -> Any:
    """Pose une question sur les documents accessibles (réponse avec citations [n]), ou sur
    les tables autorisées de la base métier (mode sql : requête et résultat joints).

    Les questions passent par la file d'attente du serveur de modèles (app.llm_queue) :
    avant d'avoir sa place, une question n'occupe aucune connexion à la base."""
    model = req.model or settings.llm_model
    if model not in settings.llm_allowed_models:
        raise HTTPException(status_code=400, detail=f"modèle non autorisé : {model}")
    pool = request.app.state.pool
    if req.conversation_id is not None:  # 404 tout de suite, sans attendre dans la file
        async with caller_connection(pool, caller.token_hash) as conn:
            try:
                await get_conversation(conn, req.conversation_id)
            except UnknownConversation as exc:
                raise HTTPException(status_code=404, detail="conversation inconnue") from exc
    queue: LLMQueue = request.app.state.llm_queue
    stats: AskStats = request.app.state.ask_stats
    timer = Timer()
    timer.fields.update(
        user_id=caller.user.id,
        model=model,
        stream=req.stream,
        requested_mode=req.mode or settings.ask_default_mode,
        queued=queue.would_wait(),
    )
    try:
        queue.check()
    except QueueFull as exc:
        log.warning("file pleine : %d en cours, %d en attente", queue.active, queue.waiting)
        _record(stats, pool, caller, timer.entry("queue_full", status=503))
        raise HTTPException(
            status_code=503, detail=str(exc), headers={"Retry-After": str(exc.retry_after)}
        ) from exc
    ctx = AskContext(req, caller, client_address(request), llm, settings, model, pool, timer)

    if not req.stream:
        outcome, status = "cancelled", None
        use_timer(timer)
        try:
            async with queue.turn():
                timer.mark("queue_wait")
                # Préparation, réponse et enregistrement dans une même transaction
                async with caller_connection(pool, caller.token_hash) as conn:
                    prepared = await _prepare(ctx, conn)
                    text, usage = await _complete(ctx, prepared)
                    message_id, latency_ms = await _save(ctx, prepared, conn, text, usage)
            outcome = "ok"
        except HTTPException as exc:
            outcome, status = "error", exc.status_code
            timer.fields["error"] = str(exc.detail)[:200]
            raise
        finally:
            _record(stats, pool, caller, timer.entry(outcome, status=status))
        plan = prepared.plan
        return AskResponse(
            conversation_id=prepared.conversation_id,
            message_id=message_id,
            answer=text,
            model=model,
            mode=prepared.mode,
            route=RouteOut(**prepared.route) if prepared.route else None,
            search_query=plan.search_query,
            citations=[Citation(**c) for c in plan.citations],
            sql=SqlResult(**plan.sql) if plan.sql else None,
            security=plan.security,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=latency_ms,
        )

    return StreamingResponse(
        _events(ctx, queue, stats),
        media_type="text/event-stream",
        # Ni cache ni mise en mémoire tampon par un proxy : chaque mot part tout de suite
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _events(ctx: AskContext, queue: LLMQueue, stats: AskStats) -> AsyncIterator[str]:
    """Flux SSE : position dans la file tant qu'il faut attendre, puis la réponse. La place
    est rendue à la fin, même si le client se déconnecte (issue « cancelled » dans les
    mesures)."""
    use_timer(ctx.timer)
    outcome, status = "cancelled", None
    ticket = queue.join()
    try:
        shown = None
        while not ticket.granted:
            position = queue.position(ticket)
            if position != shown:
                yield _sse(
                    "queued",
                    {"position": position, "wait_s": round(queue.estimate(position), 1)},
                )
                shown = position
            await ticket.wait(timeout=QUEUE_UPDATE_S)
        ctx.timer.mark("queue_wait")
        try:
            # Transaction validée avant la réponse : question et journal d'accès enregistrés
            async with caller_connection(ctx.pool, ctx.caller.token_hash) as conn:
                prepared = await _prepare(ctx, conn)
        except HTTPException as exc:
            outcome, status = "error", exc.status_code
            ctx.timer.fields["error"] = str(exc.detail)[:200]
            yield _sse("error", {"detail": exc.detail, "status": exc.status_code})
            return
        plan = prepared.plan
        yield _sse(
            "meta",
            {
                "conversation_id": prepared.conversation_id,
                "model": ctx.model,
                "mode": prepared.mode,
                "route": prepared.route,
                "search_query": plan.search_query,
                "citations": plan.citations,
                "sql": plan.sql,
                "security": plan.security,
            },
        )
        parts: list[str] = []
        usage = Usage(0, 0)
        try:
            async for part in _answer(ctx, plan):
                if isinstance(part, Usage):
                    usage = _add(plan.usage, part)
                else:
                    parts.append(part)
                    yield _sse("token", {"text": part})
        except LLMError as exc:
            outcome, status = "error", 503
            ctx.timer.fields["error"] = f"serveur de modèles indisponible : {exc}"[:200]
            yield _sse("error", {"detail": f"serveur de modèles indisponible : {exc}"})
            return
        async with caller_connection(ctx.pool, ctx.caller.token_hash) as conn:
            message_id, latency_ms = await _save(ctx, prepared, conn, "".join(parts), usage)
        yield _sse(
            "done",
            {
                "message_id": message_id,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "latency_ms": latency_ms,
            },
        )
        outcome = "ok"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        queue.leave(ticket)
        _record(stats, ctx.pool, ctx.caller, ctx.timer.entry(outcome, status=status))


async def _prepare(ctx: AskContext, conn: psycopg.AsyncConnection) -> Prepared:
    """Conversation, aiguillage (mode auto), recherche ou SQL : tout ce qui précède la
    réponse. HTTPException en cas d'échec (conversation inconnue, service indisponible)."""
    with step("prepare"):
        prepared = await _prepare_steps(ctx, conn)
    plan = prepared.plan
    ctx.timer.fields.update(
        mode=prepared.mode,
        route=prepared.route,
        passages=len(plan.citations) if prepared.mode == "rag" else None,
        sql_attempts=(plan.sql or {}).get("attempts"),
        sql_error=bool((plan.sql or {}).get("error")),
        model_called=plan.model_called or plan.messages is not None,
        security=(plan.security or {}).get("kind"),
    )
    return prepared


async def _prepare_steps(ctx: AskContext, conn: psycopg.AsyncConnection) -> Prepared:
    req, settings = ctx.req, ctx.settings
    audit = ctx.auditor(conn)
    # 1. Conversation et historique (avant d'y ajouter la question)
    if req.conversation_id is not None:
        try:
            conversation_id = (await get_conversation(conn, req.conversation_id)).id
        except UnknownConversation as exc:
            raise HTTPException(status_code=404, detail="conversation inconnue") from exc
        history = await get_messages(conn, conversation_id, last=settings.ask_history_messages)
    else:
        conversation_id = await create_conversation(conn, ctx.caller.user.id, req.question.strip())
        history = []

    # Tentative interdite (injection, modification) : refus sans appel au modèle, et trace
    if flag := inspect_question(req.question):
        await add_message(conn, conversation_id, "user", req.question)
        await audit("security", conversation_id=conversation_id, **flag.public())
        refusal = Plan(messages=None, fixed_answer=REFUSALS[flag.kind], security=flag.public())
        return Prepared(conversation_id, "blocked", None, refusal)

    mode = req.mode or settings.ask_default_mode
    route: dict[str, Any] | None = None
    source = "metier"
    spent = Usage(0, 0)  # aiguillage, et SQL abandonné lors d'un repli
    if (
        req.collections == [archivizai.NAME]
        and ctx.caller.user.is_admin
        and archivizai.configured(settings)
    ):  # la collection « archivizai » : toute la base
        mode, source = "sql", archivizai.NAME
    if mode == "auto":
        with step("route"):
            choice = await _route(req, history, ctx.model, conn, ctx.caller, ctx.llm, settings)
        mode = "rag" if choice.route == "rag" else "sql"
        if choice.route == archivizai.NAME:
            source = archivizai.NAME
        route = {"chosen": choice.route, "reason": choice.reason, "fallback": False}
        spent = Usage(choice.prompt_tokens, choice.completion_tokens)
    plan: Plan | None = None
    if mode == "sql":
        plan = await _plan_sql(
            req.question,
            history,
            conversation_id,
            ctx.model,
            conn,
            ctx.caller,
            audit,
            ctx.llm,
            settings,
            ctx.pool,
            route=route,
            source=source,
        )
        if route is not None and plan.unanswerable:
            # Filet : la base ne permet pas de répondre, on cherche dans les documents
            route["fallback"] = True
            mode = "rag"
            spent = _add(spent, plan.usage)
            plan = None
        else:
            await add_message(conn, conversation_id, "user", req.question)
    if plan is None:
        plan = await _plan_rag(
            req, history, conversation_id, ctx.model, conn, ctx.llm, settings, audit, route=route
        )
    plan.usage = _add(plan.usage, spent)
    if spent.prompt_tokens:
        plan.model_called = True
    return Prepared(conversation_id, mode, route, plan)


async def _answer(ctx: AskContext, plan: Plan) -> AsyncIterator[str | Usage]:
    """Morceaux de la réponse, puis les tokens de l'appel."""
    if plan.messages is None:  # pas d'appel au modèle, pas d'invention possible
        yield plan.fixed_answer or ""
        yield Usage(0, 0)
        return
    settings = ctx.settings
    begin = time.perf_counter()
    try:
        async for part in ctx.llm.stream_chat(
            oral(plan.messages) if ctx.req.voice else plan.messages,
            model=ctx.model,
            max_tokens=settings.ask_max_tokens,
            temperature=settings.ask_temperature,
            reasoning_effort=settings.ask_reasoning_effort or None,
        ):
            if isinstance(part, Usage):
                ctx.timer.fields.update(
                    prompt_tokens=part.prompt_tokens, completion_tokens=part.completion_tokens
                )
            else:
                ctx.timer.mark("first_token")
            yield part
    finally:
        ctx.timer.steps["generate"] = time.perf_counter() - begin


async def _complete(ctx: AskContext, prepared: Prepared) -> tuple[str, Usage]:
    """Réponse en un bloc (stream=false) ; 503 si le modèle échoue."""
    parts: list[str] = []
    usage = Usage(0, 0)
    try:
        async for part in _answer(ctx, prepared.plan):
            if isinstance(part, Usage):
                usage = _add(prepared.plan.usage, part)
            else:
                parts.append(part)
    except LLMError as exc:
        raise _unavailable(exc) from exc
    return "".join(parts), usage


async def _save(
    ctx: AskContext,
    prepared: Prepared,
    conn: psycopg.AsyncConnection,
    text: str,
    usage: Usage,
) -> tuple[int, int]:
    latency_ms = round((time.perf_counter() - ctx.start) * 1000)
    with step("save"):
        return await _save_message(ctx, prepared, conn, text, usage, latency_ms)


async def _save_message(
    ctx: AskContext,
    prepared: Prepared,
    conn: psycopg.AsyncConnection,
    text: str,
    usage: Usage,
    latency_ms: int,
) -> tuple[int, int]:
    plan = prepared.plan
    message_id = await add_message(
        conn,
        prepared.conversation_id,
        "assistant",
        text,
        model=ctx.model if plan.model_called or plan.messages is not None else None,
        citations=plan.citations if prepared.mode == "rag" else None,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        latency_ms=latency_ms,
        sql=plan.sql,
    )
    return message_id, latency_ms


async def _plan_rag(
    req: AskRequest,
    history: list[Message],
    conversation_id: int,
    model: str,
    conn: psycopg.AsyncConnection,
    llm: LLMClient,
    settings: Settings,
    audit: Auditor,
    *,
    route: dict[str, Any] | None = None,
) -> Plan:
    """Mode rag : reformulation, recherche, question enregistrée, trace « ask »."""
    # 2. Question de suivi : reformulée pour que la recherche la comprenne seule
    search_query = None
    if settings.ask_rewrite:
        with step("rewrite"):
            search_query = await rewrite_question(
                llm,
                req.question,
                history,
                model=settings.ask_rewrite_model or model,
                max_tokens=settings.ask_rewrite_max_tokens,
                reasoning_effort=settings.ask_reasoning_effort or None,
            )
    query = search_query or req.question

    # 3. Passages utiles, parmi ceux que l'appelant peut lire
    try:
        with step("embed"):
            [vector] = await llm.embed([query], model=settings.embed_model)
    except LLMError as exc:
        raise _unavailable(exc) from exc
    with step("search"):
        passages = await search(
            conn,
            question=query,
            question_vector=vector,
            top_k=settings.ask_top_k,
            candidates=settings.ask_candidates,
            collections=req.collections,
        )
    await add_message(conn, conversation_id, "user", req.question, search_query=search_query)
    # Journal d'accès : ce qui a été lu, sans le texte de la question (conversations privées)
    await audit(
        "ask",
        conversation_id=conversation_id,
        model=model if passages else None,  # aucun passage : le modèle n'est pas appelé
        collections_filter=req.collections,
        collections=sorted({p.collection for p in passages}),
        document_ids=sorted({p.document_id for p in passages}),
        chunk_ids=[p.chunk_id for p in passages],
        rewritten=search_query is not None,
        **({"route": route} if route else {}),
    )
    if not passages:  # rien d'accessible : pas d'appel au modèle
        return Plan(messages=None, fixed_answer=NO_PASSAGE_ANSWER, search_query=search_query)
    return Plan(
        messages=build_messages(
            req.question, passages, history, await readable_documents(conn, req.collections)
        ),
        citations=citations_of(passages),
        search_query=search_query,
    )


async def _plan_sql(
    question: str,
    history: list[Message],
    conversation_id: int,
    model: str,
    conn: psycopg.AsyncConnection,
    caller: Caller,
    audit: Auditor,
    llm: LLMClient,
    settings: Settings,
    pool: Any,
    *,
    route: dict[str, Any] | None = None,
    source: str = "metier",
) -> Plan:
    """Mode sql : tables autorisées, schéma, génération et validation de la requête, trace
    « sql » validée avant chaque exécution, exécution ; une erreur SQL est renvoyée au LLM
    pour une nouvelle tentative (SQL_MAX_ATTEMPTS). source : base métier, ou archivizai
    (admins seulement)."""
    external = source == archivizai.NAME
    mask = archivizai.Mask({}, frozenset())
    if external and not caller.user.is_admin:
        raise HTTPException(status_code=403, detail="réservé aux administrateurs")
    reasoning = settings.ask_reasoning_effort or None
    try:
        async with (
            archivizai.connection(settings)
            if external
            else query_connection(settings.metier_database_url)
        ) as metier:
            if external:
                tables = [t.name for t in await archivizai.tables(metier)]
                mask = await archivizai.load_mask(metier)
            else:
                tables = await allowed_tables(conn, metier, is_admin=caller.user.is_admin)
            if not tables:
                return Plan(messages=None, fixed_answer=NO_TABLE_ANSWER, unanswerable=True)
            with step("schema"):
                layer = await load_layer(conn, source)  # couche sémantique (phase 8.5)
                schema = await schema_text(
                    metier,
                    tables,
                    layer.descriptions,
                    archivizai.HIDDEN_COLUMNS if external else frozenset(),
                )
                semantic = semantic_text(layer, tables)

            chart_kind = chart_request(question)
            chart_sql = sql_hint(chart_kind) if chart_kind else ""
            usage = Usage(0, 0)
            failures: list[tuple[str, str]] = []
            flagged: Flag | None = None  # requête interdite écrite par le modèle (la première)

            async def signal(error: str) -> None:
                # Requête de modification, fonction interdite, accès refusé : trace à part,
                # validée tout de suite
                nonlocal flagged
                flag = sql_flag(error)
                if flag is None or flagged is not None:
                    return
                flagged = flag
                async with caller_connection(pool, caller.token_hash) as log_conn:
                    await dataclasses.replace(audit, conn=log_conn)(
                        "security", conversation_id=conversation_id, **flag.public()
                    )

            def finish(*, messages: list[dict[str, str]] | None = None, **kw: Any) -> Plan:
                # Le modèle a écrit au moins une requête : ses tokens comptent
                security = flagged.public() if flagged else None
                return Plan(
                    messages=messages, model_called=True, usage=usage, security=security, **kw
                )

            for attempt in range(1, settings.sql_max_attempts + 1):
                try:
                    with step("sql_generate"):
                        generation = await llm.chat(
                            build_sql_messages(
                                question,
                                schema,
                                history,
                                failures,
                                semantic,
                                chart_sql,
                                archivizai.SQL_CONTEXT if external else "",
                            ),
                            model=model,
                            max_tokens=settings.sql_max_tokens,
                            temperature=0.0,
                            reasoning_effort=reasoning,
                        )
                except LLMError as exc:
                    raise _unavailable(exc) from exc
                usage = Usage(
                    usage.prompt_tokens + generation.prompt_tokens,
                    usage.completion_tokens + generation.completion_tokens,
                )
                proposed = extract_sql(generation.text)
                if proposed is None:
                    return finish(fixed_answer=IMPOSSIBLE_ANSWER, unanswerable=True)
                try:
                    valid = validate(
                        proposed,
                        tables,
                        max_rows=settings.sql_max_rows,
                        forbidden=archivizai.FORBIDDEN_FUNCTIONS if external else frozenset(),
                        reserved=mask.relations,
                        visible=mask.columns,
                    )
                except InvalidQuery as exc:
                    failures.append((proposed, str(exc)))
                    await signal(str(exc))
                    continue

                # Rôle jetable : seulement les tables que la requête lit
                grant = None if external else new_grant(valid.tables)
                # Trace validée AVANT l'exécution, sur sa propre connexion : elle reste même
                # si la requête échoue ou si l'API s'arrête pendant l'exécution
                async with caller_connection(pool, caller.token_hash) as log_conn:
                    await dataclasses.replace(audit, conn=log_conn)(
                        "sql",
                        conversation_id=conversation_id,
                        model=model,
                        attempt=attempt,
                        **(
                            grant.trace()
                            if grant
                            else {"source": source, "tables_read": list(valid.tables)}
                        ),
                        **({"route": route} if route else {}),
                    )
                sql: dict[str, Any] = {
                    "query": valid.sql,
                    "source": source,
                    "tables": list(valid.tables),
                    "attempts": attempt,
                }
                try:
                    with step("sql_execute"):
                        limits = {
                            "max_rows": settings.sql_max_rows,
                            "timeout_ms": settings.sql_timeout_ms,
                        }
                        if grant is None:
                            result = await archivizai.run_query(metier, valid.sql, **limits)
                        else:
                            result = await run_query(metier, grant, valid.sql, **limits)
                except QueryFailed as exc:
                    failures.append((valid.sql, str(exc)))
                    continue
                except (QueryDenied, QueryTimeout, UnknownTable) as exc:
                    # Pas de nouvelle tentative : refusée par Postgres, ou trop longue
                    if isinstance(exc, QueryDenied):
                        await signal(str(exc))
                    sql["error"] = str(exc)
                    answer = f"La requête n'a pas pu être exécutée : {exc}"
                    return finish(fixed_answer=answer, sql=sql)

                rows = result_rows(result)
                sql |= {"columns": result.columns, "rows": rows, "truncated": result.truncated}
                if not rows:
                    return finish(fixed_answer=EMPTY_ANSWER, sql=sql)
                if chart_kind:
                    sql["chart"] = build_chart(chart_kind, result.columns, rows)
                display_hint = answer_hint(sql["chart"]) if chart_kind else ""
                if external and any(archivizai.is_image(v) for row in rows for v in row):
                    display_hint = f"{display_hint}\n{archivizai.IMAGES_HINT}".strip()
                messages = build_answer_messages(
                    question,
                    valid.sql,
                    result.columns,
                    rows,
                    truncated=result.truncated,
                    prompt_rows=settings.sql_prompt_rows,
                    history=history,
                    chart_hint=display_hint,
                )
                return finish(messages=messages, sql=sql)
    except MetierUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Aucune requête valable après toutes les tentatives
    last_query, last_error = failures[-1]
    answer = (
        f"Je n'ai pas réussi à écrire une requête valable ({len(failures)} essai(s)). "
        f"Dernière erreur : {last_error}"
    )
    sql = {
        "query": last_query,
        "source": source,
        "attempts": len(failures),
        "error": last_error,
    }
    return finish(fixed_answer=answer, sql=sql)


def _add(a: Usage, b: Usage) -> Usage:
    return Usage(a.prompt_tokens + b.prompt_tokens, a.completion_tokens + b.completion_tokens)


async def _route(
    req: "AskRequest | RouteRequest",
    history: list[Message],
    model: str,
    conn: psycopg.AsyncConnection,
    caller: Caller,
    llm: LLMClient,
    settings: Settings,
) -> RouteChoice:
    """Mode auto : documents ou base métier, d'après ce que l'appelant peut interroger."""
    if getattr(req, "collections", None):  # collections demandées : c'est une question rag
        return RouteChoice("rag", "collections_filter")
    tables: list[BusinessTable] = []
    vocabulary = ""
    try:
        async with query_connection(settings.metier_database_url) as metier:
            names = set(await allowed_tables(conn, metier, is_admin=caller.user.is_admin))
            layer = await load_layer(conn)
            tables = [
                dataclasses.replace(
                    t, description=layer.descriptions.get((t.name, ""), t.description)
                )
                for t in await describe_tables(metier)
                if t.name in names
            ]
            vocabulary = vocabulary_text(layer, names)
    except MetierUnavailable:
        pass  # pas de base métier : documents
    extra: list[BusinessTable] = []
    extra_vocabulary = ""
    if caller.user.is_admin and archivizai.configured(settings):
        try:
            async with archivizai.connection(settings) as external:
                layer = await load_layer(conn, archivizai.NAME)
                extra = [
                    dataclasses.replace(
                        t, description=layer.descriptions.get((t.name, ""), t.description)
                    )
                    for t in await archivizai.tables(external)
                ]
                extra_vocabulary = vocabulary_text(layer, {t.name for t in extra})
        except MetierUnavailable as exc:
            log.warning("aiguillage sans archivizai : %s", exc)
    return await choose_route(
        llm,
        req.question,
        collections=await accessible_collections(conn),
        tables=tables,
        history=history,
        model=model,
        reasoning_effort=settings.ask_reasoning_effort or None,
        vocabulary=vocabulary,
        archivizai=extra,
        archivizai_vocabulary=extra_vocabulary,
    )


class RouteRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    model: str | None = None


@router.post("/ask/route")
async def ask_route(
    req: RouteRequest, conn: CallerDB, caller: CurrentCaller, llm: LLM, settings: Config
) -> RouteOut:
    """Source que le mode auto choisirait pour cette question, sans y répondre ni rien
    enregistrer (évaluation de l'aiguillage, aperçu côté client)."""
    model = req.model or settings.llm_model
    if model not in settings.llm_allowed_models:
        raise HTTPException(status_code=400, detail=f"modèle non autorisé : {model}")
    history: list[Message] = []
    if req.conversation_id is not None:
        try:
            await get_conversation(conn, req.conversation_id)
        except UnknownConversation as exc:
            raise HTTPException(status_code=404, detail="conversation inconnue") from exc
        history = await get_messages(conn, req.conversation_id, last=settings.ask_history_messages)
    choice = await _route(req, history, model, conn, caller, llm, settings)
    return RouteOut(chosen=choice.route, reason=choice.reason)


@router.get("/conversations")
async def my_conversations(conn: CallerDB) -> list[ConversationOut]:
    """Ses conversations, de la plus récente à la plus ancienne."""
    return [ConversationOut(**c.__dict__) for c in await list_conversations(conn)]


@router.get("/conversations/{conversation_id}")
async def conversation_detail(
    conversation_id: Annotated[int, Path(ge=1)], conn: CallerDB
) -> ConversationDetail:
    """Une de ses conversations, avec tous ses messages (pour la reprendre)."""
    try:
        conversation = await get_conversation(conn, conversation_id)
    except UnknownConversation as exc:
        raise HTTPException(status_code=404, detail="conversation inconnue") from exc
    history = await get_messages(conn, conversation_id)
    return ConversationDetail(
        **conversation.__dict__, history=[MessageOut(**m.__dict__) for m in history]
    )


@router.delete("/conversations/{conversation_id}", status_code=204)
async def remove_conversation(conversation_id: Annotated[int, Path(ge=1)], conn: CallerDB) -> None:
    if not await delete_conversation(conn, conversation_id):
        raise HTTPException(status_code=404, detail="conversation inconnue")
