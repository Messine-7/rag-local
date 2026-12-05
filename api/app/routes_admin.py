"""Administration (phase 5.2) : comptes, collections, groupes et droits groupe → collection ;
phase 6.2 : droits groupe → table de la base métier (Text-to-SQL) ; phase 8.2 : mot de passe
d'un compte, suppression d'une collection vide, documents (suppression, relance) ; phase 8.3 :
historique des sauvegardes.

Réservé aux admins, deux fois : l'API refuse (403) un non-admin, et Postgres refuse de toute
façon les écritures sur ces tables à qui n'est pas admin (Row-Level Security, migrations 004
et 009).
"""

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path as FilePath
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.audit import Audit
from app.auth import AdminUser, CallerDB, UserExists, create_user, hash_password
from app.config import Settings, get_settings
from app.metier import BusinessTable, MetierUnavailable, describe_tables, query_connection
from app.monitoring import questions_report, system_snapshot

router = APIRouter(prefix="/admin", tags=["administration"])

Id = Annotated[int, Path(ge=1)]
Permission = Literal["read", "write"]
# Nom de table de la base métier (54 octets au plus, voir migration 009)
TableName = Annotated[str, Path(min_length=1, max_length=54)]


async def metier_db(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AsyncIterator[psycopg.AsyncConnection]:
    """Connexion de metier_query à la base métier (lecture du catalogue seulement), ou 503."""
    try:
        async with query_connection(settings.metier_database_url) as conn:
            yield conn
    except MetierUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


MetierDB = Annotated[psycopg.AsyncConnection, Depends(metier_db)]


# --- Comptes ----------------------------------------------------------------------------


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")
    password: str | None = Field(
        default=None, min_length=10, max_length=1024, description="Absent : clé API seulement"
    )
    is_admin: bool = False


class UserPatch(BaseModel):
    is_admin: bool | None = None
    disabled: bool | None = None


class AdminUserOut(BaseModel):
    id: int
    username: str
    is_admin: bool
    disabled: bool
    groups: list[str]
    created_at: datetime


_USERS = """
SELECT u.id, u.username, u.is_admin, u.disabled_at IS NOT NULL AS disabled,
       coalesce(array_agg(g.name ORDER BY g.name) FILTER (WHERE g.id IS NOT NULL), '{}') AS groups,
       u.created_at
FROM users u
LEFT JOIN group_members m ON m.user_id = u.id
LEFT JOIN groups g ON g.id = m.group_id
"""


async def _user(conn: psycopg.AsyncConnection, user_id: int) -> AdminUserOut:
    cur = await conn.execute(_USERS + " WHERE u.id = %s GROUP BY u.id", (user_id,))
    row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="utilisateur inconnu")
    return AdminUserOut(**dict(zip(AdminUserOut.model_fields, row, strict=True)))


@router.get("/users")
async def list_users(conn: CallerDB) -> list[AdminUserOut]:
    cur = await conn.execute(_USERS + " GROUP BY u.id ORDER BY u.username")
    fields = list(AdminUserOut.model_fields)
    return [AdminUserOut(**dict(zip(fields, row, strict=True))) for row in await cur.fetchall()]


@router.post("/users", status_code=201)
async def add_user(req: UserCreate, conn: CallerDB, audit: Audit) -> AdminUserOut:
    """Crée un compte. Sans mot de passe, il ne sert qu'avec une clé API."""
    try:
        user = await create_user(conn, req.username, req.password, is_admin=req.is_admin)
    except UserExists as exc:
        raise HTTPException(status_code=409, detail="ce nom d'utilisateur existe déjà") from exc
    await audit(
        "admin", op="user_create", user_id=user.id, username=user.username, is_admin=req.is_admin
    )
    return await _user(conn, user.id)


@router.patch("/users/{user_id}")
async def change_user(
    user_id: Id, req: UserPatch, conn: CallerDB, me: AdminUser, audit: Audit
) -> AdminUserOut:
    """Donne ou retire les droits d'admin, désactive ou réactive un compte."""
    if user_id == me.id and (req.is_admin is False or req.disabled):
        # Évite de se retrouver sans aucun admin pour réparer
        raise HTTPException(status_code=400, detail="impossible sur son propre compte")
    await _user(conn, user_id)  # 404 si inconnu
    if req.is_admin is not None:
        await conn.execute("UPDATE users SET is_admin = %s WHERE id = %s", (req.is_admin, user_id))
    if req.disabled is not None:
        await conn.execute(
            "UPDATE users SET disabled_at = CASE WHEN %s THEN now() END WHERE id = %s",
            (req.disabled, user_id),
        )
    await audit("admin", op="user_update", user_id=user_id, **req.model_dump(exclude_none=True))
    return await _user(conn, user_id)


