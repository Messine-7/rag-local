"""Graphiques des réponses de la base métier : camembert, courbe ou barres, demandés dans la
question (« … en camembert », « trace la courbe de … », « un graphique des ventes par pays »).

Le graphique est calculé ici, à partir des lignes renvoyées par la requête SQL, jamais par le
LLM : il ne peut donc pas montrer un chiffre absent du résultat. Il est rangé avec le résultat
(sql["chart"], colonne messages.sql) et dessiné par l'interface sous la réponse.
"""

import re
import unicodedata
from typing import Any, Literal

Kind = Literal["pie", "line", "bar"]
Request = Literal["pie", "line", "bar", "auto"]

KIND_LABEL: dict[str, str] = {"pie": "camembert", "line": "courbe", "bar": "barres"}

MAX_SERIES = 3  # au-delà, plus lisible en tableau
MAX_SLICES = 6  # camembert : les plus petites parts vont dans « Autres »
MAX_BARS = 30
MAX_POINTS = 500
OTHERS = "Autres"

# Sur la question sans accents, en minuscules. Du plus précis au plus général.
_PATTERNS: list[tuple[Request, re.Pattern[str]]] = [
    (
        "pie",
        re.compile(
            r"\b(camemberts?|pie\s*charts?|pie|donuts?|anneau|(graphique|diagramme)s?\s+"
            r"(circulaires?|en\s+secteurs?|a\s+secteurs?)|en\s+secteurs?)\b"
        ),
    ),
    (
        "line",
        re.compile(
            r"\b(courbes?|line\s*charts?|(graphique|graphe)s?\s+(lineaires?|en\s+lignes?))\b"
        ),
    ),
    (
        "bar",
        re.compile(
            r"\b(histogrammes?|bar\s*charts?|en\s+barres?|en\s+batons?|(graphique|diagramme)s?"
            r"\s+(a|en)\s+(barres?|batons?|colonnes?))\b"
        ),
    ),
    (
        "auto",
        re.compile(
            r"\b(graph(e|ique)?s?|diagrammes?|charts?|visualis\w*|dessine\w*"
            r"|trace[rz]?(?=\s*-?\s*(moi|nous|la|le|les|un|une|l')\b))"
        ),
    ),
]

_TIME_COLUMN = re.compile(
    r"(?<![a-z])(annees?|ans?|mois|dates?|jours?|semaines?|trimestres?|periodes?|years?|months?"
    r"|days?|weeks?|quarters?)(?![a-z])"
)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?([T ].*)?$")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def chart_request(question: str) -> Request | None:
    """Type de graphique demandé dans la question ; « auto » : le type est choisi d'après le
    résultat ; None : pas de graphique demandé."""
    plain = _plain(question)
    for kind, pattern in _PATTERNS:
        if pattern.search(plain):
            return kind
    return None


def sql_hint(request: Request) -> str:
    """Consigne pour la requête : la forme du résultat qui donne un graphique lisible."""
    hint = (
        "L'utilisateur veut un graphique de ce résultat : la première colonne donne les "
        "étiquettes (catégorie ou période), les suivantes des nombres (une à trois colonnes)."
        " S'il demande des éléments par catégorie sans donner de calcul (« les images par "
        "utilisateur », « les noms d'utilisateurs et leurs images »), compte-les avec count(*)."
    )
    if request == "pie":
        hint += (
            " C'est un camembert : une seule colonne de nombres positifs (des parts d'un "
            "total), triée par valeur décroissante."
        )
    elif request == "line":
        hint += (
            " C'est une courbe : une ligne par période (année, mois…), triée dans l'ordre "
            "chronologique ; étiquette de période triable (par exemple 2024-03)."
        )
    elif request == "bar":
        hint += f" Ce sont des barres : {MAX_BARS} catégories au plus, triées de façon utile."
    else:
        hint += (
            " Pour une évolution dans le temps, une ligne par période triée dans l'ordre "
            f"chronologique ; sinon {MAX_BARS} catégories au plus."
        )
    return hint


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _numeric(rows: list[list[Any]], j: int) -> bool:
    values = [row[j] for row in rows if row[j] is not None]
    return bool(values) and all(_is_number(v) for v in values)


def _temporal(name: str, labels: list[Any]) -> bool:
    if _TIME_COLUMN.search(_plain(name)):
        return True
    present = [v for v in labels if v is not None]
    if not present:
        return False
    if all(isinstance(v, str) and _ISO_DATE.match(v) for v in present):
        return True
    return all(
        isinstance(v, int) and not isinstance(v, bool) and 1900 <= v <= 2100 for v in present
    )


