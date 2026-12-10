"""Aiguillage des questions (phase 6.5) : documents (mode rag) ou base métier (mode sql).

POST /ask avec mode="auto" : avant de répondre, un appel court au modèle (température 0)
classe la question à partir de ce que l'appelant peut interroger : ses collections (avec
quelques noms de documents) et ses tables (avec leur description). Le modèle répond d'un
seul mot.

Raccourcis sans appel au modèle : aucune table accessible (ou base métier injoignable) →
documents ; aucune collection → base. Réponse illisible ou modèle en échec → documents
(comportement historique de /ask). Filet de sécurité dans routes_ask : une question
aiguillée vers la base à laquelle le modèle répond IMPOSSIBLE repart vers les documents.

Pour un admin, une troisième source : la base archivizai (app.archivizai), aussi en SQL.

« Les deux sources dans une même réponse » n'est pas fait : choix entre l'une et l'autre.
"""

import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

import psycopg

from app.conversations import Message
from app.llm import LLMClient, LLMError
from app.metier import BusinessTable

log = logging.getLogger(__name__)

Route = Literal["rag", "sql", "archivizai"]

ROUTE_PROMPT = """Tu aiguilles la question d'un utilisateur vers la source qui permet d'y \
répondre. Deux sources :

- documents : des fichiers PDF (rapports, contrats, procédures, notes…), rangés en \
collections ; on y cherche des passages de texte ;
- base : une base de données métier, interrogée en SQL ; elle donne des chiffres, des \
comptes, des listes, des classements, des montants calculés à partir de ses tables.

Choisis base si la question porte sur les données de ces tables ; documents sinon (contenu \
d'un document, explication, procédure, chiffre écrit dans un rapport).
Une demande de graphique (camembert, courbe, barres) sur les données de ces tables va vers \
base : le graphique est calculé à partir du résultat de la requête.
Dans une conversation, une question de suivi (« Et pour 2024 ? ») garde en général la source \
de la question précédente.

Réponds par un seul mot : documents ou base."""

# Ajouté pour un admin quand la base archivizai est joignable
ARCHIVIZAI_PROMPT = """Une troisième source est disponible :

- archivizai : la base de données de l'application Archivizai, interrogée en SQL elle aussi.

Choisis archivizai si la question nomme Archivizai, ou si ce sont les tables d'archivizai \
(listées plus bas) qui contiennent la réponse, même sans nommer Archivizai ; aussi pour voir ou \
afficher des images générées. « base » ne désigne que les tables de la base métier, jamais \
celles d'archivizai.

Réponds par un seul mot : documents, base ou archivizai."""

MAX_DOCUMENTS = 5  # noms de documents montrés par collection
MAX_MESSAGE_CHARS = 300
_WORD = re.compile(r"[a-z]+")


@dataclass(frozen=True)
class RouteChoice:
    route: Route
    reason: str  # model, no_table, no_collection, collections_filter, unreadable, model_error
    prompt_tokens: int = 0
    completion_tokens: int = 0


async def accessible_collections(
    conn: psycopg.AsyncConnection,
) -> list[tuple[str, list[str]]]:
    """Collections lisibles par l'appelant (Row-Level Security), avec leurs derniers
    documents prêts."""
    cur = await conn.execute(
        "SELECT c.name, coalesce((SELECT array_agg(x.filename) FROM ("
        "   SELECT d.filename FROM documents d WHERE d.collection_id = c.id"
        "   AND d.status = 'ready' ORDER BY d.created_at DESC LIMIT %s) x), '{}')"
        " FROM collections c ORDER BY c.name",
        (MAX_DOCUMENTS,),
    )
    return [(name, list(files)) for name, files in await cur.fetchall()]


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + "…"


def build_route_messages(
    question: str,
    collections: list[tuple[str, list[str]]],
    tables: list[BusinessTable],
    history: list[Message],
    vocabulary: str = "",
    archivizai: list[BusinessTable] | None = None,
    archivizai_vocabulary: str = "",
) -> list[dict[str, str]]:
    docs = "\n".join(
        f"- {name}" + (f" : {', '.join(files)}" if files else "") for name, files in collections
    )

    def listing(items: list[BusinessTable]) -> str:
        return "\n".join(
            f"- {t.name}" + (f" : {t.description}" if t.description else "") for t in items
        )

    base = listing(tables)
    lines = []
    for m in history:
        if m.role == "user":
            lines.append(f"Utilisateur : {_short(m.content)}")
        else:
            source = "base" if m.sql else "documents"
            if m.sql and m.sql.get("source") == "archivizai":
                source = "archivizai"
            lines.append(f"Assistant (source : {source}) : {_short(m.content)}")
    conversation = ("Conversation :\n" + "\n".join(lines) + "\n\n") if lines else ""
    system = f"{ROUTE_PROMPT}\n\nCollections de documents :\n{docs}\n\nTables de la base :\n{base}"
    if vocabulary:  # couche sémantique : ces mots relèvent de la base
        system += f"\n\nVocabulaire de la base (synonymes, indicateurs) :\n{vocabulary}"
    if archivizai:
        system += f"\n\n{ARCHIVIZAI_PROMPT}\n\nTables d'archivizai :\n{listing(archivizai)}"
        if archivizai_vocabulary:
            system += f"\n\nVocabulaire d'archivizai :\n{archivizai_vocabulary}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"{conversation}Question : {question}"},
    ]


def parse_route(text: str) -> Route | None:
    """Premier mot reconnu de la réponse ; None si aucun."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    for word in _WORD.findall(plain):
        if word == "archivizai":
            return "archivizai"
        if word in ("base", "sql", "donnees"):
            return "sql"
        if word.startswith("document") or word == "rag":
            return "rag"
    return None


async def choose_route(
    llm: LLMClient,
    question: str,
    *,
    collections: list[tuple[str, list[str]]],
    tables: list[BusinessTable],
    history: list[Message],
    model: str,
    reasoning_effort: str | None,
    vocabulary: str = "",
    archivizai: list[BusinessTable] | None = None,
    archivizai_vocabulary: str = "",
) -> RouteChoice:
    if not tables and not archivizai:
        return RouteChoice("rag", "no_table")
    if not collections and not archivizai:
        return RouteChoice("sql", "no_collection")
    try:
        generation = await llm.chat(
            build_route_messages(
                question,
                collections,
                tables,
                history,
                vocabulary,
                archivizai,
                archivizai_vocabulary,
            ),
            model=model,
            max_tokens=10,
            temperature=0.0,
            reasoning_effort=reasoning_effort,
        )
    except LLMError as exc:
        log.warning("aiguillage impossible, documents par défaut : %s", exc)
        return RouteChoice("rag", "model_error")
    route = parse_route(generation.text)
    # Une source que l'appelant n'a pas ne compte pas comme un choix
    if route == "archivizai" and not archivizai:
        route = None
    elif route == "sql" and not tables:  # une seule base accessible
        route = "archivizai"
    if route is None:
        log.warning("aiguillage illisible, documents par défaut : %r", generation.text[:100])
        return RouteChoice(
            "rag", "unreadable", generation.prompt_tokens, generation.completion_tokens
        )
    return RouteChoice(route, "model", generation.prompt_tokens, generation.completion_tokens)
