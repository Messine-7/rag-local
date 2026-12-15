"""Préchargement des modèles à l'ouverture de l'interface (POST /warmup).

Whisper n'est pas chargé au démarrage de speaches (il le reste ensuite : WHISPER__TTL=-1), et
les modèles d'Ollama sont déchargés après OLLAMA_KEEP_ALIVE. Le chargement prend de quelques
secondes à plus d'une minute quand la mémoire de WSL est pleine (70 s le 2026-12-13, au-delà
du délai de la transcription) : l'interface le demande donc dès qu'elle s'ouvre ou revient au
premier plan, pendant que l'utilisateur lit ou formule sa question.

Chargement en tâche de fond, la route répond tout de suite. Rien n'est rechargé si le modèle
l'est déjà (GET /api/ps des deux serveurs), et une seule passe à la fois, au plus une par
minute, quel que soit le nombre d'onglets ouverts. Une panne n'est que journalisée : la
question suivante la rencontrera et la signalera comme d'habitude.
"""

import asyncio
import logging
import time
from urllib.parse import quote

import httpx

from app.config import Settings

log = logging.getLogger(__name__)

MIN_INTERVAL_S = 60.0
LOAD_TIMEOUT_S = 300.0  # un chargement lent ne doit pas être abandonné avant la fin


def _root(url: str) -> str:
    """http://voice:8000/v1 → http://voice:8000"""
    url = url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


async def _ollama(client: httpx.AsyncClient, settings: Settings) -> list[str]:
    """Charge le modèle de réponse et celui des embeddings s'ils ne le sont pas."""
    root = _root(settings.llm_base_url)
    loaded = {m.get("name") for m in (await client.get(f"{root}/api/ps")).json().get("models", [])}
    done = []
    for model, path, body in (
        # Sans prompt, /api/generate charge le modèle et rend la main ; keep_alive : celui
        # d'Ollama (OLLAMA_KEEP_ALIVE)
        (settings.llm_model, "/api/generate", {"model": settings.llm_model}),
        (settings.embed_model, "/api/embed", {"model": settings.embed_model, "input": "."}),
    ):
        if model in loaded or f"{model}:latest" in loaded:
            continue
        (await client.post(f"{root}{path}", json=body)).raise_for_status()
        done.append(model)
    return done


async def _voice(client: httpx.AsyncClient, settings: Settings) -> list[str]:
    """Charge Whisper (transcription) s'il ne l'est pas ; Piper se charge en une seconde."""
    root = _root(settings.voice_base_url)
    loaded = set((await client.get(f"{root}/api/ps")).json().get("models", []))
    model = settings.voice_stt_model
    if model in loaded:
        return []
    response = await client.post(f"{root}/api/ps/{quote(model, safe='/')}")
    if response.status_code != 409:  # 409 : chargé entre-temps
        response.raise_for_status()
    return [model]


class Warmup:
    """Une passe de préchargement à la fois, au plus une par minute."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._task: asyncio.Task[None] | None = None
        self._last = float("-inf")

    def start(self, settings: Settings) -> bool:
        """Lance une passe en tâche de fond ; False si une passe tourne ou vient de tourner."""
        now = time.monotonic()
        if (self._task and not self._task.done()) or now - self._last < MIN_INTERVAL_S:
            return False
        self._last = now
        self._task = asyncio.create_task(self.run(settings))
        return True

    async def run(self, settings: Settings) -> None:
        async with httpx.AsyncClient(timeout=LOAD_TIMEOUT_S, transport=self._transport) as client:
            steps = [("ollama", _ollama(client, settings))]
            if settings.voice_base_url:
                steps.append(("voix", _voice(client, settings)))
            results = await asyncio.gather(*(s for _, s in steps), return_exceptions=True)
        for (name, _), result in zip(steps, results, strict=True):
            if isinstance(result, BaseException):
                log.warning("préchargement %s en échec : %s", name, result or type(result).__name__)
            elif result:
                log.info("préchargement %s : %s", name, ", ".join(result))

    async def wait(self) -> None:
        """Pour les tests : attend la fin de la passe en cours."""
        if self._task:
            await self._task


WARMUP = Warmup()
