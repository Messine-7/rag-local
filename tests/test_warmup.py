"""Préchargement des modèles (POST /warmup) : Ollama et speaches remplacés par un faux
serveur HTTP ; seuls les modèles absents de /api/ps sont chargés."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import warmup as warmup_module
from app.auth import User, current_user
from app.config import Settings, get_settings
from app.main import app
from app.warmup import Warmup

SETTINGS = Settings(
    llm_base_url="http://ollama:11434/v1",
    llm_api_key="cle",
    llm_model="gemma4:12b",
    llm_allowed_models=("gemma4:12b",),
    embed_model="bge-m3",
    llm_timeout_s=1.0,
    voice_base_url="http://voice:8000/v1",
)


class FakeServers:
    def __init__(self, ollama: list[str], voice: list[str]) -> None:
        self.ollama = ollama
        self.voice = voice
        self.calls: list[str] = []
        self.voice_down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.calls.append(f"{request.method} {url.host}{url.path}")
        if url.host == "voice" and self.voice_down:
            raise httpx.ConnectError("connexion refusée")
        if url.path == "/api/ps" and url.host == "ollama":
            return httpx.Response(200, json={"models": [{"name": n} for n in self.ollama]})
        if url.path == "/api/ps":
            return httpx.Response(200, json={"models": self.voice})
        if url.path in ("/api/generate", "/api/embed"):
            self.ollama.append(json.loads(request.content)["model"])
            return httpx.Response(200, json={"done": True})
        if url.path.startswith("/api/ps/"):
            self.voice.append(url.path.removeprefix("/api/ps/"))
            return httpx.Response(201)
        return httpx.Response(404)


def run(servers: FakeServers) -> Warmup:
    warm = Warmup(httpx.MockTransport(servers.handler))
    asyncio.run(warm.run(SETTINGS))
    return warm


def test_loads_only_missing_models():
    servers = FakeServers(ollama=["bge-m3:latest"], voice=[])
    run(servers)
    assert "POST ollama/api/generate" in servers.calls
    assert "POST ollama/api/embed" not in servers.calls  # déjà chargé (nom en :latest)
    assert "POST voice/api/ps/Systran/faster-whisper-large-v3" in servers.calls
    assert servers.ollama == ["bge-m3:latest", "gemma4:12b"]


def test_nothing_to_do_when_everything_is_loaded():
    servers = FakeServers(ollama=["gemma4:12b", "bge-m3:latest"], voice=[SETTINGS.voice_stt_model])
    run(servers)
    assert all(c.startswith("GET") for c in servers.calls)


def test_voice_failure_does_not_stop_ollama(caplog):
    servers = FakeServers(ollama=[], voice=[])
    servers.voice_down = True
    with caplog.at_level("WARNING"):
        run(servers)
    assert servers.ollama == ["gemma4:12b", "bge-m3"]
    assert "préchargement voix en échec" in caplog.text


@pytest.fixture
def signed_in():
    app.dependency_overrides[get_settings] = lambda: SETTINGS
    app.dependency_overrides[current_user] = lambda: User(id=1, username="test", is_admin=False)
    yield
    app.dependency_overrides.clear()


def test_route_starts_one_pass_per_minute(signed_in, monkeypatch):
    servers = FakeServers(ollama=[], voice=[])
    warm = Warmup(httpx.MockTransport(servers.handler))
    monkeypatch.setattr(warmup_module, "WARMUP", warm)
    monkeypatch.setattr("app.main.WARMUP", warm)
    client = TestClient(app)
    first = client.post("/warmup")
    second = client.post("/warmup")
    assert first.status_code == 202
    assert first.json() == {"started": True}
    assert second.json() == {"started": False}


def test_route_requires_login():
    assert TestClient(app).post("/warmup").status_code == 401
