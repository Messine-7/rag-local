"""Mode vocal (phase 8.3) : transcription de la question parlée et lecture de la réponse.

Le serveur de voix parle l'interface audio d'OpenAI (/v1/audio/transcriptions et
/v1/audio/speech). Sur le PC fixe c'est speaches (faster-whisper + Piper, sur le GPU) ; un
autre serveur compatible se branche en changeant VOICE_BASE_URL, sans toucher au code.

La question transcrite passe ensuite par POST /ask comme une question écrite, avec
voice=true : la consigne ORAL_INSTRUCTION demande une réponse faite pour être écoutée.
L'interface découpe la réponse en phrases et fait lire chacune par POST /voice/speak,
après nettoyage (speakable) : sans renvois [n], sans Markdown, sans tableau.
"""

import re
from dataclasses import dataclass
from functools import lru_cache

from openai import AsyncOpenAI, OpenAIError

from app.config import Settings, get_settings

ORAL_INSTRUCTION = """La réponse sera lue à voix haute par une synthèse vocale : réponds en \
quelques phrases courtes et naturelles, comme à l'oral. Pas de tableau, pas de titre, pas de \
liste à puces, pas de Markdown ; écris les nombres simplement. Pour plusieurs éléments, \
annonce les trois ou cinq premiers dans une phrase. Garde les renvois [n] aux extraits s'il y \
en a : ils sont retirés avant la lecture."""


class VoiceError(Exception):
    """Le serveur de voix est absent, injoignable, ou a renvoyé une erreur."""


@dataclass(frozen=True)
class Speech:
    audio: bytes
    media_type: str


class VoiceClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = (
            AsyncOpenAI(
                base_url=settings.voice_base_url,
                api_key="voice",  # ignorée par speaches sans API_KEY, exigée par le client
                timeout=settings.voice_timeout_s,
                max_retries=0,
            )
            if settings.voice_base_url
            else None
        )

    def _require(self) -> AsyncOpenAI:
        if self._client is None:
            raise VoiceError("mode vocal non configuré (VOICE_BASE_URL)")
        return self._client

    async def transcribe(self, audio: bytes, filename: str, content_type: str) -> str:
        client = self._require()
        try:
            result = await client.audio.transcriptions.create(
                model=self._settings.voice_stt_model,
                file=(filename, audio, content_type),
                language=self._settings.voice_language,
                response_format="json",
            )
        except OpenAIError as exc:
            raise VoiceError(str(exc)) from exc
        return " ".join(result.text.split())

    async def speak(self, text: str) -> Speech:
        client = self._require()
        try:
            response = await client.audio.speech.create(
                model=self._settings.voice_tts_model,
                voice=self._settings.voice_tts_voice,
                input=text,
                # mp3 : lu par tous les navigateurs ; speaches 0.8 écrit le wav de Piper à une
                # mauvaise fréquence quand sample_rate n'est pas donné
                response_format="mp3",
                speed=self._settings.voice_speed,
            )
        except OpenAIError as exc:
            raise VoiceError(str(exc)) from exc
        return Speech(audio=response.content, media_type="audio/mpeg")


@lru_cache
def get_voice() -> VoiceClient:
    return VoiceClient(get_settings())


def oral(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Même prompt, consigne de réponse orale ajoutée aux consignes (message système)."""
    if not messages or messages[0]["role"] != "system":
        return [{"role": "system", "content": ORAL_INSTRUCTION}, *messages]
    first = {**messages[0], "content": f"{messages[0]['content']}\n\n{ORAL_INSTRUCTION}"}
    return [first, *messages[1:]]


_CITATIONS = re.compile(r"\s*\[\d+(?:\s*,\s*\d+)*\]")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.DOTALL)
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}")
_LINE_MARK = re.compile(r"^\s*(#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)")
_EMPHASIS = re.compile(r"(\*\*|__|\*|`|~~)")


def speakable(text: str) -> str:
    """Texte à lire : sans renvois [n], liens, code ni Markdown ; une ligne de tableau devient
    une suite de valeurs séparées par des virgules."""
    text = _CODE_BLOCK.sub(" ", text)
    text = _CITATIONS.sub("", text)
    text = _LINK.sub(r"\1", text)
    lines = []
    for line in text.splitlines():
        if _TABLE_RULE.match(line):
            continue
        if line.strip().startswith("|"):
            line = ", ".join(cell.strip() for cell in line.strip().strip("|").split("|"))
        line = _LINE_MARK.sub("", line)
        lines.append(_EMPHASIS.sub("", line).replace("_", " ").strip())
    return " ".join(" ".join(line for line in lines if line).split())
