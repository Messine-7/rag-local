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


# --- Pannes vues par la supervision -------------------------------------------------------


def test_server_failures_are_watched_until_the_next_success(fake_voice):
    from app.monitoring import alerts_for
    from app.voice import VOICE_HEALTH

    VOICE_HEALTH.failures.clear()
    files = {"file": ("q.mp4", b"audio", "audio/mp4")}

    def alerts():
        voice = {"ok": True, "failures": VOICE_HEALTH.snapshot()}
        snapshot = {
            "gpu": None,
            "host": None,
            "ollama": {"ok": True, "models": []},
            "voice": voice,
            "queue": {"waiting": 0, "max_waiting": 30},
            "database": {"ok": True, "documents": {}},
        }
        return [a for a in alerts_for(snapshot) if "mode vocal" in a["text"]]

    # Erreur du serveur (ex. Whisper qui ne se charge plus sur le GPU) : alerte critique
    fake_voice.fail = True
    assert client.post("/voice/transcribe", files=files).status_code == 503
    [alert] = alerts()
    assert alert["level"] == "critical"
    assert "transcription" in alert["text"] and "connexion refusée" in alert["text"]
    assert "il y a 1 min" in alert["text"] and "wsl --shutdown" in alert["text"]

    # Une lecture réussie n'efface pas la panne de transcription (Piper peut tourner sur CPU)
    fake_voice.fail = False
    assert client.post("/voice/speak", json={"text": "Bonjour."}).status_code == 200
    assert len(alerts()) == 1
    assert client.post("/voice/transcribe", files=files).status_code == 200
    assert alerts() == []


def test_request_errors_are_not_server_failures(fake_voice):
    from app.voice import VOICE_HEALTH

    VOICE_HEALTH.failures.clear()

    async def unreadable(audio, filename, content_type):
        raise VoiceError("audio illisible", server=False)

    fake_voice.transcribe = unreadable
    files = {"file": ("q.mp4", b"audio", "audio/mp4")}
    assert client.post("/voice/transcribe", files=files).status_code == 503
    assert VOICE_HEALTH.snapshot() == []
