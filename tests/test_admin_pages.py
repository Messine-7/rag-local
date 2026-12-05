"""Administration depuis l'interface (phase 8.2) et trace des sauvegardes (phase 8.3).

Documents supprimés (chunks, jobs et fichier avec eux) ou relancés, collection vide supprimée,
mot de passe changé par un admin ; historique et alerte des sauvegardes.
"""

from pathlib import Path

from conftest import login_headers
from test_governance import make_pdf, setup, upload  # noqa: F401  (fixture)


def _ops(sql) -> list[str]:
    return [
        r[0] for r in sql("SELECT detail->>'op' FROM access_log WHERE action = 'admin' ORDER BY id")
    ]


def test_admin_deletes_a_document_with_its_file(anon_client, setup, sql, tmp_path):  # noqa: F811
    c, admin, doc = anon_client, setup["admin"], setup["doc_rh"]
    pdf = Path(tmp_path, f"{doc['sha256']}.pdf")
    assert pdf.exists()
    sql(
        "INSERT INTO chunks (document_id, collection_id, chunk_index, page, content, embedding,"
        " embed_model) SELECT id, collection_id, 0, 1, 'x', array_fill(0.1, ARRAY[1024])::vector,"
        " 'bge-m3' FROM documents WHERE id = %s",
        (doc["id"],),
    )

    # Un non-admin ne peut pas, même avec le droit d'écriture
    assert c.delete(f"/admin/documents/{doc['id']}", headers=setup["bob"]).status_code == 403

    assert c.delete(f"/admin/documents/{doc['id']}", headers=admin).status_code == 204
    assert sql("SELECT count(*) FROM documents WHERE id = %s", (doc["id"],)) == [(0,)]
    assert sql("SELECT count(*) FROM chunks WHERE document_id = %s", (doc["id"],)) == [(0,)]
    assert sql("SELECT count(*) FROM jobs WHERE document_id = %s", (doc["id"],)) == [(0,)]
    assert not pdf.exists()
    assert c.delete(f"/admin/documents/{doc['id']}", headers=admin).status_code == 404
    assert "document_delete" in _ops(sql)


def test_shared_file_stays_and_processing_is_refused(anon_client, setup, sql, tmp_path):  # noqa: F811
    c, admin = anon_client, setup["admin"]
    # Le même PDF dans deux collections : un seul fichier sur le disque
    pdf = make_pdf("même contenu")

    def send(collection):
        files = {"file": ("doc.pdf", pdf, "application/pdf")}
        data = {"collection": collection}
        return c.post("/documents", files=files, data=data, headers=admin).json()

    first, second = send("rh"), send("tech")
    assert first["sha256"] == second["sha256"]
    assert c.delete(f"/admin/documents/{first['id']}", headers=admin).status_code == 204
    assert Path(tmp_path, f"{first['sha256']}.pdf").exists()

    sql("UPDATE documents SET status = 'processing' WHERE id = %s", (second["id"],))
    assert c.delete(f"/admin/documents/{second['id']}", headers=admin).status_code == 409


def test_failed_document_is_retried(anon_client, setup, sql):  # noqa: F811
    c, admin, doc = anon_client, setup["admin"], setup["doc_tech"]
    assert c.post(f"/admin/documents/{doc['id']}/retry", headers=admin).status_code == 409
    sql(
        "UPDATE documents SET status = 'failed', error = 'PDF illisible' WHERE id = %s",
        (doc["id"],),
    )
    sql("UPDATE jobs SET status = 'failed' WHERE document_id = %s", (doc["id"],))
    retried = c.post(f"/admin/documents/{doc['id']}/retry", headers=admin)
    assert retried.status_code == 200, retried.text
    assert sql("SELECT status, error FROM documents WHERE id = %s", (doc["id"],)) == [
        ("pending", None)
    ]
    assert sql(
        "SELECT count(*) FROM jobs WHERE document_id = %s AND status = 'pending'", (doc["id"],)
    ) == [(1,)]
    assert c.post("/admin/documents/999/retry", headers=admin).status_code == 404


def test_only_empty_collections_are_deleted(anon_client, setup, sql):  # noqa: F811
    c, admin = anon_client, setup["admin"]
    assert c.delete(f"/admin/collections/{setup['tech']['id']}", headers=admin).status_code == 409
    empty = c.post("/admin/collections", json={"name": "vide"}, headers=admin).json()
    c.put(
        f"/admin/groups/{setup['group']['id']}/collections/{empty['id']}",
        json={"permission": "read"},
        headers=admin,
    )
    assert c.delete(f"/admin/collections/{empty['id']}", headers=admin).status_code == 204
    # Le droit du groupe est parti avec la collection
    group = c.get("/admin/groups", headers=admin).json()[0]
    assert [g["collection"] for g in group["collections"]] == ["tech"]
    assert c.delete(f"/admin/collections/{empty['id']}", headers=admin).status_code == 404


def test_admin_sets_a_password_and_closes_sessions(anon_client, setup, sql):  # noqa: F811
    c, admin = anon_client, setup["admin"]
    bob = next(u for u in c.get("/admin/users", headers=admin).json() if u["username"] == "bob")
    old = setup["bob"]
    assert c.get("/auth/me", headers=old).status_code == 200

    short = c.put(f"/admin/users/{bob['id']}/password", json={"password": "court"}, headers=admin)
    assert short.status_code == 422
    changed = c.put(
        f"/admin/users/{bob['id']}/password",
        json={"password": "nouveau-mot-de-passe"},
        headers=admin,
    )
    assert changed.status_code == 204, changed.text
    assert c.get("/auth/me", headers=old).status_code == 401  # session fermée
    assert (
        c.get("/auth/me", headers=login_headers(c, "bob", "nouveau-mot-de-passe")).status_code
        == 200
    )
    # Pas sur soi-même par cette route non plus : seulement un autre compte
    assert (
        c.put(
            f"/admin/users/{bob['id']}/password",
            json={"password": "nouveau-mot-de-passe"},
            headers=setup["bob"] | login_headers(c, "bob", "nouveau-mot-de-passe"),
        ).status_code
        == 403
    )
    assert "password_set" in _ops(sql)


def test_backups_are_listed_and_watched(anon_client, setup, sql, monkeypatch):  # noqa: F811
    from app.config import get_settings

    c, admin = anon_client, setup["admin"]
    assert c.get("/admin/backups", headers=admin).json() == []
    assert c.get("/admin/backups", headers=setup["bob"]).status_code == 403

    monkeypatch.setenv("BACKUP_MAX_AGE_HOURS", "36")
    get_settings.cache_clear()
    alerts = c.get("/admin/monitoring/system", headers=admin).json()["alerts"]
    assert any("Aucune sauvegarde réussie" in a["text"] for a in alerts)

    sql(
        "INSERT INTO backup_runs (started_at, finished_at, ok, target, detail) VALUES"
        " (now() - interval '50 hours', now() - interval '50 hours', true, 'D:/sauvegardes',"
        "  '{\"total_bytes\": 1234}'),"
        " (now() - interval '2 hours', now() - interval '2 hours', false, 'D:/sauvegardes',"
        '  \'{"error": "disque plein"}\')'
    )
    backups = c.get("/admin/backups", headers=admin).json()
    assert [b["ok"] for b in backups] == [False, True]
    snapshot = c.get("/admin/monitoring/system", headers=admin).json()
    assert snapshot["backup"]["size_bytes"] == 1234
    texts = " | ".join(a["text"] for a in snapshot["alerts"])
    assert "il y a 50 h" in texts and "disque plein" in texts
    get_settings.cache_clear()
