"""Base métier (phase 6.1) : la base sur laquelle le LLM génère du SQL (Text-to-SQL).

Une autre base du même serveur Postgres (« metier » par défaut), séparée de celle du RAG.
Données de démonstration : Chinook, un disquaire en ligne (licence MIT), chargé par
« python -m app.admin load-chinook ». Une autre base s'y branche de la même façon : ses
tables du schéma public, puis « python -m app.admin metier-roles ».

Droits appliqués par Postgres, pas par le prompt ni par le code :
- un rôle par table (metier_t_<table>), qui n'a que SELECT sur sa table ;
- le rôle de connexion de l'API, metier_query (migration 008), n'a aucun droit sur les
  tables : seulement l'option ADMIN sur les rôles de tables, et CREATEROLE ;
- pour chaque requête, dans une transaction : création d'un rôle jetable, qui reçoit les
  rôles des tables autorisées pour l'utilisateur ; SET LOCAL ROLE vers lui ; transaction
  passée en lecture seule ; exécution ; ROLLBACK. CREATE ROLE et GRANT sont annulés avec la
  transaction : rien ne reste en base, rien à synchroniser quand les droits changent.

Le rôle jetable et les tables accordées sont connus avant l'exécution (new_grant) : la trace
est écrite au journal d'accès (action « sql », TempGrant.trace()) avant de lancer la requête.

Qui a droit à quelles tables (phase 6.2) : table sql_grants de la base du RAG, par groupe
(migration 009, routes /admin/groups/{id}/tables) ; allowed_tables() en fait la liste.
"""

import hashlib
import re
import secrets
import urllib.request
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

QUERY_ROLE = "metier_query"
# Lecture seule pour un client SQL (migration 003, create-db-reader) : lit aussi la base métier
READER_ROLE = "rag_readonly"
TABLE_ROLE_PREFIX = "metier_t_"
TEMP_ROLE_PREFIX = "metier_q_"
SCHEMA = "public"
MAX_IDENTIFIER_BYTES = 63  # au-delà, Postgres tronque les noms

# Script officiel, version figée et vérifiée : un fichier modifié est refusé
CHINOOK_URL = (
    "https://github.com/lerocha/chinook-database/releases/download/v1.4.5/Chinook_PostgreSql.sql"
)
CHINOOK_SHA256 = "e3fde5c1a5b51a2a91429a702c9ca6e69ba56e6c7f5e112724d70c3d03db695e"
# Description des tables et colonnes en français : ce que le LLM verra du schéma
CHINOOK_COMMENTS = Path(__file__).parent / "chinook_comments.sql"


class MetierError(Exception):
    """Requête refusée ou en échec ; le message peut être montré à l'utilisateur."""


class UnknownTable(MetierError):
    """Table sans rôle metier_t_ (absente de la base, ou metier-roles pas relancé)."""


class QueryDenied(MetierError):
    """Table non autorisée, ou tentative d'écriture : refusé par Postgres."""


class QueryTimeout(MetierError):
    pass


class MetierUnavailable(MetierError):
    """Pas de base métier configurée, ou connexion impossible."""


class QueryFailed(MetierError):
    """Erreur SQL (syntaxe, colonne inconnue…) : message à renvoyer au LLM pour corriger."""


@dataclass(frozen=True)
class TempGrant:
    """Rôle jetable d'une requête, et les tables qui lui sont accordées."""

    role: str
    tables: tuple[str, ...]

    def trace(self) -> dict[str, Any]:
        """Détail du journal d'accès (action « sql »)."""
        return {"temp_role": self.role, "tables_granted": list(self.tables)}


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool  # plus de max_rows lignes : seules les premières sont gardées


@asynccontextmanager
async def query_connection(url: str) -> AsyncIterator[psycopg.AsyncConnection]:
    """Connexion de metier_query à la base métier (METIER_DATABASE_URL), hors transaction
    (autocommit) : run_query ouvre la sienne."""
    if not url:
        raise MetierUnavailable("pas de base métier (METIER_DATABASE_URL)")
    try:
        conn = await psycopg.AsyncConnection.connect(url, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        raise MetierUnavailable("base métier injoignable (METIER_DB_PASSWORD ?)") from exc
    async with conn:
        yield conn


def owner_url(database_url: str, metier_database_url: str) -> str:
    """Connexion du propriétaire (rôle rag) à la base métier : celle de DATABASE_URL, avec le
    nom de base de METIER_DATABASE_URL."""
    dbname = conninfo_to_dict(metier_database_url).get("dbname") or "metier"
    return make_conninfo(database_url, dbname=dbname)


async def set_query_password(conn: psycopg.AsyncConnection, password: str) -> None:
    """Ouvre la connexion de metier_query (migration 008) avec METIER_DB_PASSWORD. Exécuté par
    le propriétaire à chaque démarrage de l'API, comme pour rag_api."""
    await conn.execute(
        sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
            sql.Identifier(QUERY_ROLE), sql.Literal(password)
        )
    )


