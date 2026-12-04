"""Mode vocal (phase 8.3) : relais vers le serveur de voix, nettoyage du texte lu, consigne
de réponse orale. Le serveur de voix est remplacé par un faux : la CI n'a ni GPU ni speaches."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.auth import User, current_user
from app.config import Settings, get_settings, load_settings
from app.main import app
from app.voice import ORAL_INSTRUCTION, Speech, VoiceClient, VoiceError, get_voice, oral, speakable

SETTINGS = Settings(
    llm_base_url="http://serveur-de-test/v1",
    llm_api_key="cle",
    llm_model="modele-a",
    llm_allowed_models=("modele-a",),
    embed_model="embed-test",
    llm_timeout_s=1.0,
    voice_base_url="http://voix-de-test/v1",
    voice_max_audio_mb=1,
)


class FakeVoice:
    def __init__(self) -> None:
        self.fail = False
        self.heard: list[tuple[bytes, str, str]] = []
        self.said: list[str] = []

    async def transcribe(self, audio, filename, content_type):
        if self.fail:
            raise VoiceError("connexion refusée")
        self.heard.append((audio, filename, content_type))
        return "Quel artiste a vendu le plus ?"

    async def speak(self, text):
        if self.fail:
            raise VoiceError("connexion refusée")
        self.said.append(text)
        return Speech(audio=b"ID3-faux-mp3", media_type="audio/mpeg")


client = TestClient(app)


@pytest.fixture
def fake_voice():
    fake = FakeVoice()
    app.dependency_overrides[get_voice] = lambda: fake
    app.dependency_overrides[get_settings] = lambda: SETTINGS
    app.dependency_overrides[current_user] = lambda: User(id=1, username="test", is_admin=False)
    yield fake
    app.dependency_overrides.clear()


def test_transcribe(fake_voice):
    files = {"file": ("question.webm", b"\x1a\x45\xdf\xa3audio", "audio/webm")}
    response = client.post("/voice/transcribe", files=files)
    assert response.status_code == 200
    assert response.json() == {"text": "Quel artiste a vendu le plus ?"}
    assert fake_voice.heard == [(b"\x1a\x45\xdf\xa3audio", "question.webm", "audio/webm")]


def test_transcribe_refuses_empty_and_too_large(fake_voice):
    empty = {"file": ("question.webm", b"", "audio/webm")}
    assert client.post("/voice/transcribe", files=empty).status_code == 400
    big = {"file": ("question.webm", b"x" * (1024 * 1024 + 1), "audio/webm")}
    assert client.post("/voice/transcribe", files=big).status_code == 413
    assert fake_voice.heard == []


def test_speak_cleans_text(fake_voice):
    response = client.post("/voice/speak", json={"text": "Le **ROI** est de 12 % [1, 3]."})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"ID3-faux-mp3"
    assert fake_voice.said == ["Le ROI est de 12 %."]


def test_speak_nothing_to_say(fake_voice):
    assert client.post("/voice/speak", json={"text": "[2]"}).status_code == 204
    assert fake_voice.said == []


def test_voice_server_down(fake_voice):
    fake_voice.fail = True
    response = client.post("/voice/speak", json={"text": "Bonjour."})
    assert response.status_code == 503
    assert "connexion refusée" in response.json()["detail"]
    files = {"file": ("q.webm", b"audio", "audio/webm")}
    assert client.post("/voice/transcribe", files=files).status_code == 503


def test_voice_requires_a_token():
    assert client.post("/voice/speak", json={"text": "Bonjour."}).status_code == 401


def test_voice_not_configured():
    voice = VoiceClient(load_settings({}))
    with pytest.raises(VoiceError, match="VOICE_BASE_URL"):
        asyncio.run(voice.speak("Bonjour."))


def test_speakable():
    text = (
        "## Résultat\n\nLes ventes **augmentent** [2] (voir [le rapport](http://x)).\n"
        "- premier point\n1. deuxième\n\n"
        "| Artiste | Pistes |\n|---|---|\n| Iron Maiden | 140 |\n\n"
        "```sql\nSELECT 1\n```\nColonne unit_price."
    )
    assert speakable(text) == (
        "Résultat Les ventes augmentent (voir le rapport). premier point deuxième "
        "Artiste, Pistes Iron Maiden, 140 Colonne unit price."
    )


def test_oral_adds_instruction_to_system_prompt():
    messages = [{"role": "system", "content": "Consignes."}, {"role": "user", "content": "Q ?"}]
    result = oral(messages)
    assert result[0]["content"] == f"Consignes.\n\n{ORAL_INSTRUCTION}"
    assert result[1] == messages[1]
    assert messages[0]["content"] == "Consignes."  # l'original n'est pas modifié


def test_voice_settings():
    settings = load_settings({})
    assert settings.voice_base_url == ""
    assert settings.voice_language == "fr"
    settings = load_settings({"VOICE_BASE_URL": "http://voice:8000/v1", "VOICE_SPEED": "1.2"})
    assert settings.voice_base_url == "http://voice:8000/v1"
    assert settings.voice_speed == 1.2