def _label(value: Any) -> str:
    return "(vide)" if value is None else str(value)


def build_chart(request: Request, columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    """Graphique du résultat : {kind, label, labels, series[{name, values}], note} ; ou
    {kind, error} si le résultat ne s'y prête pas (l'erreur est dite à l'utilisateur)."""
    requested = "bar" if request == "auto" else request

    def refuse(reason: str) -> dict[str, Any]:
        return {"kind": requested, "error": reason}

    if not rows or len(columns) < 2:
        return refuse("il faut une colonne d'étiquettes et au moins une colonne de nombres")
    numeric = [j for j in range(len(columns)) if _numeric(rows, j)]
    text = [j for j in range(len(columns)) if j not in numeric]
    # Étiquettes : la première colonne non numérique ; sinon la première (années, numéros…)
    label_j = text[0] if text else 0
    value_js = [j for j in numeric if j != label_j]
    if not value_js:
        return refuse("le résultat n'a aucune colonne de nombres à représenter")

    labels_raw = [row[label_j] for row in rows]
    kind: Kind = requested
    if request == "auto":
        kind = "line" if _temporal(columns[label_j], labels_raw) and len(rows) >= 2 else "bar"

    note: str | None = None
    if len(value_js) > MAX_SERIES or (kind == "pie" and len(value_js) > 1):
        keep = 1 if kind == "pie" else MAX_SERIES
        value_js = value_js[:keep]
        note = (
            f"Seule la colonne « {columns[value_js[0]]} » est représentée."
            if keep == 1
            else f"Seules les {keep} premières colonnes de nombres sont représentées."
        )
    series_values = [[row[j] for row in rows] for j in value_js]
    labels = [_label(v) for v in labels_raw]

    if kind == "pie":
        values = [0 if v is None else v for v in series_values[0]]
        if any(v < 0 for v in values):
            return refuse("un camembert ne représente pas de valeurs négatives")
        if sum(values) <= 0:
            return refuse("le total des valeurs est nul")
        if len(values) < 2:
            return refuse("un camembert a besoin d'au moins deux parts")
        pairs = sorted(zip(labels, values, strict=True), key=lambda p: p[1], reverse=True)
        if len(pairs) > MAX_SLICES:
            rest = pairs[MAX_SLICES - 1 :]
            pairs = pairs[: MAX_SLICES - 1] + [(OTHERS, sum(v for _, v in rest))]
            note = f"Les {len(rest)} plus petites parts sont regroupées dans « {OTHERS} »."
        labels = [p[0] for p in pairs]
        series_values = [[p[1] for p in pairs]]
    elif kind == "line":
        if len(rows) < 2:
            return refuse("une courbe a besoin d'au moins deux points")
        if len(rows) > MAX_POINTS:
            return refuse(f"trop de points pour une courbe (plus de {MAX_POINTS})")
        # Ordre chronologique si les étiquettes sont des périodes triables et en désordre
        if _temporal(columns[label_j], labels_raw) and None not in labels_raw:
            order = sorted(range(len(rows)), key=lambda i: labels_raw[i])
            labels = [labels[i] for i in order]
            series_values = [[s[i] for i in order] for s in series_values]
    elif len(rows) > MAX_BARS:
        labels = labels[:MAX_BARS]
        series_values = [s[:MAX_BARS] for s in series_values]
        note = f"Seules les {MAX_BARS} premières lignes sont représentées."

    return {
        "kind": kind,
        "label": columns[label_j],
        "labels": labels,
        "series": [
            {"name": columns[j], "values": values}
            for j, values in zip(value_js, series_values, strict=True)
        ],
        "note": note,
    }


def answer_hint(chart: dict[str, Any]) -> str:
    """Consigne pour la réponse : le graphique est dessiné à part, sous la réponse."""
    if chart.get("error"):
        return (
            f"- L'utilisateur a demandé un graphique ({KIND_LABEL[chart['kind']]}), mais il n'a "
            f"pas pu être construit : {chart['error']}. Dis-le en une phrase, puis réponds."
        )
    return (
        f"- Un graphique ({KIND_LABEL[chart['kind']]}) construit à partir de ce résultat est "
        "affiché sous ta réponse : ne le dessine pas, ne dis pas que tu ne peux pas faire de "
        "graphique ; commente brièvement ce qu'il montre (plus grandes valeurs, tendance)."
    )
