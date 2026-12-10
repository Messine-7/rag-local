"""Couche sémantique de la base métier (phase 8.5) : routes d'administration.

GET    /admin/semantic                      tables et colonnes (descriptions d'origine et
                                            effectives), entrées (synonymes, indicateurs,
                                            jointures, règles)
PUT    /admin/semantic/descriptions         description d'une table ou d'une colonne (vide :
                                            retour à celle de la base métier)
POST   /admin/semantic/entries              nouvelle entrée
PUT    /admin/semantic/entries/{id}         modification
DELETE /admin/semantic/entries/{id}
GET    /admin/semantic/preview              ce que voit le modèle qui écrit le SQL (toutes
                                            les tables, comme un admin)

Paramètre source (metier par défaut, ou archivizai) : la base décrite.

Réservé aux admins (API et Row-Level Security) ; chaque modification va au journal d'accès.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from app import archivizai
from app.audit import Audit
from app.auth import CallerDB, CurrentUser
from app.config import Settings, get_settings
from app.metier import MetierUnavailable, query_connection
from app.semantic import CatalogTable, Layer, catalog, load_layer, semantic_text
from app.text_to_sql import schema_text

router = APIRouter(prefix="/admin/semantic", tags=["couche sémantique"])

Kind = Literal["synonym", "metric", "join", "rule"]
EntryId = Annotated[int, Path(ge=1)]
Source = Literal["metier", "archivizai"]


async def described_db(
    settings: Annotated[Settings, Depends(get_settings)], source: Source = "metier"
) -> AsyncIterator[psycopg.AsyncConnection]:
    """Connexion à la base décrite (catalogue seulement), ou 503."""
    try:
        async with (
            archivizai.connection(settings)
            if source == archivizai.NAME
            else query_connection(settings.metier_database_url)
        ) as conn:
            yield conn
    except MetierUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


DescribedDB = Annotated[psycopg.AsyncConnection, Depends(described_db)]


async def _catalog(db: psycopg.AsyncConnection, layer: Layer, source: Source) -> list[CatalogTable]:
    tables = await catalog(db, layer)
    if source == archivizai.NAME:  # pas de rôle par table : toutes interrogeables
        tables = [t for t in tables if t.name not in archivizai.HIDDEN_TABLES]
        for t in tables:
            t.has_role = True
            t.columns = [c for c in t.columns if c.name not in archivizai.HIDDEN_COLUMNS]
    return tables


class ColumnOut(BaseModel):
    name: str
    type: str
    original: str | None
    description: str | None


class TableOut(BaseModel):
    name: str
    ready: bool  # rôle de table présent : interrogeable
    original: str | None
    description: str | None
    columns: list[ColumnOut]


class EntryIn(BaseModel):
    kind: Kind
    term: str = Field(min_length=1, max_length=200)
    definition: str = Field(min_length=1, max_length=2000)
    tables: list[str] = Field(default_factory=list, max_length=20)


class EntryOut(EntryIn):
    id: int


class LayerOut(BaseModel):
    tables: list[TableOut]
    entries: list[EntryOut]


class DescriptionIn(BaseModel):
    table: str = Field(min_length=1, max_length=63)
    column: str = Field(default="", max_length=63)  # vide : la table
    description: str = Field(default="", max_length=1000)  # vide : celle d'origine


class PreviewOut(BaseModel):
    schema_: str = Field(alias="schema")
    semantic: str


async def _layer_out(conn: CallerDB, metier: DescribedDB, source: Source) -> LayerOut:
    layer = await load_layer(conn, source)
    tables = await _catalog(metier, layer, source)
    return LayerOut(
        tables=[
            TableOut(
                name=t.name,
                ready=t.has_role,
                original=t.original,
                description=t.description,
                columns=[ColumnOut(**vars(c)) for c in t.columns],
            )
            for t in tables
        ],
        entries=[EntryOut(**vars(e)) for e in layer.entries],
    )


async def _check_tables(metier: DescribedDB, names: list[str]) -> list[str]:
    known = {t.name for t in await catalog(metier, Layer())}
    unknown = sorted(set(names) - known)
    if unknown:
        raise HTTPException(
            status_code=400, detail=f"table inconnue de la base métier : {', '.join(unknown)}"
        )
    return sorted(set(names))


@router.get("")
async def get_layer(conn: CallerDB, metier: DescribedDB, source: Source = "metier") -> LayerOut:
    """Tables et colonnes de la base métier avec leurs descriptions (d'origine et effectives),
    et les entrées de la couche sémantique."""
    return await _layer_out(conn, metier, source)


@router.put("/descriptions")
async def set_description(
    req: DescriptionIn,
    conn: CallerDB,
    metier: DescribedDB,
    audit: Audit,
    user: CurrentUser,
    source: Source = "metier",
) -> LayerOut:
    """Description d'une table (column vide) ou d'une colonne, montrée au modèle à la place de
    celle de la base métier. description vide : retour à celle d'origine."""
    tables = {t.name: t for t in await catalog(metier, Layer())}
    table = tables.get(req.table)
    if table is None:
        raise HTTPException(status_code=404, detail=f"table inconnue : {req.table}")
    if req.column and req.column not in {c.name for c in table.columns}:
        raise HTTPException(status_code=404, detail=f"colonne inconnue : {req.column}")
    text = " ".join(req.description.split())
    if text:
        await conn.execute(
            "INSERT INTO semantic_descriptions"
            " (source, table_name, column_name, description, updated_by)"
            " VALUES (%s, %s, %s, %s, %s)"
            " ON CONFLICT (source, table_name, column_name) DO UPDATE"
            " SET description = EXCLUDED.description, updated_at = now(),"
            " updated_by = EXCLUDED.updated_by",
            (source, req.table, req.column, text, user.id),
        )
    else:
        await conn.execute(
            "DELETE FROM semantic_descriptions"
            " WHERE source = %s AND table_name = %s AND column_name = %s",
            (source, req.table, req.column),
        )
    await audit(
        "admin",
        op="semantic_description",
        source=source,
        table=req.table,
        column=req.column or None,
        reset=not text,
    )
    return await _layer_out(conn, metier, source)


@router.post("/entries", status_code=201)
async def add_entry(
    req: EntryIn,
    conn: CallerDB,
    metier: DescribedDB,
    audit: Audit,
    user: CurrentUser,
    source: Source = "metier",
) -> EntryOut:
    """Synonyme, indicateur, jointure recommandée ou règle."""
    tables = await _check_tables(metier, req.tables)
    cur = await conn.execute(
        "INSERT INTO semantic_entries (source, kind, term, definition, tables, updated_by)"
        " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (source, req.kind, req.term.strip(), req.definition.strip(), tables, user.id),
    )
    row = await cur.fetchone()
    assert row is not None
    await audit("admin", op="semantic_entry_create", source=source, entry_id=row[0], kind=req.kind)
    return EntryOut(
        id=row[0],
        kind=req.kind,
        term=req.term.strip(),
        definition=req.definition.strip(),
        tables=tables,
    )


@router.put("/entries/{entry_id}")
async def change_entry(
    entry_id: EntryId,
    req: EntryIn,
    conn: CallerDB,
    metier: DescribedDB,
    audit: Audit,
    user: CurrentUser,
    source: Source = "metier",
) -> EntryOut:
    tables = await _check_tables(metier, req.tables)
    cur = await conn.execute(
        "UPDATE semantic_entries SET kind = %s, term = %s, definition = %s, tables = %s,"
        " updated_at = now(), updated_by = %s WHERE id = %s AND source = %s",
        (req.kind, req.term.strip(), req.definition.strip(), tables, user.id, entry_id, source),
    )
    if cur.rowcount != 1:
        raise HTTPException(status_code=404, detail="entrée inconnue")
    await audit(
        "admin", op="semantic_entry_update", source=source, entry_id=entry_id, kind=req.kind
    )
    return EntryOut(
        id=entry_id,
        kind=req.kind,
        term=req.term.strip(),
        definition=req.definition.strip(),
        tables=tables,
    )


@router.delete("/entries/{entry_id}", status_code=204)
async def delete_entry(entry_id: EntryId, conn: CallerDB, audit: Audit) -> None:
    cur = await conn.execute("DELETE FROM semantic_entries WHERE id = %s", (entry_id,))
    if cur.rowcount != 1:
        raise HTTPException(status_code=404, detail="entrée inconnue")
    await audit("admin", op="semantic_entry_delete", entry_id=entry_id)


@router.get("/preview")
async def preview(conn: CallerDB, metier: DescribedDB, source: Source = "metier") -> PreviewOut:
    """Schéma et couche sémantique tels que le modèle les reçoit pour écrire le SQL (toutes
    les tables interrogeables, comme pour un admin)."""
    layer = await load_layer(conn, source)
    tables = [t.name for t in await _catalog(metier, layer, source) if t.has_role]
    return PreviewOut(
        schema=await schema_text(
            metier,
            tables,
            layer.descriptions,
            archivizai.HIDDEN_COLUMNS if source == archivizai.NAME else frozenset(),
        ),
        semantic=semantic_text(layer, tables),
    )