class PasswordIn(BaseModel):
    password: str = Field(min_length=10, max_length=1024)


@router.put("/users/{user_id}/password", status_code=204)
async def set_password(user_id: Id, req: PasswordIn, conn: CallerDB, audit: Audit) -> None:
    """Nouveau mot de passe ; ferme les sessions ouvertes du compte (ses clés API restent)."""
    await _user(conn, user_id)  # 404 si inconnu
    await conn.execute(
        "UPDATE users SET password_hash = %s WHERE id = %s", (hash_password(req.password), user_id)
    )
    cur = await conn.execute(
        "UPDATE tokens SET revoked_at = now()"
        " WHERE user_id = %s AND kind = 'session' AND revoked_at IS NULL",
        (user_id,),
    )
    await audit("admin", op="password_set", user_id=user_id, sessions_closed=cur.rowcount)


# --- Collections ------------------------------------------------------------------------


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class AdminCollectionOut(BaseModel):
    id: int
    name: str
    documents: int
    created_at: datetime


@router.get("/collections")
async def list_all_collections(conn: CallerDB) -> list[AdminCollectionOut]:
    cur = await conn.execute(
        "SELECT c.id, c.name, count(d.id)::int, c.created_at FROM collections c"
        " LEFT JOIN documents d ON d.collection_id = c.id GROUP BY c.id ORDER BY c.name"
    )
    fields = list(AdminCollectionOut.model_fields)
    return [AdminCollectionOut(**dict(zip(fields, r, strict=True))) for r in await cur.fetchall()]


@router.post("/collections", status_code=201)
async def add_collection(req: CollectionCreate, conn: CallerDB, audit: Audit) -> AdminCollectionOut:
    try:
        cur = await conn.execute(
            "INSERT INTO collections (name) VALUES (%s) RETURNING id, name, 0, created_at",
            (req.name.strip(),),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="cette collection existe déjà") from exc
    row = await cur.fetchone()
    assert row is not None
    await audit("admin", op="collection_create", collection_id=row[0], name=row[1])
    return AdminCollectionOut(**dict(zip(AdminCollectionOut.model_fields, row, strict=True)))


@router.delete("/collections/{collection_id}", status_code=204)
async def delete_collection(collection_id: Id, conn: CallerDB, audit: Audit) -> None:
    """Supprime une collection vide (et les droits des groupes sur elle). Une collection qui
    contient des documents est refusée (409) : les supprimer d'abord."""
    try:
        cur = await conn.execute("DELETE FROM collections WHERE id = %s", (collection_id,))
    except psycopg.errors.ForeignKeyViolation as exc:
        raise HTTPException(
            status_code=409, detail="la collection contient des documents : les supprimer d'abord"
        ) from exc
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="collection inconnue")
    await audit("admin", op="collection_delete", collection_id=collection_id)


# --- Documents (phase 8.2) --------------------------------------------------------------


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: Id,
    conn: CallerDB,
    audit: Audit,
    settings: Annotated[Settings, Depends(get_settings)],
    background: BackgroundTasks,
) -> None:
    """Supprime un document, ses chunks et ses jobs ; le PDF quitte le disque s'il ne sert à
    aucun autre document. Refusé (409) pendant son ingestion."""
    cur = await conn.execute(
        "DELETE FROM documents WHERE id = %s AND status <> 'processing'"
        " RETURNING sha256, filename, collection_id",
        (document_id,),
    )
    row = await cur.fetchone()
    if row is None:
        cur = await conn.execute("SELECT status FROM documents WHERE id = %s", (document_id,))
        if await cur.fetchone():
            raise HTTPException(status_code=409, detail="ingestion en cours : réessayer ensuite")
        raise HTTPException(status_code=404, detail="document inconnu")
    sha256, filename, collection_id = row
    cur = await conn.execute("SELECT EXISTS (SELECT FROM documents WHERE sha256 = %s)", (sha256,))
    shared = (await cur.fetchone())[0]  # type: ignore[index]
    await audit(
        "admin",
        op="document_delete",
        document_id=document_id,
        collection_id=collection_id,
        filename=filename,
    )
    if not shared:
        # Après la réponse, donc après la validation de la transaction : un échec plus haut
        # laisse le document et son fichier en place
        background.add_task(FilePath(settings.upload_dir, f"{sha256}.pdf").unlink, missing_ok=True)


