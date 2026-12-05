"""Mode vocal (phase 8.3) : POST /voice/transcribe et POST /voice/speak.

Relais vers le serveur de voix (app.voice), qui n'est jamais exposé : mêmes droits et même
cookie que le reste de l'API. Rien n'est enregistré : la question transcrite est envoyée
ensuite à POST /ask, qui la garde dans la conversation et l'inscrit au journal d'accès.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.voice import VOICE_HEALTH, VoiceClient, VoiceError, get_voice, speakable

router = APIRouter(prefix="/voice", tags=["voix"])

Voice = Annotated[VoiceClient, Depends(get_voice)]
Config = Annotated[Settings, Depends(get_settings)]

MAX_SPEAK_CHARS = 2000  # l'interface envoie la réponse phrase par phrase


class Transcription(BaseModel):
    text: str


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_SPEAK_CHARS)


def _unavailable(exc: VoiceError, operation: str) -> HTTPException:
    if exc.server:
        VOICE_HEALTH.failed(operation, str(exc))
    return HTTPException(status_code=503, detail=f"serveur de voix indisponible : {exc}")


@router.post("/transcribe")
async def transcribe(file: UploadFile, voice: Voice, settings: Config) -> Transcription:
    """Question parlée (webm, ogg, mp4, wav…) → texte."""
    limit = settings.voice_max_audio_mb * 1024 * 1024
    audio = await file.read(limit + 1)
    if len(audio) > limit:
        detail = f"audio limité à {settings.voice_max_audio_mb} Mo"
        raise HTTPException(status_code=413, detail=detail)
    if not audio:
        raise HTTPException(status_code=400, detail="audio vide")
    try:
        text = await voice.transcribe(
            audio, file.filename or "question.webm", file.content_type or "audio/webm"
        )
    except VoiceError as exc:
        raise _unavailable(exc, "transcription") from exc
    VOICE_HEALTH.succeeded("transcription")
    return Transcription(text=text)


@router.post(
    "/speak",
    response_class=Response,
    responses={200: {"content": {"audio/mpeg": {}}}, 204: {"description": "rien à lire"}},
)
async def speak(req: SpeakRequest, voice: Voice) -> Response:
    """Texte (une phrase ou quelques-unes) → audio. Renvois [n] et Markdown retirés avant."""
    text = speakable(req.text)
    if not text:
        return Response(status_code=204)
    try:
        speech = await voice.speak(text)
    except VoiceError as exc:
        raise _unavailable(exc, "lecture") from exc
    VOICE_HEALTH.succeeded("lecture")
    return Response(content=speech.audio, media_type=speech.media_type)