def table_role(table: str) -> str:
    role = TABLE_ROLE_PREFIX + table
    if len(role.encode()) > MAX_IDENTIFIER_BYTES:
        raise UnknownTable(f"nom de table trop long pour un rôle : {table}")
    return role


def new_grant(tables: Iterable[str]) -> TempGrant:
    """Rôle jetable pour ces tables (nom aléatoire : jamais deux fois le même)."""
    names = tuple(sorted(set(tables)))
    for name in names:
        table_role(name)
    return TempGrant(role=TEMP_ROLE_PREFIX + secrets.token_hex(8), tables=names)


async def business_tables(conn: psycopg.AsyncConnection) -> list[str]:
    """Tables et vues du schéma public de la base métier (sans les partitions)."""
    cur = await conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        " AND NOT c.relispartition ORDER BY c.relname",
        (SCHEMA,),
    )
    return [row[0] for row in await cur.fetchall()]


@dataclass(frozen=True)
class BusinessTable:
    name: str
    description: str | None  # commentaire de la table (COMMENT ON TABLE)
    has_role: bool  # False : metier-roles pas relancé depuis l'ajout de la table


async def describe_tables(conn: psycopg.AsyncConnection) -> list[BusinessTable]:
    """Tables de la base métier, avec leur description et la présence de leur rôle. Lisible
    par metier_query : le catalogue ne demande aucun droit sur les tables."""
    cur = await conn.execute(
        "SELECT c.relname, obj_description(c.oid, 'pg_class'),"
        " EXISTS (SELECT FROM pg_roles r WHERE r.rolname = %s::text || c.relname)"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        " AND NOT c.relispartition ORDER BY c.relname",
        (TABLE_ROLE_PREFIX, SCHEMA),
    )
    return [BusinessTable(*row) for row in await cur.fetchall()]


async def allowed_tables(
    rag: psycopg.AsyncConnection, metier: psycopg.AsyncConnection, *, is_admin: bool
) -> list[str]:
    """Tables que l'appelant peut interroger. rag : connexion de l'appelant à la base du RAG
    (app.token_hash posé) ; metier : connexion à la base métier.

    Un admin a toutes les tables qui ont leur rôle (comme toutes les collections). Les
    autres : les tables accordées à leurs groupes (sql_grants, migration 009) qui existent
    encore dans la base métier avec leur rôle."""
    tables = {t.name for t in await describe_tables(metier) if t.has_role}
    if is_admin:
        return sorted(tables)
    cur = await rag.execute("SELECT rag_sql_tables()")
    row = await cur.fetchone()
    granted = set(row[0]) if row is not None else set()
    return sorted(tables & granted)


async def setup_roles(conn: psycopg.AsyncConnection) -> list[str]:
    """Rôles de tables de la base métier, à lancer par son propriétaire après chaque ajout de
    table. Sans effet sur ce qui existe déjà : peut être relancé.

    Ferme aussi la base à tout autre rôle (PUBLIC) : seuls le propriétaire, metier_query et
    rag_readonly (comptes DBeaver, lecture de toutes les tables) s'y connectent, et une
    table n'est lisible que par son rôle."""
    dbname = sql.Identifier(conn.info.dbname)
    query_role = sql.Identifier(QUERY_ROLE)
    schema = sql.Identifier(SCHEMA)
    await conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(dbname))
    await conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(dbname, query_role))
    await conn.execute(sql.SQL("REVOKE CREATE ON SCHEMA {} FROM PUBLIC").format(schema))
    cur = await conn.execute("SELECT FROM pg_roles WHERE rolname = %s", (READER_ROLE,))
    reader = sql.Identifier(READER_ROLE) if await cur.fetchone() is not None else None
    if reader is not None:
        await conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(dbname, reader))
    tables = await business_tables(conn)
    for table in tables:
        role = sql.Identifier(table_role(table))
        cur = await conn.execute("SELECT FROM pg_roles WHERE rolname = %s", (table_role(table),))
        if await cur.fetchone() is None:
            await conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
        target = sql.Identifier(SCHEMA, table)
        await conn.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(target))
        await conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, role))
        await conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(target, role))
        # ADMIN seul : metier_query peut accorder ce rôle, sans en avoir les droits lui-même
        await conn.execute(
            sql.SQL("GRANT {} TO {} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE").format(
                role, query_role
            )
        )
        if reader is not None:  # lecture seule : rien d'autre que SELECT dans ces rôles
            await conn.execute(sql.SQL("GRANT {} TO {}").format(role, reader))
    return tables