@router.post("/documents/{document_id}/retry")
async def retry_document(document_id: Id, conn: CallerDB, audit: Audit) -> dict[str, Any]:
    """Remet dans la file un document dont l'ingestion a échoué (tout de suite)."""
    cur = await conn.execute(
        "UPDATE documents SET status = 'pending', error = NULL, ingest = 'now', updated_at = now()"
        " WHERE id = %s AND status = 'failed' RETURNING id",
        (document_id,),
    )
    if await cur.fetchone() is None:
        cur = await conn.execute("SELECT status FROM documents WHERE id = %s", (document_id,))
        found = await cur.fetchone()
        if found is None:
            raise HTTPException(status_code=404, detail="document inconnu")
        raise HTTPException(status_code=409, detail=f"document {found[0]}, pas en échec")
    await conn.execute("INSERT INTO jobs (document_id) VALUES (%s)", (document_id,))
    await audit("admin", op="document_retry", document_id=document_id)
    return {"id": document_id, "status": "pending"}


# --- Groupes et droits ------------------------------------------------------------------


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class GrantIn(BaseModel):
    permission: Permission


class GrantOut(BaseModel):
    collection_id: int
    collection: str
    permission: Permission


class GroupOut(BaseModel):
    id: int
    name: str
    members: list[str]
    collections: list[GrantOut]
    tables: list[str]  # tables de la base métier (Text-to-SQL, phase 6.2)


async def _groups(conn: psycopg.AsyncConnection, group_id: int | None = None) -> list[GroupOut]:
    where = "WHERE g.id = %s" if group_id is not None else ""
    cur = await conn.execute(
        f"""
        SELECT g.id, g.name,
          coalesce((SELECT array_agg(u.username ORDER BY u.username) FROM group_members m
                    JOIN users u ON u.id = m.user_id WHERE m.group_id = g.id), '{{}}'),
          coalesce((SELECT json_agg(json_build_object('collection_id', c.id,
                        'collection', c.name, 'permission', cg.permission) ORDER BY c.name)
                    FROM collection_grants cg JOIN collections c ON c.id = cg.collection_id
                    WHERE cg.group_id = g.id), '[]'),
          coalesce((SELECT array_agg(s.table_name ORDER BY s.table_name) FROM sql_grants s
                    WHERE s.group_id = g.id), '{{}}')
        FROM groups g {where} ORDER BY g.name
        """,
        (group_id,) if group_id is not None else (),
    )
    return [
        GroupOut(id=r[0], name=r[1], members=r[2], collections=r[3], tables=r[4])
        for r in await cur.fetchall()
    ]


async def _group(conn: psycopg.AsyncConnection, group_id: int) -> GroupOut:
    found = await _groups(conn, group_id)
    if not found:
        raise HTTPException(status_code=404, detail="groupe inconnu")
    return found[0]


@router.get("/groups")
async def list_groups(conn: CallerDB) -> list[GroupOut]:
    """Groupes, avec leurs membres et leurs droits sur les collections."""
    return await _groups(conn)


@router.post("/groups", status_code=201)
async def add_group(req: GroupCreate, conn: CallerDB, audit: Audit) -> GroupOut:
    try:
        cur = await conn.execute(
            "INSERT INTO groups (name) VALUES (%s) RETURNING id", (req.name.strip(),)
        )
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="ce groupe existe déjà") from exc
    row = await cur.fetchone()
    assert row is not None
    await audit("admin", op="group_create", group_id=row[0], name=req.name.strip())
    return await _group(conn, row[0])


@router.delete("/groups/{group_id}", status_code=204)
async def delete_group(group_id: Id, conn: CallerDB, audit: Audit) -> None:
    """Supprime le groupe, ses appartenances et ses droits (pas les comptes ni les documents)."""
    cur = await conn.execute("DELETE FROM groups WHERE id = %s", (group_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="groupe inconnu")
    await audit("admin", op="group_delete", group_id=group_id)


@router.put("/groups/{group_id}/members/{user_id}")
async def add_member(group_id: Id, user_id: Id, conn: CallerDB, audit: Audit) -> GroupOut:
    try:
        await conn.execute(
            "INSERT INTO group_members (group_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (group_id, user_id),
        )
    except psycopg.errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=404, detail="groupe ou utilisateur inconnu") from exc
    await audit("admin", op="member_add", group_id=group_id, user_id=user_id)
    return await _group(conn, group_id)


