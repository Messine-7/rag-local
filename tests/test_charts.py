"""Graphiques des réponses de la base métier : type demandé dans la question, graphique
calculé à partir du résultat SQL (app.charts), rangé avec la réponse."""

import pytest

from app.charts import OTHERS, build_chart, chart_request
from test_metier import metier  # noqa: F401  (fixture)
from test_text_to_sql import ask_sql, fake_llm, world  # noqa: F401  (fixtures)


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("Répartition des ventes par pays en camembert", "pie"),
        ("Fais-moi un pie chart des genres", "pie"),
        ("Un graphique en secteurs des clients par pays", "pie"),
        ("Trace la courbe du chiffre d'affaires par mois", "line"),
        ("Le CA par année, en line chart", "line"),
        ("Un histogramme des pistes par genre", "bar"),
        ("Les ventes par pays en barres", "bar"),
        ("Fais un graphique des ventes par année", "auto"),
        ("Visualise le nombre de clients par pays", "auto"),
        ("Quel est le produit le plus cher ?", None),
        ("Quelles ventes par secteur ?", None),
        ("Combien de pistes dans le plan de tracé ?", None),
        ("Les traces des ventes de 2024", None),
    ],
)
def test_chart_request(question, kind):
    assert chart_request(question) == kind


def test_bar_chart_from_rows():
    chart = build_chart("bar", ["pays", "ventes"], [["France", 12.5], ["Brésil", 30]])
    assert chart == {
        "kind": "bar",
        "label": "pays",
        "labels": ["France", "Brésil"],
        "series": [{"name": "ventes", "values": [12.5, 30]}],
        "note": None,
    }


def test_auto_picks_a_line_for_periods_in_order():
    rows = [["2024-03", 5], ["2024-01", 3], ["2024-02", 4]]
    chart = build_chart("auto", ["mois", "total"], rows)
    assert chart["kind"] == "line"
    assert chart["labels"] == ["2024-01", "2024-02", "2024-03"]
    assert chart["series"][0]["values"] == [3, 4, 5]
    # Des années en nombre : étiquettes, pas une série
    years = build_chart("auto", ["annee", "ca", "factures"], [[2021, 10, 2], [2022, 12, 3]])
    assert years["kind"] == "line" and years["labels"] == ["2021", "2022"]
    assert [s["name"] for s in years["series"]] == ["ca", "factures"]
    assert build_chart("auto", ["genre", "pistes"], [["Rock", 3], ["Jazz", 2]])["kind"] == "bar"


def test_pie_folds_small_slices_into_others():
    rows = [[f"pays {i}", i] for i in range(1, 10)]  # 9 parts
    chart = build_chart("pie", ["pays", "clients", "ca"], [r + [r[1] * 2] for r in rows])
    assert chart["labels"] == ["pays 9", "pays 8", "pays 7", "pays 6", "pays 5", OTHERS]
    assert chart["series"] == [{"name": "clients", "values": [9, 8, 7, 6, 5, 10]}]
    assert "4 plus petites parts" in chart["note"]


@pytest.mark.parametrize(
    ("kind", "columns", "rows", "reason"),
    [
        ("pie", ["pays", "solde"], [["A", 3], ["B", -1]], "négatives"),
        ("pie", ["pays", "n"], [["A", 3]], "deux parts"),
        ("line", ["mois", "n"], [["2024-01", 3]], "deux points"),
        ("bar", ["nom", "pays"], [["A", "FR"]], "aucune colonne de nombres"),
        ("bar", ["n"], [[1]], "colonne d'étiquettes"),
    ],
)
def test_charts_that_cannot_be_built(kind, columns, rows, reason):
    chart = build_chart(kind, columns, rows)
    assert chart["kind"] == kind and reason in chart["error"]


def test_bars_are_capped():
    chart = build_chart("bar", ["n", "v"], [[f"x{i}", i] for i in range(40)])
    assert len(chart["labels"]) == 30 and "30 premières" in chart["note"]


def test_answer_carries_the_chart(anon_client, world, fake_llm):  # noqa: F811
    fake_llm.sql = ["SELECT nom, prix FROM produit ORDER BY prix DESC"]
    response = ask_sql(anon_client, world["bob"], "Le prix des produits en camembert")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sql"]["chart"] == {
        "kind": "pie",
        "label": "nom",
        "labels": ["Batterie", "Guitare", "Micro"],
        "series": [{"name": "prix", "values": [899, 499, 99.9]}],
        "note": None,
    }
    # La requête est demandée sous la bonne forme, la réponse sait que le graphique est montré
    assert "camembert" in fake_llm.generations[0][0]["content"]
    assert "affiché sous ta réponse" in fake_llm.answers[0][0]["content"]
    # Gardé avec la conversation
    detail = anon_client.get(
        f"/conversations/{body['conversation_id']}", headers=world["bob"]
    ).json()
    assert detail["history"][1]["sql"]["chart"]["kind"] == "pie"


def test_answer_says_when_the_chart_is_impossible(anon_client, world, fake_llm):  # noqa: F811
    fake_llm.sql = ["SELECT nom, nom AS libelle FROM produit ORDER BY nom"]
    body = ask_sql(anon_client, world["bob"], "Les produits en courbe").json()
    assert "aucune colonne de nombres" in body["sql"]["chart"]["error"]
    assert "n'a pas pu être construit" in fake_llm.answers[0][0]["content"]
