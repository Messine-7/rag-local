"""Base archivizai : une base PostgreSQL extérieure, lue en SQL par les admins seulement.

La base entière compte comme une collection nommée « archivizai » : une question posée avec
collections=["archivizai"], ou que le mode auto y envoie, reçoit une réponse calculée sur
toutes ses tables (schéma public), sauf celles qui ne portent que des secrets, et sans les
colonnes de mots de passe ou de jetons (HIDDEN_TABLES, HIDDEN_COLUMNS).
Rien n'y est créé ni modifié : pas de colonne, pas de rôle, pas de table.

Contrairement à la base métier (app.metier), pas de rôle jetable par requête, qui demanderait
d'écrire dans cette base. À la place, pour chaque requête : session et transaction en lecture
seule, annulée à la fin, statement_timeout ; et si le compte est superutilisateur, la requête
est exécutée sous le rôle prédéfini pg_read_all_data (lecture des tables, rien d'autre).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.config import Settings
from app.metier import (
    SCHEMA,
    BusinessTable,
    MetierUnavailable,
    QueryDenied,
    QueryFailed,
    QueryResult,
    QueryTimeout,
    describe_tables,
)

NAME = "archivizai"

# Jamais montrées, ni au modèle ni à l'admin : sessions, jetons, codes et inscriptions en attente
HIDDEN_TABLES = frozenset(
    {
        "account_emailconfirmation",
        "api_account_pending",
        "authtoken_token",
        "django_session",
        "socialaccount_socialapp",
        "socialaccount_socialtoken",
    }
)
# Colonnes masquées, quelle que soit la table : users_user reste lisible (noms, e-mails) sans
# son mot de passe
HIDDEN_COLUMNS = frozenset(
    {
        "password",
        "secret",
        "client_secret",
        "token",
        "token_secret",
        "session_key",
        "session_data",
        "verification_code",
    }
)

# Exécutent du SQL écrit dans une chaîne, invisible pour app.text_to_sql.validate : sans rôle
# jetable derrière, elles sont refusées ici
FORBIDDEN_FUNCTIONS = frozenset(
    {
        "query_to_xml",
        "query_to_xmlschema",
        "query_to_xml_and_xmlschema",
        "cursor_to_xml",
        "cursor_to_xmlschema",
        "table_to_xml",
        "table_to_xmlschema",
        "table_to_xml_and_xmlschema",
        "schema_to_xml",
        "schema_to_xmlschema",
        "schema_to_xml_and_xmlschema",
        "database_to_xml",
        "database_to_xmlschema",
        "database_to_xml_and_xmlschema",
        "ts_stat",
        "ts_rewrite",
    }
)


def configured(settings: Settings) -> bool:
    return bool(settings.archivizai_host and settings.archivizai_password)


@asynccontextmanager
async def connection(settings: Settings) -> AsyncIterator[psycopg.AsyncConnection]:
    """Connexion en lecture seule, hors transaction (run_query ouvre la sienne)."""
    if not configured(settings):
        raise MetierUnavailable("base archivizai non configurée (ARCHIVIZAI_HOST)")
    conninfo = make_conninfo(
        host=settings.archivizai_host,
        port=settings.archivizai_port,
        dbname=settings.archivizai_db,
        user=settings.archivizai_user,
        password=settings.archivizai_password,
        application_name="rag-local",
        options="-c default_transaction_read_only=on",
    )
    try:
        # Délai court : en mode auto, chaque question d'un admin passe par ici
        conn = await psycopg.AsyncConnection.connect(conninfo, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        raise MetierUnavailable("base archivizai injoignable (tunnel ? mot de passe ?)") from exc
    async with conn:
        yield conn


async def tables(conn: psycopg.AsyncConnection) -> list[BusinessTable]:
    """Tables du schéma public, sauf HIDDEN_TABLES : toutes interrogeables."""
    return [
        BusinessTable(t.name, t.description, True)
        for t in await describe_tables(conn)
        if t.name not in HIDDEN_TABLES
    ]


@dataclass(frozen=True)
class Mask:
    """Ce que app.text_to_sql.validate doit savoir pour appliquer le masquage."""

    columns: dict[str, list[str]]  # table à colonnes masquées → ses colonnes visibles
    relations: frozenset[str]  # toutes les relations de la base : noms interdits à un WITH


async def load_mask(conn: psycopg.AsyncConnection) -> Mask:
    cur = await conn.execute(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
        " WHERE n.nspname = %s ORDER BY c.relname, a.attnum",
        (SCHEMA,),
    )
    columns: dict[str, list[str]] = {}
    for table, column in await cur.fetchall():
        columns.setdefault(table, []).append(column)
    cur = await conn.execute("SELECT DISTINCT lower(relname) FROM pg_class")
    return Mask(
        columns={
            table: [c for c in names if c not in HIDDEN_COLUMNS]
            for table, names in columns.items()
            if HIDDEN_COLUMNS & set(names)
        },
        relations=frozenset(row[0] for row in await cur.fetchall()),
    )


async def run_query(
    conn: psycopg.AsyncConnection, query: str, *, max_rows: int, timeout_ms: int
) -> QueryResult:
    """Exécute une requête (une seule instruction) en lecture seule, puis annule tout."""
    try:
        async with conn.transaction(force_rollback=True):
            await conn.execute("SET LOCAL transaction_read_only = on")
            await conn.execute(
                sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(int(timeout_ms)))
            )
            cur = await conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = session_user")
            row = await cur.fetchone()
            if row is not None and row[0]:
                await conn.execute("SET LOCAL ROLE pg_read_all_data")
            cur = await conn.execute(query.encode(), prepare=True)  # type: ignore[arg-type]
            if cur.description is None:
                raise QueryFailed("la requête ne renvoie pas de lignes")
            columns = [d.name for d in cur.description]
            rows = await cur.fetchmany(max_rows + 1)
    except psycopg.errors.InsufficientPrivilege as exc:
        raise QueryDenied(f"accès refusé : {exc.diag.message_primary}") from exc
    except psycopg.errors.ReadOnlySqlTransaction as exc:
        raise QueryDenied(f"lecture seule : {exc.diag.message_primary}") from exc
    except psycopg.errors.QueryCanceled as exc:
        raise QueryTimeout(f"requête trop longue (plus de {timeout_ms} ms)") from exc
    except psycopg.Error as exc:
        raise QueryFailed((exc.diag.message_primary or str(exc)).strip()) from exc
    return QueryResult(columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows)