@router.delete("/groups/{group_id}/members/{user_id}")
async def remove_member(group_id: Id, user_id: Id, conn: CallerDB, audit: Audit) -> GroupOut:
    cur = await conn.execute(
        "DELETE FROM group_members WHERE group_id = %s AND user_id = %s", (group_id, user_id)
    )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="cet utilisateur n'est pas dans ce groupe")
    await audit("admin", op="member_remove", group_id=group_id, user_id=user_id)
    return await _group(conn, group_id)


@router.put("/groups/{group_id}/collections/{collection_id}")
async def grant(
    group_id: Id, collection_id: Id, req: GrantIn, conn: CallerDB, audit: Audit
) -> GroupOut:
    """Donne (ou change) le droit du groupe sur une collection : read ou write."""
    try:
        await conn.execute(
            "INSERT INTO collection_grants (group_id, collection_id, permission)"
            " VALUES (%s, %s, %s)"
            " ON CONFLICT (group_id, collection_id) DO UPDATE SET permission = EXCLUDED.permission",
            (group_id, collection_id, req.permission),
        )
    except psycopg.errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=404, detail="groupe ou collection inconnu") from exc
    await audit(
        "admin",
        op="grant",
        group_id=group_id,
        collection_id=collection_id,
        permission=req.permission,
    )
    return await _group(conn, group_id)


@router.delete("/groups/{group_id}/collections/{collection_id}")
async def revoke(group_id: Id, collection_id: Id, conn: CallerDB, audit: Audit) -> GroupOut:
    cur = await conn.execute(
        "DELETE FROM collection_grants WHERE group_id = %s AND collection_id = %s",
        (group_id, collection_id),
    )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="aucun droit de ce groupe sur cette collection")
    await audit("admin", op="revoke", group_id=group_id, collection_id=collection_id)
    return await _group(conn, group_id)


# --- Droits sur la base métier (phase 6.2) ----------------------------------------------


class SqlTableOut(BaseModel):
    table: str
    description: str | None
    # False : table ajoutée sans relancer « python -m app.admin metier-roles » ; ne peut pas
    # être accordée tant que son rôle n'existe pas
    ready: bool
    groups: list[str]  # groupes qui y ont droit


@router.get("/sql/tables")
async def list_sql_tables(conn: CallerDB, metier: MetierDB) -> list[SqlTableOut]:
    """Tables de la base métier, avec leur description et les groupes qui peuvent les
    interroger. Les admins les ont toutes."""
    tables = await describe_tables(metier)
    cur = await conn.execute(
        "SELECT s.table_name, array_agg(g.name ORDER BY g.name)"
        " FROM sql_grants s JOIN groups g ON g.id = s.group_id GROUP BY s.table_name"
    )
    groups: dict[str, list[str]] = {row[0]: row[1] for row in await cur.fetchall()}
    return [
        SqlTableOut(
            table=t.name, description=t.description, ready=t.has_role, groups=groups.get(t.name, [])
        )
        for t in tables
    ]


async def _business_table(metier: psycopg.AsyncConnection, table: str) -> BusinessTable:
    for t in await describe_tables(metier):
        if t.name == table:
            if not t.has_role:
                raise HTTPException(
                    status_code=409,
                    detail=f"la table {table} n'a pas de rôle (python -m app.admin metier-roles)",
                )
            return t
    raise HTTPException(status_code=404, detail=f"table inconnue de la base métier : {table}")


@router.put("/groups/{group_id}/tables/{table}")
async def grant_table(
    group_id: Id, table: TableName, conn: CallerDB, metier: MetierDB, audit: Audit
) -> GroupOut:
    """Permet au groupe d'interroger cette table de la base métier (lecture seule)."""
    await _business_table(metier, table)
    try:
        await conn.execute(
            "INSERT INTO sql_grants (group_id, table_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (group_id, table),
        )
    except psycopg.errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=404, detail="groupe inconnu") from exc
    await audit("admin", op="sql_grant", group_id=group_id, table=table)
    return await _group(conn, group_id)


@router.delete("/groups/{group_id}/tables/{table}")
async def revoke_table(group_id: Id, table: TableName, conn: CallerDB, audit: Audit) -> GroupOut:
    """Retire le droit du groupe sur cette table. Sans base métier : marche aussi pour une
    table supprimée depuis."""
    cur = await conn.execute(
        "DELETE FROM sql_grants WHERE group_id = %s AND table_name = %s", (group_id, table)
    )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="aucun droit de ce groupe sur cette table")
    await audit("admin", op="sql_revoke", group_id=group_id, table=table)
    return await _group(conn, group_id)


