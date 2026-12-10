"""Questions sur la base métier (phase 6.3) : le LLM écrit le SQL, Postgres l'exécute.

POST /ask avec mode="sql" (routes_ask) :
1. tables autorisées pour l'appelant (app.metier.allowed_tables, phase 6.2) ;
2. schéma de ces tables seulement, lu dans le catalogue de la base métier (colonnes, types,
   descriptions, clés) : le LLM ne voit rien des autres ;
3. le LLM écrit une requête ; validate() la vérifie avec sqlglot : une seule instruction,
   lecture seule, tables autorisées, pas de fonction dangereuse, LIMIT imposé ;
4. trace « sql » au journal d'accès, validée avant l'exécution ;
5. exécution sous un rôle jetable (app.metier.run_query) ; en cas d'erreur SQL ou de requête
   refusée par validate(), le message est renvoyé au LLM pour une nouvelle tentative ;
6. le LLM répond à la question à partir du résultat.

validate() n'est qu'une première barrière, qui donne au LLM un message clair pour corriger :
c'est Postgres qui applique les droits (rôle jetable, lecture seule, statement_timeout),
même pour une requête que sqlglot comprendrait mal.
"""

import datetime as dt
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import psycopg
import sqlglot
from sqlglot import exp

from app.conversations import Message
from app.metier import SCHEMA, QueryResult

# sqlglot signale les instructions qu'il ne sait pas analyser ; validate() les refuse déjà
logging.getLogger("sqlglot").setLevel(logging.ERROR)

DIALECT = "postgres"
IMPOSSIBLE = "IMPOSSIBLE"

SQL_PROMPT = f"""Tu écris des requêtes SQL pour PostgreSQL. Tu reçois le schéma d'une base \
de données métier et une question en français : écris UNE requête qui y répond.

Règles :
- Une seule requête SELECT (WITH permis), en lecture seule.
- Uniquement les tables et colonnes du schéma ci-dessous, sans préfixe de schéma.
- Des alias de colonnes clairs, en français.
- Pour une liste, trie les lignes de façon utile.
- Si la question ne peut pas être traitée avec ces tables, réponds seulement : {IMPOSSIBLE}
- Réponds uniquement par la requête, dans un bloc ```sql, sans explication."""

ANSWER_PROMPT = """Tu es l'assistant d'une entreprise. Tu réponds en français à la question \
de l'utilisateur, uniquement à partir du résultat de la requête SQL ci-dessous, exécutée \
sur la base de données métier.

Règles :
- N'invente aucune valeur : chaque chiffre vient du résultat.
- Sois précis et concis ; un tableau ou une liste si le résultat a plusieurs lignes.
- Ne recopie pas la requête SQL : elle est montrée à part à l'utilisateur.
- Si le résultat est incomplet (lignes tronquées), dis-le."""

NO_TABLE_ANSWER = (
    "Vous n'avez accès à aucune table de la base métier : demandez à un administrateur."
)
IMPOSSIBLE_ANSWER = (
    "Je ne peux pas répondre à cette question avec les tables de la base métier auxquelles "
    "vous avez accès."
)
EMPTY_ANSWER = "La requête ne renvoie aucune ligne."