async def run_query(
    conn: psycopg.AsyncConnection,
    grant: TempGrant,
    query: str,
    *,
    max_rows: int,
    timeout_ms: int,
) -> QueryResult:
    """Exécute une requête sous le rôle jetable de grant, en lecture seule, puis annule tout.

    conn : connexion de metier_query à la base métier, hors transaction. La requête doit
    être une seule instruction (prepare=True : Postgres refuse « …; … »)."""
    try:
        async with conn.transaction(force_rollback=True):
            # Le créateur du rôle jetable reçoit le droit de passer sous ce rôle (SET), sans
            # en hériter les droits
            await conn.execute("SET LOCAL createrole_self_grant = 'set'")
            role = sql.Identifier(grant.role)
            await conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
            if grant.tables:
                roles = sql.SQL(", ").join(sql.Identifier(table_role(t)) for t in grant.tables)
                try:
                    await conn.execute(sql.SQL("GRANT {} TO {}").format(roles, role))
                except (
                    psycopg.errors.UndefinedObject,
                    psycopg.errors.InsufficientPrivilege,
                ) as exc:
                    raise UnknownTable(
                        f"table sans rôle dans la base métier : {', '.join(grant.tables)}"
                        " (lancer python -m app.admin metier-roles)"
                    ) from exc
            await conn.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            await conn.execute(
                sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(int(timeout_ms)))
            )
            # Après les CREATE ROLE et GRANT, et avant la requête : on ne peut plus revenir
            # en lecture-écriture une fois une requête lancée
            await conn.execute("SET LOCAL transaction_read_only = on")
            cur = await conn.execute(query.encode(), prepare=True)  # type: ignore[arg-type]
            if cur.description is None:
                raise QueryFailed("la requête ne renvoie pas de lignes")
            columns = [d.name for d in cur.description]
            rows = await cur.fetchmany(max_rows + 1)
    except MetierError:
        raise
    except psycopg.errors.InsufficientPrivilege as exc:
        raise QueryDenied(f"accès refusé : {_message(exc)}") from exc
    except psycopg.errors.ReadOnlySqlTransaction as exc:
        raise QueryDenied(f"lecture seule : {_message(exc)}") from exc
    except psycopg.errors.QueryCanceled as exc:
        raise QueryTimeout(f"requête trop longue (plus de {timeout_ms} ms)") from exc
    except psycopg.Error as exc:
        raise QueryFailed(_message(exc)) from exc
    return QueryResult(columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows)


def _message(exc: psycopg.Error) -> str:
    return (exc.diag.message_primary or str(exc)).strip()


# --- Chinook (données de démonstration) -----------------------------------------------------

_DATABASE_COMMANDS = re.compile(r"^\s*(DROP\s+DATABASE|CREATE\s+DATABASE|\\c\b)", re.IGNORECASE)


def fetch_chinook(path: Path | None = None) -> str:
    """Script Chinook officiel, téléchargé (ou lu dans path), refusé si son empreinte diffère."""
    if path is not None:
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(CHINOOK_URL, timeout=120) as response:  # noqa: S310
            data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != CHINOOK_SHA256:
        raise ValueError(f"script Chinook inattendu (SHA-256 {digest}, attendu {CHINOOK_SHA256})")
    return data.decode("utf-8")


def chinook_script(text: str) -> str:
    """Le script sans ses commandes de création de base (DROP/CREATE DATABASE, \\c de psql) :
    il est exécuté dans la base métier, déjà créée."""
    return "\n".join(line for line in text.splitlines() if not _DATABASE_COMMANDS.match(line))


async def load_chinook(conn: psycopg.AsyncConnection, script: str) -> list[str]:
    """Tables, données, commentaires en français, puis rôles de tables. conn : propriétaire,
    base métier vide."""
    async with conn.transaction():
        # Sans paramètres, psycopg envoie le script tel quel : plusieurs instructions permises
        await conn.execute(chinook_script(script).encode())  # type: ignore[arg-type]
        await conn.execute(CHINOOK_COMMENTS.read_bytes())  # type: ignore[arg-type]
        return await setup_roles(conn)