# --- Sauvegardes (phase 8.3) ------------------------------------------------------------


class BackupOut(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    ok: bool | None  # None : en cours, ou interrompue
    target: str
    detail: dict[str, Any]


@router.get("/backups")
async def list_backups(
    conn: CallerDB, limit: Annotated[int, Query(ge=1, le=200)] = 30
) -> list[BackupOut]:
    """Dernières sauvegardes (deploy/backup.sh) : fichiers, tailles, durée, erreur."""
    cur = await conn.execute(
        "SELECT id, started_at, finished_at, ok, target, detail FROM backup_runs"
        " ORDER BY started_at DESC LIMIT %s",
        (limit,),
    )
    fields = list(BackupOut.model_fields)
    return [BackupOut(**dict(zip(fields, r, strict=True))) for r in await cur.fetchall()]


# --- Charge et durées des questions (phase 7.3) -----------------------------------------


@router.get("/stats")
async def ask_stats(request: Request) -> dict[str, Any]:
    """File d'attente du serveur de modèles en ce moment, et durée de chaque étape des
    dernières questions (médiane, p95, en ms) : attente dans la file, aiguillage,
    reformulation, embedding, recherche, SQL, premier mot, écriture, total.

    Gardé en mémoire dans le processus de l'API (500 dernières questions, vidé au
    redémarrage) ; l'historique complet est dans les logs (logger rag.questions)."""
    queue = request.app.state.llm_queue
    return {
        "queue": {
            "slots": queue.slots,
            "active": queue.active,
            "waiting": queue.waiting,
            "max_waiting": queue.max_waiting,
            "average_seconds": round(queue.average_seconds, 2),
        },
        **request.app.state.ask_stats.summary(),
    }


# --- Supervision (phase 8.4) ------------------------------------------------------------


@router.get("/monitoring/system")
async def monitoring_system(
    request: Request, conn: CallerDB, settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    """État du système en ce moment : GPU, processeur et mémoire, modèles chargés (et leur
    place, GPU ou processeur), serveur de voix, base, file d'attente ; alertes."""
    return await system_snapshot(conn, settings, request.app.state.llm_queue)


@router.get("/monitoring/questions")
async def monitoring_questions(
    conn: CallerDB, hours: Annotated[int, Query(ge=1, le=24 * 90)] = 24
) -> dict[str, Any]:
    """Bilan des questions des dernières heures : nombre, échecs, durées par période et par
    étape, par mode, par utilisateur ; dernières erreurs ; tentatives interdites (avec
    l'identifiant de l'appelant)."""
    return await questions_report(conn, hours)


# --- Journal d'accès (phase 5.5) --------------------------------------------------------


class AccessLogOut(BaseModel):
    id: int
    at: datetime
    user_id: int | None
    username: str | None
    token_id: int | None
    action: str
    client: str | None
    detail: dict[str, Any]


@router.get("/access-log")
async def access_log(
    conn: CallerDB,
    user_id: Annotated[int | None, Query(ge=1)] = None,
    action: str | None = None,
    document_id: Annotated[
        int | None, Query(ge=1, description="Questions qui ont lu ce document")
    ] = None,
    since: datetime | None = None,
    before_id: Annotated[
        int | None, Query(ge=1, description="Page suivante : id le plus ancien reçu")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[AccessLogOut]:
    """Journal d'accès, du plus récent au plus ancien : questions (modèle, documents et chunks
    lus, sans le texte), connexions, envois de documents, actions d'administration."""
    where = ["TRUE"]  # conditions écrites ici, valeurs toujours en paramètres
    params: list[Any] = []
    if user_id is not None:
        where.append("l.user_id = %s")
        params.append(user_id)
    if action is not None:
        where.append("l.action = %s")
        params.append(action)
    if document_id is not None:
        where.append("l.detail @> %s")
        params.append(Jsonb({"document_ids": [document_id]}))
    if since is not None:
        where.append("l.at >= %s")
        params.append(since)
    if before_id is not None:
        where.append("l.id < %s")
        params.append(before_id)
    params.append(limit)
    cur = await conn.execute(
        "SELECT l.id, l.at, l.user_id, u.username, l.token_id, l.action, l.client, l.detail"
        " FROM access_log l LEFT JOIN users u ON u.id = l.user_id"
        f" WHERE {' AND '.join(where)} ORDER BY l.id DESC LIMIT %s",
        params,
    )
    fields = list(AccessLogOut.model_fields)
    return [AccessLogOut(**dict(zip(fields, r, strict=True))) for r in await cur.fetchall()]
