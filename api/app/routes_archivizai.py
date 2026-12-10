"""Images de l'application Archivizai (app.archivizai), affichées sous les réponses.

GET /admin/archivizai/image?path=generated/….jpg     une image, admins seulement

La base ne contient que des chemins ; les fichiers sont lus à l'adresse ARCHIVIZAI_MEDIA_URL.
L'API sert d'intermédiaire : l'adresse n'est jamais donnée au navigateur, et seuls les
chemins d'images attendus sont acceptés (archivizai.is_image), pas une adresse quelconque.
"""

from typing import Annotated

import httpx  # dépendance d'openai, déjà dans l'image
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app import archivizai
from app.config import Settings, get_settings

router = APIRouter(prefix="/admin/archivizai", tags=["archivizai"])

MAX_BYTES = 25 * 1024 * 1024
TIMEOUT_S = 20.0


def media_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)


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
        async with client, client.stream("GET", url) as response:
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="image introuvable")
            media_type = response.headers.get("content-type", "").partition(";")[0]
            if response.status_code != 200 or media_type not in archivizai.IMAGE_TYPES:
                raise HTTPException(status_code=502, detail="réponse inattendue d'Archivizai")
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise HTTPException(status_code=502, detail="image trop lourde")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Archivizai injoignable") from exc
    return Response(
        content=bytes(data),
        media_type=media_type,
        # private : gardée par le navigateur de l'admin, jamais par un proxy partagé
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
