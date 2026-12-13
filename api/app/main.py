import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import AsyncConnectionPool

from app.auth import admin_user, current_user
from app.config import Settings, get_settings
from app.db import check_api_connection, migrate, set_api_password
from app.llm_queue import LLMQueue
from app.metier import set_query_password
from app.observability import AskStats
from app.routes_admin import router as admin_router
from app.routes_archivizai import router as archivizai_router
from app.routes_ask import router as ask_router
from app.routes_auth import router as auth_router
from app.routes_documents import collections_router
from app.routes_documents import router as documents_router
from app.routes_llm import router as llm_router
from app.routes_quality import admin_router as quality_admin_router
from app.routes_quality import router as quality_router
from app.routes_semantic import router as semantic_router
from app.routes_voice import router as voice_router
from app.warmup import WARMUP

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Au démarrage : migrations (en propriétaire), puis pool de connexions sous le rôle
    rag_api, soumis à la Row-Level Security. Sans base, l'API ne démarre pas."""
    settings = get_settings()
    for name, value in (
        ("DATABASE_URL", settings.database_url),
        ("API_DATABASE_URL", settings.api_database_url),
        ("API_DB_PASSWORD", settings.api_db_password),
    ):
        if not value:
            raise RuntimeError(f"{name} manquant")
    async with await psycopg.AsyncConnection.connect(settings.database_url) as owner:
        await migrate(owner)
        await set_api_password(owner, settings.api_db_password)
        if settings.metier_db_password:  # base métier (phase 6) : facultative
            await set_query_password(owner, settings.metier_db_password)
        await owner.commit()

    pool = AsyncConnectionPool(settings.api_database_url, min_size=1, max_size=10, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        async with pool.connection() as conn:
            await check_api_connection(conn)
        app.state.pool = pool
        # File d'attente des questions devant le serveur de modèles (phase 7.2)
        app.state.llm_queue = LLMQueue(settings.llm_max_concurrent, settings.llm_max_queue)
        # Durées des étapes des dernières questions, pour GET /admin/stats (phase 7.3)
        app.state.ask_stats = AskStats(500)
        yield
    finally:
        await pool.close()


app = FastAPI(title="RAG local", lifespan=lifespan)
app.include_router(auth_router)  # /auth/login est public, les autres routes exigent un jeton
# Tout le reste exige un utilisateur connecté ; seul /health reste public (CI, supervision)
app.include_router(llm_router, dependencies=[Depends(current_user)])
app.include_router(documents_router, dependencies=[Depends(current_user)])
app.include_router(collections_router, dependencies=[Depends(current_user)])
app.include_router(ask_router, dependencies=[Depends(current_user)])
app.include_router(voice_router, dependencies=[Depends(current_user)])
app.include_router(quality_router, dependencies=[Depends(current_user)])
app.include_router(admin_router, dependencies=[Depends(admin_user)])
app.include_router(quality_admin_router, dependencies=[Depends(admin_user)])
app.include_router(archivizai_router, dependencies=[Depends(admin_user)])
app.include_router(semantic_router, dependencies=[Depends(admin_user)])


# Interface web (phase 8) : application React construite dans l'image (api/Dockerfile), servie
# sur /rag/ à la même adresse que l'API — le cookie de session reste sur un seul site.
WEB_DIR = Path(os.getenv("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))
if WEB_DIR.is_dir():
    app.mount("/rag", StaticFiles(directory=WEB_DIR, html=True), name="rag")


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse("/rag/")


@app.post("/warmup", status_code=202, dependencies=[Depends(current_user)])
async def warmup(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, bool]:
    """Charge en tâche de fond les modèles déchargés (réponse, embeddings, transcription),
    appelé par l'interface à son ouverture : la première question n'attend pas le
    rechargement. started : false si une passe tourne ou a tourné il y a moins d'une minute."""
    return {"started": WARMUP.start(settings)}


@app.get("/health")
async def health() -> dict[str, str]:
    """Indique que l'API répond et quelle version (commit) est déployée."""
    return {"status": "ok", "version": os.getenv("APP_VERSION", "dev")}
