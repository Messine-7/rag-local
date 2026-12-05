"""Couche sémantique de la base métier (phase 8.5) : routes /admin/semantic, prompt du SQL
et de l'aiguillage.

Base métier de test : celle de test_metier.py (produit, accordée à bob ; salaire, non).
"""

from app.routing import build_route_messages
from app.semantic import Entry, Layer, semantic_text, vocabulary_text
from test_metier import metier  # noqa: F401  (fixture)
from test_text_to_sql import BEST, ask_sql, fake_llm, world  # noqa: F401  (fixtures)

# --- Sans API -----------------------------------------------------------------------------


def _layer() -> Layer:
    return Layer(
        entries=[
            Entry(1, "synonym", "article", "un produit (table produit)", ["produit"]),
            Entry(2, "metric", "masse salariale", "sum(salaire.montant)", ["salaire"]),
            Entry(3, "rule", "l'année dernière", "l'année civile précédente", []),
        ]
    )


def test_entries_citing_a_forbidden_table_are_never_shown():
    text = semantic_text(_layer(), ["produit"])
    assert "article : un produit" in text and "(tables : produit)" in text
    assert "l'année dernière" in text  # sans table : pour tous
    assert "masse salariale" not in text and "salaire" not in text
    assert text.index("Synonymes") < text.index("Règles")
    assert "masse salariale" in semantic_text(_layer(), ["produit", "salaire"])


def test_vocabulary_for_the_router():
    vocabulary = vocabulary_text(_layer(), ["produit"])
    assert vocabulary == "- article : un produit (table produit)"
    messages = build_route_messages(
        "Quel article coûte le plus ?", [("rh", [])], [], [], vocabulary
    )
    assert "Vocabulaire de la base" in messages[0]["content"]


# --- Avec l'API ---------------------------------------------------------------------------


def test_admin_manages_the_layer_and_the_model_sees_it(anon_client, world, fake_llm, sql):  # noqa: F811
    c, admin = anon_client, world["admin"]
    layer = c.get("/admin/semantic", headers=admin)
    assert layer.status_code == 200, layer.text
    tables = {t["name"]: t for t in layer.json()["tables"]}
    assert {"produit", "salaire"} <= set(tables)
    assert any(col["name"] == "prix" for col in tables["produit"]["columns"])

    # Description d'une colonne, puis entrées
    changed = c.put(
        "/admin/semantic/descriptions",
        json={"table": "produit", "column": "prix", "description": "prix de vente TTC en euros"},
        headers=admin,
    )
    assert changed.status_code == 200, changed.text
    prix = next(
        col
        for t in changed.json()["tables"]
        if t["name"] == "produit"
        for col in t["columns"]
        if col["name"] == "prix"
    )
    assert prix["description"] == "prix de vente TTC en euros"
    synonym = c.post(
        "/admin/semantic/entries",
        json={
            "kind": "synonym",
            "term": "article",
            "definition": "un produit",
            "tables": ["produit"],
        },
        headers=admin,
    )
    assert synonym.status_code == 201, synonym.text
    secret = c.post(
        "/admin/semantic/entries",
        json={
            "kind": "metric",
            "term": "masse salariale",
            "definition": "sum(montant)",
            "tables": ["salaire"],
        },
        headers=admin,
    )
    assert secret.status_code == 201

    # bob (produit seulement) : description et synonyme, rien sur salaire
    fake_llm.sql = [f"```sql\n{BEST}\n```"]
    assert ask_sql(anon_client, world["bob"], "Quel article est le plus cher ?").status_code == 200
    system = fake_llm.generations[0][0]["content"]
    assert "prix numeric(10,2) NOT NULL — prix de vente TTC en euros" in system
    assert "Couche sémantique" in system and "article : un produit" in system
    assert "masse salariale" not in system

    preview = c.get("/admin/semantic/preview", headers=admin).json()
    assert "masse salariale" in preview["semantic"] and "Table salaire" in preview["schema"]

    # Modification, suppression, retour à la description d'origine
    entry_id = synonym.json()["id"]
    updated = c.put(
        f"/admin/semantic/entries/{entry_id}",
        json={
            "kind": "synonym",
            "term": "référence",
            "definition": "un produit",
            "tables": ["produit"],
        },
        headers=admin,
    )
    assert updated.json()["term"] == "référence"
    assert c.delete(f"/admin/semantic/entries/{entry_id}", headers=admin).status_code == 204
    assert c.delete(f"/admin/semantic/entries/{entry_id}", headers=admin).status_code == 404
    reset = c.put(
        "/admin/semantic/descriptions",
        json={"table": "produit", "column": "prix", "description": ""},
        headers=admin,
    ).json()
    prix = next(
        col
        for t in reset["tables"]
        if t["name"] == "produit"
        for col in t["columns"]
        if col["name"] == "prix"
    )
    assert prix["description"] == prix["original"]

    # Tout est au journal d'accès
    ops = [
        r[0]
        for r in sql(
            "SELECT detail->>'op' FROM access_log WHERE action = 'admin'"
            " AND detail->>'op' LIKE 'semantic%%' ORDER BY id"
        )
    ]
    assert ops == [
        "semantic_description",
        "semantic_entry_create",
        "semantic_entry_create",
        "semantic_entry_update",
        "semantic_entry_delete",
        "semantic_description",
    ]


def test_unknown_table_or_column_refused(anon_client, world):  # noqa: F811
    c, admin = anon_client, world["admin"]
    bad = c.post(
        "/admin/semantic/entries",
        json={"kind": "join", "term": "x", "definition": "y", "tables": ["inexistante"]},
        headers=admin,
    )
    assert bad.status_code == 400
    assert (
        c.put(
            "/admin/semantic/descriptions",
            json={"table": "produit", "column": "inexistante", "description": "z"},
            headers=admin,
        ).status_code
        == 404
    )


def test_reserved_to_admins(anon_client, world, db_url):  # noqa: F811
    assert anon_client.get("/admin/semantic", headers=world["bob"]).status_code == 403
    entry = {"kind": "rule", "term": "x", "definition": "y", "tables": []}
    assert (
        anon_client.post("/admin/semantic/entries", json=entry, headers=world["bob"]).status_code
        == 403
    )
