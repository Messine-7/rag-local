"""Images de l'application Archivizai (app.archivizai), affichées sous les réponses.

GET /admin/archivizai/image?path=generated/….jpg     une image, admins seulement

La base ne contient que des chemins ; les fichiers sont lus à l'adresse ARCHIVIZAI_MEDIA_URL.
L'API sert d'intermédiaire : l'adresse n'est jamais donnée au navigateur, et seuls les
chemins d'images attendus sont acceptés (archivizai.is_image), pas une adresse quelconque.

Depuis décembre 2026, Archivizai ne sert ses médias qu'à leur propriétaire, à un compte
d'équipe ou par lien signé, et répond 404 à tous les autres. L'API se connecte donc avec un
compte d'équipe dédié (ARCHIVIZAI_MEDIA_EMAIL, ARCHIVIZAI_MEDIA_PASSWORD : is_staff, aucune
permission) et envoie son jeton d'accès (JWT, quelques minutes) ; il est redemandé avant son
expiration, ou après un 404 si le jeton n'est pas tout neuf (révoqué, horloge décalée).
"""

import asyncio
import base64
import json
import time
from typing import Annotated
from urllib.parse import urlsplit

import httpx  # dépendance d'openai, déjà dans l'image
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app import archivizai
from app.config import Settings, get_settings

router = APIRouter(prefix="/admin/archivizai", tags=["archivizai"])

MAX_BYTES = 25 * 1024 * 1024
TIMEOUT_S = 20.0


LOGIN_PATH = "/dj-rest-auth/login/"
TOKEN_COOKIE = "archivizai-auth"
RENEW_MARGIN_S = 30.0  # jeton redemandé 30 s avant son expiration
FRESH_S = 60.0  # 404 avec un jeton de moins d'une minute : l'image manque vraiment


def media_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)


def _expiry(token: str) -> float:
    """Échéance (exp) lue dans le JWT, sans le vérifier : Archivizai le vérifiera ; à défaut,
    cinq minutes (durée par défaut de simplejwt)."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        return time.time() + 300


class MediaLogin:
    """Jeton d'accès du compte d'équipe, partagé par les requêtes d'images."""

    def __init__(self) -> None:
        self.token = ""
        self.expires_at = 0.0
        self.issued_at = 0.0
        self._lock = asyncio.Lock()

    def reset(self) -> None:
        self.token, self.expires_at, self.issued_at = "", 0.0, 0.0

    async def get(
        self, client: httpx.AsyncClient, settings: Settings, *, renew: bool = False
    ) -> str:
        """Jeton valide ; vide si aucun compte n'est configuré."""
        if not (settings.archivizai_media_email and settings.archivizai_media_password):
            return ""
        async with self._lock:
            if renew or not self.token or time.time() > self.expires_at - RENEW_MARGIN_S:
                await self._login(client, settings)
            return self.token

    async def _login(self, client: httpx.AsyncClient, settings: Settings) -> None:
        url = urlsplit(settings.archivizai_media_url)
        response = await client.post(
            f"{url.scheme}://{url.netloc}{LOGIN_PATH}",
            json={
                "email": settings.archivizai_media_email,
                "password": settings.archivizai_media_password,
            },
        )
        token = ""
        if response.status_code == 200:
            body = response.json() if "json" in response.headers.get("content-type", "") else {}
            token = body.get("access") or response.cookies.get(TOKEN_COOKIE) or ""
        if not token:
            self.reset()
            raise HTTPException(status_code=502, detail="connexion à Archivizai refusée")
        self.token, self.expires_at, self.issued_at = token, _expiry(token), time.time()


MEDIA_LOGIN = MediaLogin()


@router.get("/image", response_class=Response)
async def image(
    path: Annotated[str, Query(max_length=200)],
    settings: Annotated[Settings, Depends(get_settings)],
    client: Annotated[httpx.AsyncClient, Depends(media_client)],
) -> Response:
    """Une image d'Archivizai, d'après son chemin en base (ex. generated/generated_1.jpg)."""
    if not archivizai.is_image(path):
        raise HTTPException(status_code=400, detail="chemin d'image invalide")
    if not settings.archivizai_media_url:
        raise HTTPException(status_code=503, detail="images non configurées (ARCHIVIZAI_MEDIA_URL)")
    url = f"{settings.archivizai_media_url.rstrip('/')}/{path}"
    data = bytearray()
    try:
        async with client:
            token = await MEDIA_LOGIN.get(client, settings)
            response = await _fetch(client, url, token, data)
            if (
                response.status_code == 404
                and token
                and time.time() - MEDIA_LOGIN.issued_at > FRESH_S
            ):
                token = await MEDIA_LOGIN.get(client, settings, renew=True)
                response = await _fetch(client, url, token, data)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Archivizai injoignable") from exc
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="image introuvable")
    media_type = response.headers.get("content-type", "").partition(";")[0]
    if response.status_code != 200 or media_type not in archivizai.IMAGE_TYPES:
        raise HTTPException(status_code=502, detail="réponse inattendue d'Archivizai")
    return Response(
        content=bytes(data),
        media_type=media_type,
        # private : gardée par le navigateur de l'admin, jamais par un proxy partagé
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )


async def _fetch(
    client: httpx.AsyncClient, url: str, token: str, data: bytearray
) -> httpx.Response:
    """Lit l'image dans data (vidé d'abord) si la réponse en est une ; rend la réponse."""
    data.clear()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with client.stream("GET", url, headers=headers) as response:
        media_type = response.headers.get("content-type", "").partition(";")[0]
        if response.status_code == 200 and media_type in archivizai.IMAGE_TYPES:
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise HTTPException(status_code=502, detail="image trop lourde")
    return response