# Défense en profondeur : Postgres refuse déjà la plupart (droits, lecture seule, timeout)
FORBIDDEN_FUNCTIONS = frozenset(
    {
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "set_config",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "lo_import",
        "lo_export",
        "lo_get",
        "lo_put",
        "dblink",
        "dblink_exec",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "pg_notify",
    }
)
_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter)
_SQL_BLOCK = re.compile(r"```(?:sql|postgresql)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)


class InvalidQuery(Exception):
    """Requête refusée avant exécution ; le message est renvoyé au LLM pour corriger."""


# --- Schéma montré au LLM -------------------------------------------------------------------


async def schema_text(
    conn: psycopg.AsyncConnection,
    tables: list[str],
    descriptions: dict[tuple[str, str], str] | None = None,
    hidden: frozenset[str] = frozenset(),
) -> str:
    """Description des tables autorisées : colonnes, types, descriptions, clés primaires et
    étrangères (vers des tables autorisées seulement). Lue dans pg_catalog : metier_query n'a
    aucun droit sur les tables, et information_schema ne montre que les colonnes lisibles.
    descriptions : celles de la couche sémantique (app.semantic), qui remplacent les
    COMMENT ON ; clé (table, colonne), colonne '' pour la table. hidden : colonnes à
    ne pas montrer."""
    descriptions = descriptions or {}
    cur = await conn.execute(
        "SELECT c.relname, obj_description(c.oid, 'pg_class'), a.attname,"
        " format_type(a.atttypid, a.atttypmod), a.attnotnull, col_description(c.oid, a.attnum)"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
        " WHERE n.nspname = %s AND c.relname = ANY(%s) ORDER BY c.relname, a.attnum",
        (SCHEMA, tables),
    )
    columns = await cur.fetchall()
    cur = await conn.execute(
        "SELECT c.relname, k.contype, pg_get_constraintdef(k.oid), r.relname"
        " FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN pg_class r ON r.oid = k.confrelid"
        " WHERE n.nspname = %s AND c.relname = ANY(%s) AND k.contype IN ('p', 'f')"
        " ORDER BY c.relname, k.contype DESC, k.conname",
        (SCHEMA, tables),
    )
    allowed = set(tables)
    keys: dict[str, list[str]] = {}
    for table, kind, definition, target in await cur.fetchall():
        if kind == "p" or target in allowed:  # pas de lien vers une table interdite
            keys.setdefault(table, []).append(definition)

    blocks: list[str] = []
    current = None
    for table, table_doc, name, type_, not_null, doc in columns:
        if name in hidden:
            continue
        table_doc = descriptions.get((table, ""), table_doc)
        doc = descriptions.get((table, name), doc)
        if table != current:
            if current is not None:
                blocks[-1] += "".join(f"\n  {k}" for k in keys.get(current, []))
            current = table
            blocks.append(f"Table {table}" + (f" — {table_doc}" if table_doc else ""))
        line = f"\n  {name} {type_}" + (" NOT NULL" if not_null else "")
        blocks[-1] += line + (f" — {doc}" if doc else "")
    if current is not None:
        blocks[-1] += "".join(f"\n  {k}" for k in keys.get(current, []))
    return "\n\n".join(blocks)


# --- Génération et validation --------------------------------------------------------------


def _history_text(m: Message) -> str:
    if m.role == "assistant" and m.sql and m.sql.get("query"):
        return f"{m.content}\n\nRequête SQL utilisée :\n{m.sql['query']}"
    return m.content


def build_sql_messages(
    question: str,
    schema: str,
    history: list[Message],
    failures: list[tuple[str, str]],
    semantic: str = "",
    chart_hint: str = "",
    context: str = "",
) -> list[dict[str, str]]:
    """Prompt de génération ; failures : requêtes déjà essayées et leur erreur ; semantic :
    couche sémantique (app.semantic.semantic_text), à suivre en priorité ; chart_hint : forme
    du résultat pour le graphique demandé (app.charts.sql_hint) ; context : précisions sur la
    base interrogée."""
    system = f"{SQL_PROMPT}\n\nSchéma :\n\n{schema}"
    if context:
        system += f"\n\n{context}"
    if chart_hint:
        system += f"\n\nGraphique : {chart_hint}"
    if semantic:
        system += (
            "\n\nCouche sémantique de l'entreprise (à appliquer en priorité : un mot de la "
            f"question défini ici a ce sens-là) :\n\n{semantic}"
        )
    messages = [{"role": "system", "content": system}]
    messages += [{"role": m.role, "content": _history_text(m)} for m in history]
    messages.append({"role": "user", "content": question})
    for query, error in failures:
        messages.append({"role": "assistant", "content": f"```sql\n{query}\n```"})
        messages.append(
            {"role": "user", "content": f"Cette requête a échoué : {error}\nCorrige-la."}
        )
    return messages


def extract_sql(text: str) -> str | None:
    """Requête dans la réponse du LLM (bloc ```sql ou texte brut) ; None : IMPOSSIBLE."""
    match = _SQL_BLOCK.search(text)
    query = (match.group(1) if match else text).strip()
    if query.strip("`. ").upper() == IMPOSSIBLE or not query:
        return None
    return query.rstrip().rstrip(";").strip()


@dataclass(frozen=True)
class ValidQuery:
    sql: str  # requête réécrite par sqlglot, LIMIT compris : celle qui est exécutée
    tables: tuple[str, ...]  # tables lues (sans les CTE)


def validate(
    query: str,
    allowed: list[str],
    *,
    max_rows: int,
    forbidden: frozenset[str] = frozenset(),
    reserved: frozenset[str] = frozenset(),
    visible: dict[str, list[str]] | None = None,
) -> ValidQuery:
    """Vérifie la requête du LLM et impose un LIMIT ; InvalidQuery sinon. forbidden : fonctions
    refusées en plus de FORBIDDEN_FUNCTIONS ; reserved : noms qu'un WITH ne peut pas prendre
    (tables réelles, sinon « WITH t AS (SELECT * FROM t) » cacherait la lecture de t) ;
    visible : tables à colonnes masquées, remplacées par une sous-requête de leurs colonnes
    visibles."""
    try:
        statements = [s for s in sqlglot.parse(query, dialect=DIALECT) if s is not None]
    except sqlglot.errors.SqlglotError as exc:
        raise InvalidQuery(f"syntaxe : {str(exc).splitlines()[0]}") from exc
    if len(statements) != 1:
        raise InvalidQuery("une seule instruction attendue")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise InvalidQuery("seules les requêtes SELECT sont permises")
    if tree.find(*_WRITES) is not None or tree.find(exp.Into) is not None:
        raise InvalidQuery("lecture seule : aucune modification permise")
    for func in tree.find_all(exp.Func):
        name = func.name if isinstance(func, exp.Anonymous) else func.sql_name()
        if name.lower() in FORBIDDEN_FUNCTIONS | forbidden:
            raise InvalidQuery(f"fonction interdite : {name.lower()}")

    ctes = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    if taken := sorted(name for name in ctes if name.lower() in reserved):
        raise InvalidQuery(f"nom de WITH déjà pris par une table : {', '.join(taken)}")
    used: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # fonction dans le FROM (generate_series…)
        if table.db and table.db != SCHEMA:
            raise InvalidQuery(f"table non autorisée : {table.db}.{table.name}")
        if table.name not in ctes or table.db:
            used.add(table.name)
    refused = sorted(used - set(allowed))
    if refused:
        raise InvalidQuery(f"table inconnue ou non autorisée : {', '.join(refused)}")

    for table in list(tree.find_all(exp.Table)):
        columns = (visible or {}).get(table.name) if table.name not in ctes else None
        if not columns or not isinstance(table.this, exp.Identifier):
            continue
        masked = exp.select(*(exp.column(c, quoted=True) for c in columns)).from_(
            exp.to_table(table.name, dialect=DIALECT)
        )
        alias = table.args.get("alias") or exp.TableAlias(this=exp.to_identifier(table.name))
        replacement = exp.Subquery(this=masked, alias=alias.copy())
        if joins := table.args.get("joins"):
            replacement.set("joins", [j.copy() for j in joins])
        table.replace(replacement)

    # Une ligne de plus que max_rows : run_query sait ainsi si le résultat est tronqué
    cap = max_rows + 1
    limit = tree.args.get("limit")
    current = limit.expression if isinstance(limit, exp.Limit) else None
    if not (isinstance(current, exp.Literal) and current.is_int and int(current.this) <= cap):
        tree = tree.limit(cap)
    return ValidQuery(sql=tree.sql(dialect=DIALECT), tables=tuple(sorted(used)))


# --- Résultat ---------------------------------------------------------------------------


def jsonable(value: Any) -> Any:
    """Valeur d'une cellule pour le JSON (réponse, conversation enregistrée)."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dt.date | dt.time | dt.datetime):
        return value.isoformat()
    if isinstance(value, bytes | memoryview):
        return "<binaire>"
    return str(value)


def result_rows(result: QueryResult) -> list[list[Any]]:
    return [[jsonable(v) for v in row] for row in result.rows]


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def build_answer_messages(
    question: str,
    query: str,
    columns: list[str],
    rows: list[list[Any]],
    *,
    truncated: bool,
    prompt_rows: int,
    history: list[Message],
    chart_hint: str = "",
) -> list[dict[str, str]]:
    """Prompt de la réponse : la requête et son résultat (prompt_rows lignes au plus) ;
    chart_hint : règle sur le graphique affiché sous la réponse (app.charts.answer_hint)."""
    shown = rows[:prompt_rows]
    table = "| " + " | ".join(_cell(c) for c in columns) + " |\n"
    table += "|" + "---|" * len(columns) + "\n"
    table += "".join("| " + " | ".join(_cell(v) for v in row) + " |\n" for row in shown)
    note = ""
    if truncated or len(rows) > len(shown):
        note = f"\n(Résultat tronqué : seules les {len(shown)} premières lignes sont montrées.)"
    rules = f"{ANSWER_PROMPT}\n{chart_hint}" if chart_hint else ANSWER_PROMPT
    content = (
        f"{rules}\n\nRequête SQL :\n{query}\n\nRésultat ({len(rows)} ligne(s)) :\n{table}{note}"
    )
    messages = [{"role": "system", "content": content}]
    messages += [{"role": m.role, "content": m.content} for m in history]
    messages.append({"role": "user", "content": question})
    return messages
