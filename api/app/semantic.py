"""Couche sémantique de la base métier (phase 8.5, migration 014).

Ce que les admins ajoutent au schéma pour que le modèle parle le langage de l'entreprise :
- descriptions de tables et de colonnes, qui remplacent celles de la base métier ;
- synonymes : « écouté », « le plus populaire » → ventes (invoice_line) ;
- indicateurs : « chiffre d'affaires » = sum(invoice.total) ;
- jointures recommandées : track → album → artist ;
- règles : « l'année dernière » = l'année civile précédente.

Montrée au modèle qui écrit le SQL (après le schéma), et en abrégé à l'aiguillage du mode
auto (vocabulaire), pour les seules tables que l'appelant peut interroger : une entrée qui
cite une table interdite n'est jamais montrée.
"""

from dataclasses import dataclass, field

import psycopg

from app.metier import SCHEMA, TABLE_ROLE_PREFIX

KINDS = ("synonym", "metric", "join", "rule")
TITLES = {
    "synonym": "Synonymes (vocabulaire de l'entreprise)",
    "metric": "Indicateurs (définitions à appliquer)",
    "join": "Jointures recommandées",
    "rule": "Règles",
}


@dataclass(frozen=True)
class Entry:
    id: int
    kind: str
    term: str
    definition: str
    tables: list[str]


@dataclass
class Layer:
    # (table, colonne) → description ; colonne '' : la table
    descriptions: dict[tuple[str, str], str] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)

    def visible(self, allowed: list[str] | set[str]) -> list[Entry]:
        """Entrées dont toutes les tables sont autorisées (sans table : toujours)."""
        allowed = set(allowed)
        return [e for e in self.entries if set(e.tables) <= allowed]


async def load_layer(conn: psycopg.AsyncConnection, source: str = "metier") -> Layer:
    """Couche sémantique d'une base, metier ou archivizai (connexion à la base du RAG)."""
    cur = await conn.execute(
        "SELECT table_name, column_name, description FROM semantic_descriptions WHERE source = %s",
        (source,),
    )
    descriptions = {(t, c): d for t, c, d in await cur.fetchall()}
    cur = await conn.execute(
        "SELECT id, kind, term, definition, tables FROM semantic_entries"
        " WHERE source = %s ORDER BY array_position(%s::text[], kind), lower(term), id",
        (source, list(KINDS)),
    )
    entries = [Entry(*row) for row in await cur.fetchall()]
    return Layer(descriptions, entries)


def semantic_text(layer: Layer, allowed: list[str] | set[str]) -> str:
    """Bloc ajouté au prompt du SQL, après le schéma ; vide sans entrée visible."""
    blocks = []
    visible = layer.visible(allowed)
    for kind in KINDS:
        lines = [
            f"- {e.term} : {e.definition}"
            + (f" (tables : {', '.join(e.tables)})" if e.tables else "")
            for e in visible
            if e.kind == kind
        ]
        if lines:
            blocks.append(f"{TITLES[kind]} :\n" + "\n".join(lines))
    return "\n\n".join(blocks)


def vocabulary_text(layer: Layer, allowed: list[str] | set[str]) -> str:
    """Pour l'aiguillage : mots métier et indicateurs qui relèvent de la base."""
    terms = [e for e in layer.visible(allowed) if e.kind in ("synonym", "metric")]
    return "\n".join(f"- {e.term} : {e.definition}" for e in terms)


# --- Catalogue (page d'administration) -----------------------------------------------------


@dataclass
class CatalogColumn:
    name: str
    type: str
    original: str | None  # COMMENT ON de la base métier
    description: str | None  # effective : celle de la couche sémantique, sinon l'originale


@dataclass
class CatalogTable:
    name: str
    has_role: bool
    original: str | None
    description: str | None
    columns: list[CatalogColumn] = field(default_factory=list)


async def catalog(metier: psycopg.AsyncConnection, layer: Layer) -> list[CatalogTable]:
    """Tables et colonnes de la base métier, avec descriptions d'origine et effectives."""
    cur = await metier.execute(
        "SELECT c.relname, obj_description(c.oid, 'pg_class'),"
        " EXISTS (SELECT FROM pg_roles r WHERE r.rolname = %s::text || c.relname),"
        " a.attname, format_type(a.atttypid, a.atttypmod), col_description(c.oid, a.attnum)"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        " AND NOT c.relispartition ORDER BY c.relname, a.attnum",
        (TABLE_ROLE_PREFIX, SCHEMA),
    )
    tables: dict[str, CatalogTable] = {}
    for table, table_doc, has_role, column, type_, doc in await cur.fetchall():
        if table not in tables:
            tables[table] = CatalogTable(
                table, has_role, table_doc, layer.descriptions.get((table, ""), table_doc)
            )
        tables[table].columns.append(
            CatalogColumn(column, type_, doc, layer.descriptions.get((table, column), doc))
        )
    return list(tables.values())
