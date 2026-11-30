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
la requête : ASK_DEFAULT_MODE (rag par défaut).

Évènements SSE (stream=true, par défaut) :
  meta  {"conversation_id", "model", "mode", "route", "search_query", "citations": [...],
         "sql"}
                                                            avant le premier mot
  token {"text"}                                            morceaux de la réponse
  done  {"message_id", "prompt_tokens", "completion_tokens", "latency_ms"}
  error {"detail"}                                          le modèle a échoué en route
stream=false : une seule réponse JSON, quand tout est fini (scripts, tests).
"""

import dataclasses
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.audit import Audit, Auditor
from app.auth import Caller, CallerDB, CurrentCaller, caller_connection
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
)
from app.llm import LLMClient, LLMError, Usage, get_llm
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
from app.retrieval import search
from app.rewrite import rewrite_question
from app.routing import RouteChoice, accessible_collections, choose_route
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

router = APIRouter(tags=["questions"])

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
    columns: list[str] = []
    rows: list[list[Any]] = []
    truncated: bool = False  # plus de SQL_MAX_ROWS lignes : seules les premières sont gardées
    tables: list[str] = []  # tables lues, accordées au rôle jetable
    attempts: int
    error: str | None = None  # requête refusée ou en échec


class RouteOut(BaseModel):
    """Mode auto : source choisie, pourquoi, et repli vers les documents."""

    chosen: str  # rag ou sql
    reason: str  # model, no_table, no_collection, collections_filter, unreadable…
    fallback: bool = False  # aiguillée vers la base, qui n'a pas pu répondre


class AskResponse(BaseModel):
    conversation_id: int
    message_id: int
    answer: str
    model: str
    mode: str  # mode effectif : rag ou sql
    route: RouteOut | None  # mode auto seulement
    search_query: str | None  # question reformulée pour la recherche, si question de suivi
    citations: list[Citation]
    sql: SqlResult | None
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


class ConversationOut(BaseModel):
    id: int
    title: str
    messages: int
    created_at: datetime
    updated_at: datetime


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


@router.post(
    "/ask",
    responses={
        200: {
            "description": "Flux text/event-stream (stream=true) ou AskResponse (stream=false)",
            "content": {"text/event-stream": {}},
        },
        404: {"description": "conversation inconnue"},
        503: {"description": "serveur de modèles ou base métier indisponible"},
    },
)
async def ask(
    req: AskRequest,
    request: Request,
    conn: CallerDB,
    caller: CurrentCaller,
    llm: LLM,
    settings: Config,
    audit: Audit,
) -> Any:
    """Pose une question sur les documents accessibles (réponse avec citations [n]), ou sur
    les tables autorisées de la base métier (mode sql : requête et résultat joints)."""
    start = time.perf_counter()
    model = req.model or settings.llm_model
    if model not in settings.llm_allowed_models:
        raise HTTPException(status_code=400, detail=f"modèle non autorisé : {model}")

    # 1. Conversation et historique (avant d'y ajouter la question)
    if req.conversation_id is not None:
        try:
            conversation_id = (await get_conversation(conn, req.conversation_id)).id
        except UnknownConversation as exc:
            raise HTTPException(status_code=404, detail="conversation inconnue") from exc
        history = await get_messages(conn, conversation_id, last=settings.ask_history_messages)
    else:
        conversation_id = await create_conversation(conn, caller.user.id, req.question.strip())
        history = []

    pool = request.app.state.pool
    mode = req.mode or settings.ask_default_mode
    route: dict[str, Any] | None = None
    spent = Usage(0, 0)  # aiguillage, et SQL abandonné lors d'un repli
    if mode == "auto":
        choice = await _route(req, history, model, conn, caller, llm, settings)
        mode = choice.route
        route = {"chosen": choice.route, "reason": choice.reason, "fallback": False}
        spent = Usage(choice.prompt_tokens, choice.completion_tokens)
    plan: Plan | None = None
    if mode == "sql":
        plan = await _plan_sql(
            req.question,
            history,
            conversation_id,
            model,
            conn,
            caller,
            audit,
            llm,
            settings,
            pool,
            route=route,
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
            req, history, conversation_id, model, conn, llm, settings, audit, route=route
        )
    plan.usage = _add(plan.usage, spent)
    if spent.prompt_tokens:
        plan.model_called = True
    # La transaction de la requête est validée ici, avant la réponse (Depends scope="function") :
    # la réponse du modèle est enregistrée ensuite, sur une autre connexion.

    async def answer() -> AsyncIterator[str | Usage]:
        if plan.messages is None:  # pas d'appel au modèle, pas d'invention possible
            yield plan.fixed_answer or ""
            yield Usage(0, 0)
            return
        async for part in llm.stream_chat(
            plan.messages,
            model=model,
            max_tokens=settings.ask_max_tokens,
            temperature=settings.ask_temperature,
            reasoning_effort=settings.ask_reasoning_effort or None,
        ):
            yield part

    def total(usage: Usage) -> Usage:
        return Usage(
            plan.usage.prompt_tokens + usage.prompt_tokens,
            plan.usage.completion_tokens + usage.completion_tokens,
        )

    async def save_on(target: psycopg.AsyncConnection, text: str, usage: Usage) -> tuple[int, int]:
        latency_ms = round((time.perf_counter() - start) * 1000)
        message_id = await add_message(
            target,
            conversation_id,
            "assistant",
            text,
            model=model if plan.model_called or plan.messages is not None else None,
            citations=plan.citations if mode == "rag" else None,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=latency_ms,
            sql=plan.sql,
        )
        return message_id, latency_ms

    async def save(text: str, usage: Usage) -> tuple[int, int]:
        """Après la fin de la requête (streaming) : sur une nouvelle connexion, la transaction
        de la requête étant déjà validée."""
        async with caller_connection(pool, caller.token_hash) as save_conn:
            return await save_on(save_conn, text, usage)

    if not req.stream:
        parts: list[str] = []
        usage = Usage(0, 0)
        try:
            async for part in answer():
                if isinstance(part, Usage):
                    usage = total(part)
                else:
                    parts.append(part)
        except LLMError as exc:
            raise _unavailable(exc) from exc
        text = "".join(parts)
        # Encore dans la requête : même connexion et même transaction que la question
        message_id, latency_ms = await save_on(conn, text, usage)
        return AskResponse(
            conversation_id=conversation_id,
            message_id=message_id,
            answer=text,
            model=model,
            mode=mode,
            route=RouteOut(**route) if route else None,
            search_query=plan.search_query,
            citations=[Citation(**c) for c in plan.citations],
            sql=SqlResult(**plan.sql) if plan.sql else None,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            latency_ms=latency_ms,
        )

    async def events() -> AsyncIterator[str]:
        yield _sse(
            "meta",
            {
                "conversation_id": conversation_id,
                "model": model,
                "mode": mode,
                "route": route,
                "search_query": plan.search_query,
                "citations": plan.citations,
                "sql": plan.sql,
            },
        )
        parts: list[str] = []
        usage = Usage(0, 0)
        try:
            async for part in answer():
                if isinstance(part, Usage):
                    usage = total(part)
                else:
                    parts.append(part)
                    yield _sse("token", {"text": part})
        except LLMError as exc:
            yield _sse("error", {"detail": f"serveur de modèles indisponible : {exc}"})
            return
        message_id, latency_ms = await save("".join(parts), usage)
        yield _sse(
            "done",
            {
                "message_id": message_id,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "latency_ms": latency_ms,
            },
        )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        # Ni cache ni mise en mémoire tampon par un proxy : chaque mot part tout de suite
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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
        [vector] = await llm.embed([query], model=settings.embed_model)
    except LLMError as exc:
        raise _unavailable(exc) from exc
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
        messages=build_messages(req.question, passages, history),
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
) -> Plan:
    """Mode sql : tables autorisées, schéma, génération et validation de la requête, trace
    « sql » validée avant chaque exécution, exécution ; une erreur SQL est renvoyée au LLM
    pour une nouvelle tentative (SQL_MAX_ATTEMPTS)."""
    reasoning = settings.ask_reasoning_effort or None
    try:
        async with query_connection(settings.metier_database_url) as metier:
            tables = await allowed_tables(conn, metier, is_admin=caller.user.is_admin)
            if not tables:
                return Plan(messages=None, fixed_answer=NO_TABLE_ANSWER, unanswerable=True)
            schema = await schema_text(metier, tables)

            usage = Usage(0, 0)
            failures: list[tuple[str, str]] = []

            def finish(*, messages: list[dict[str, str]] | None = None, **kw: Any) -> Plan:
                # Le modèle a écrit au moins une requête : ses tokens comptent
                return Plan(messages=messages, model_called=True, usage=usage, **kw)

            for attempt in range(1, settings.sql_max_attempts + 1):
                try:
                    generation = await llm.chat(
                        build_sql_messages(question, schema, history, failures),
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
                    valid = validate(proposed, tables, max_rows=settings.sql_max_rows)
                except InvalidQuery as exc:
                    failures.append((proposed, str(exc)))
                    continue

                # Rôle jetable : seulement les tables que la requête lit
                grant = new_grant(valid.tables)
                # Trace validée AVANT l'exécution, sur sa propre connexion : elle reste même
                # si la requête échoue ou si l'API s'arrête pendant l'exécution
                async with caller_connection(pool, caller.token_hash) as log_conn:
                    await dataclasses.replace(audit, conn=log_conn)(
                        "sql",
                        conversation_id=conversation_id,
                        model=model,
                        attempt=attempt,
                        **grant.trace(),
                        **({"route": route} if route else {}),
                    )
                sql: dict[str, Any] = {
                    "query": valid.sql,
                    "tables": list(valid.tables),
                    "attempts": attempt,
                }
                try:
                    result = await run_query(
                        metier,
                        grant,
                        valid.sql,
                        max_rows=settings.sql_max_rows,
                        timeout_ms=settings.sql_timeout_ms,
                    )
                except QueryFailed as exc:
                    failures.append((valid.sql, str(exc)))
                    continue
                except (QueryDenied, QueryTimeout, UnknownTable) as exc:
                    # Pas de nouvelle tentative : refusée par Postgres, ou trop longue
                    sql["error"] = str(exc)
                    answer = f"La requête n'a pas pu être exécutée : {exc}"
                    return finish(fixed_answer=answer, sql=sql)

                rows = result_rows(result)
                sql |= {"columns": result.columns, "rows": rows, "truncated": result.truncated}
                if not rows:
                    return finish(fixed_answer=EMPTY_ANSWER, sql=sql)
                messages = build_answer_messages(
                    question,
                    valid.sql,
                    result.columns,
                    rows,
                    truncated=result.truncated,
                    prompt_rows=settings.sql_prompt_rows,
                    history=history,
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
    sql = {"query": last_query, "attempts": len(failures), "error": last_error}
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
    try:
        async with query_connection(settings.metier_database_url) as metier:
            names = set(await allowed_tables(conn, metier, is_admin=caller.user.is_admin))
            tables = [t for t in await describe_tables(metier) if t.name in names]
    except MetierUnavailable:
        pass  # pas de base métier : documents
    return await choose_route(
        llm,
        req.question,
        collections=await accessible_collections(conn),
        tables=tables,
        history=history,
        model=model,
        reasoning_effort=settings.ask_reasoning_effort or None,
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
