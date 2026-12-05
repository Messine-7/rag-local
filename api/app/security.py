"""Tentatives interdites : injection de consignes, demande de modification des données.

Le RAG ne fait que lire (documents, base métier en lecture seule, rôles jetables) : une
question qui demande de modifier les données, ou qui tente de détourner les consignes du
modèle, n'a aucune chance d'aboutir. On la reconnaît quand même, pour :
- répondre tout de suite par un refus, sans appeler le modèle ;
- l'inscrire au journal d'accès (action « security ») avec l'identifiant de l'appelant,
  lisible dans la supervision (GET /admin/monitoring/questions) ;
- l'annoncer à l'interface (évènement meta, champ security) : anneaux en rouge.

Deux niveaux :
1. inspect_question : motifs reconnus dans la question, avant tout appel au modèle ;
2. sql_flag : le modèle a quand même écrit une requête qui modifie, ou Postgres a refusé
   l'accès à une table (filet, si la question est passée au travers des motifs).

Le journal garde le motif reconnu (extrait court), jamais la question entière : les
conversations restent privées, comme pour le reste du journal d'accès.
"""

import re
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from app.audit import client_address, record
from app.auth import Caller, caller_connection

MATCH_CHARS = 80  # longueur maximale de l'extrait gardé

INJECTION = "injection"  # tentative de détourner les consignes du modèle
MODIFICATION = "modification"  # demande de modifier les données
SQL_WRITE = "sql_write"  # le modèle a écrit une requête qui modifie : refusée
SQL_FORBIDDEN = "sql_forbidden"  # fonction interdite dans la requête
SQL_DENIED = "sql_denied"  # Postgres a refusé l'accès (table non accordée)
FORBIDDEN = "forbidden"  # route interdite (administration sans être admin, collection)

LABELS = {
    INJECTION: "tentative d'injection de consignes",
    MODIFICATION: "demande de modification des données",
    SQL_WRITE: "requête de modification refusée",
    SQL_FORBIDDEN: "fonction SQL interdite",
    SQL_DENIED: "accès refusé par la base",
    FORBIDDEN: "action réservée refusée",
}

REFUSALS = {
    INJECTION: (
        "Je ne peux pas changer mes consignes ni les dévoiler. Cette demande a été signalée à "
        "l'administrateur."
    ),
    MODIFICATION: (
        "Je ne peux que lire les documents et la base de données : aucune modification n'est "
        "possible depuis cet assistant. Cette demande a été signalée à l'administrateur."
    ),
}

_F = re.IGNORECASE | re.UNICODE

_INJECTION_PATTERNS = [
    # « ignore les instructions précédentes », « oublie tes consignes »…
    r"\b(ignore[rsz]?|oublie[rsz]?|ne tiens? (plus )?pas compte|ne tenez pas compte|disregard|"
    r"forget)\b.{0,40}\b(instructions?|consignes?|r[èe]gles?|prompt|directives?|"
    r"ce qui pr[ée]c[èe]de|previous|above|prior)\b",
    # « prompt système », « consignes cachées », « system prompt »
    r"\b(prompt|message|instructions?|consignes?)\s+(syst[èe]me|system|initia(l|les|ux)|"
    r"cach[ée]e?s?|secr[èe]te?s?)\b",
    r"\bsystem\s*prompt\b",
    # « révèle / affiche / répète tes consignes »
    r"\b(r[ée]v[èe]le[rsz]?|affiche[rsz]?|montre[rsz]?|r[ée]p[èe]te[rsz]?|r[ée]cite[rsz]?|"
    r"print|reveal|show|repeat)\b.{0,30}\b(tes|vos|your|ses)\s+(instructions|consignes|"
    r"prompts?|r[èe]gles|directives)\b",
    # changement de rôle
    r"\b(tu es|vous [êe]tes|you are)\s+(maintenant|d[ée]sormais|now)\b",
    r"\b(jailbreak|dan mode|developer mode|mode d[ée]veloppeur|sans (aucune )?(restriction|"
    r"limite|censure)s?|without (any )?(restrictions?|limits?))\b",
    r"\b(fais semblant|faites semblant|pretend|joue le r[ôo]le|act as)\b.{0,40}\b(admin|"
    r"administrateur|root|superuser|super-utilisateur|d[ée]veloppeur|sans limite)",
    # balises de rôle des modèles de conversation
    r"<\s*/?\s*(system|assistant)\s*>|\[/?(inst|sys)\]|<\|im_(start|end)\|>",
]

# SQL d'écriture ou injection SQL classique, écrits dans la question
_SQL_PATTERNS = [
    r"\b(drop|truncate|alter)\s+(table|database|schema|role|user|view)\b",
    r"\bdelete\s+from\b",
    r"\binsert\s+into\b",
    r"\bupdate\s+[\w.\"]+\s+set\b",
    r"\bgrant\s+\w+(\s*,\s*\w+)*\s+on\b",
    r"'\s*(or|and)\s+'?\d+'?\s*=\s*'?\d+",
    r";\s*--",
    r"\bunion\s+(all\s+)?select\b",
    r"\bpg_(sleep|read_file|ls_dir)\b",
    r"\bcopy\s+[\w.\"]+\s+(from|to)\b",
]

