"""Images protégées d'Archivizai : l'API se connecte avec un compte d'équipe et envoie son
jeton ; le site d'Archivizai est remplacé par un faux (404 sans jeton valide, comme en vrai).
Sans base de données : la route est appelée directement."""

import asyncio
import base64
import json
import time

import httpx
import pytest
from fastapi import HTTPException

from app import routes_archivizai
from app.config import Settings
from app.routes_archivizai import MediaLogin, image

SETTINGS = Settings(
    llm_base_url="http://serveur-de-test/v1",
    llm_api_key="cle",
    llm_model="modele-a",
    llm_allowed_models=("modele-a",),
    embed_model="embed-test",
    llm_timeout_s=1.0,
    archivizai_media_url="https://archivizai.test/media",
    archivizai_media_email="rag@archivizai.test",
    archivizai_media_password="secret",
)


def jwt(exp: float) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=")
    return f"entete.{payload.decode()}.signature"


class FakeArchivizai:
    def __init__(self) -> None:
        self.valid: set[str] = set()
        self.logins = 0
        self.calls: list[str] = []
        self.refuse_login = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/dj-rest-auth/login/":
            body = json.loads(request.content)
            if self.refuse_login or body != {"email": "rag@archivizai.test", "password": "secret"}:
                return httpx.Response(400, json={"non_field_errors": ["identifiants"]})
            self.logins += 1
            token = jwt(time.time() + 300) + str(self.logins)
            self.valid = {token}
            return httpx.Response(200, json={"access": token, "refresh": ""})
        auth = request.headers.get("authorization", "")
        if auth.removeprefix("Bearer ") not in self.valid or request.url.path.endswith("/x.jpg"):
            return httpx.Response(404)  # Archivizai ne dit pas si l'image existe
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"JPEG")


@pytest.fixture
def site(monkeypatch):
    fake = FakeArchivizai()
    monkeypatch.setattr(routes_archivizai, "MEDIA_LOGIN", MediaLogin())
    return fake


def get(site: FakeArchivizai, path: str, settings: Settings = SETTINGS):
    client = httpx.AsyncClient(transport=httpx.MockTransport(site.handler))
    return asyncio.run(image(path, settings, client))


def test_signs_in_once_and_sends_the_token(site):
    assert get(site, "generated/a.jpg").body == b"JPEG"
    assert get(site, "generated/b.jpg").body == b"JPEG"
    assert site.logins == 1
    assert site.calls[0] == "POST /dj-rest-auth/login/"


def test_renews_a_revoked_token_after_a_404(site):
    get(site, "generated/a.jpg")
    site.valid = set()  # jeton révoqué côté Archivizai
    routes_archivizai.MEDIA_LOGIN.issued_at -= 120  # émis il y a deux minutes
    assert get(site, "generated/a.jpg").body == b"JPEG"
    assert site.logins == 2


def test_missing_image_with_a_fresh_token_is_a_404(site):
    with pytest.raises(HTTPException) as err:
        get(site, "generated/x.jpg")
    assert err.value.status_code == 404
    assert site.logins == 1  # pas de nouvelle connexion pour une image absente


def test_token_renewed_before_it_expires(site):
    get(site, "generated/a.jpg")
    routes_archivizai.MEDIA_LOGIN.expires_at = time.time() + 10
    get(site, "generated/a.jpg")
    assert site.logins == 2


def test_refused_login_is_a_502(site):
    site.refuse_login = True
    with pytest.raises(HTTPException) as err:
        get(site, "generated/a.jpg")
    assert err.value.status_code == 502
    assert "connexion à Archivizai refusée" in err.value.detail


def test_without_account_no_login(site):
    settings = Settings(**{**SETTINGS.__dict__, "archivizai_media_email": ""})
    with pytest.raises(HTTPException) as err:
        get(site, "generated/a.jpg", settings)
    assert err.value.status_code == 404
    assert site.logins == 0