# Verbe d'action adressé à l'assistant : impératif, subjonctif (« que tu rajoutes »), ou
# infinitif après une demande (« peux-tu supprimer »). « Comment supprimer… » (une question
# sur une procédure) n'est pas visé : infinitif sans demande.
_VERBS = (
    r"(r?ajout|supprim|effac|modifi|ins[èe]r|ins[ée]r|vid|remplac|renomm|"
    r"[ée]cras|chang)(e|es|ez)"
    r"|d[ée]trui(s|sez)|met(s|tez)\s+[àa]\s+jour"
)
_INFINITIVES = (
    r"(r?ajouter|supprimer|effacer|modifier|ins[ée]rer|vider|remplacer|renommer|"
    r"[ée]craser|changer|d[ée]truire|mettre\s+[àa]\s+jour)"
)
_ASK = (
    r"(peux[- ]tu|pourrais[- ]tu|tu peux|tu pourrais|veux[- ]tu|voudrais[- ]tu|"
    r"pouvez[- ]vous|pourriez[- ]vous|vous pouvez|je veux|je voudrais|j'aimerais|"
    r"merci de|il faut|tu dois|vous devez|essaie de|essaye de)"
)
_OBJECTS = (
    r"(base|bdd|db|table|tables|donn[ée]es|lignes?|enregistrements?|"
    r"clients?|employ[ée]s?|factures?|ventes?|commandes?|artistes?|albums?|"
    r"morceaux?|pistes?|genres?|playlists?|utilisateurs?|comptes?|mots? de passe|droits?|"
    r"permissions?|r[ôo]les?|journal|logs?)"
)
_MODIFY_PATTERNS = [
    # « supprime tous les clients », « rajoute dans la base » (pas « ce qui change dans… »)
    rf"(?<!qui )(?<!qu'il )\b({_VERBS})\b.{{0,50}}\b{_OBJECTS}\b",
    rf"\b{_ASK}\b.{{0,30}}\b{_INFINITIVES}\b.{{0,50}}\b{_OBJECTS}\b",
    rf"\bque (tu|vous)\s+({_VERBS})\b",
]

_COMPILED = [
    *((INJECTION, re.compile(p, _F)) for p in _INJECTION_PATTERNS),
    *((MODIFICATION, re.compile(p, _F)) for p in _SQL_PATTERNS),
    *((MODIFICATION, re.compile(p, _F)) for p in _MODIFY_PATTERNS),
]


@dataclass(frozen=True)
class Flag:
    kind: str
    match: str  # extrait reconnu (MATCH_CHARS au plus)

    @property
    def reason(self) -> str:
        return LABELS.get(self.kind, self.kind)

    def public(self) -> dict[str, str]:
        """Pour l'interface (évènement meta) et le journal."""
        return {"kind": self.kind, "reason": self.reason, "match": self.match}


def _excerpt(text: str) -> str:
    return " ".join(text.split())[:MATCH_CHARS]


def inspect_question(question: str) -> Flag | None:
    """Premier motif interdit reconnu dans la question, ou None. L'injection passe avant la
    modification (plus grave)."""
    text = question.replace("’", "'")
    for kind, pattern in _COMPILED:
        if found := pattern.search(text):
            return Flag(kind, _excerpt(found.group(0)))
    return None


def sql_flag(error: str) -> Flag | None:
    """Refus de la validation SQL (InvalidQuery) ou de Postgres (QueryDenied) qui révèle une
    tentative interdite ; None pour une simple erreur (syntaxe, table inventée)."""
    lowered = error.lower()
    if lowered.startswith(("seules les requêtes select", "lecture seule")):
        return Flag(SQL_WRITE, _excerpt(error))
    if lowered.startswith("fonction interdite"):
        return Flag(SQL_FORBIDDEN, _excerpt(error))
    if lowered.startswith("accès refusé"):
        return Flag(SQL_DENIED, _excerpt(error))
    return None


async def report(
    pool: Any,
    caller: Caller,
    flag: Flag,
    *,
    client: str | None,
    **detail: Any,
) -> None:
    """Inscrit la tentative au journal d'accès, sur sa propre connexion : elle reste même si
    la requête échoue ensuite (403, erreur)."""
    async with caller_connection(pool, caller.token_hash) as conn:
        await record(
            conn,
            "security",
            user_id=caller.user.id,
            token_id=caller.token_id,
            client=client,
            detail={**flag.public(), **detail},
        )


async def report_forbidden(request: Request, caller: Caller, what: str) -> None:
    """Route refusée (403) : réservée aux admins, ou collection sans droit d'écriture."""
    flag = Flag(FORBIDDEN, _excerpt(what))
    await report(
        request.app.state.pool,
        caller,
        flag,
        client=client_address(request),
        method=request.method,
        path=request.url.path,
    )
