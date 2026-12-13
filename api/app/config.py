"""Configuration de l'API et du worker, lue dans les variables d'environnement.

Changer de modèle ou de serveur de modèles ne demande que de changer ces variables.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_allowed_models: tuple[str, ...]
    embed_model: str
    llm_timeout_s: float
    # Phase 4 : base de données et ingestion
    # Propriétaire de la base (rôle rag) : migrations, worker, app.admin. Dans l'API, sert
    # seulement au démarrage (migrations, mot de passe de rag_api).
    database_url: str = ""
    # Phase 5.2 : l'API sert les requêtes avec le rôle rag_api, soumis à la Row-Level Security
    api_database_url: str = ""
    api_db_password: str = ""
    upload_dir: str = "/data/uploads"  # volume partagé entre l'API et le worker
    max_upload_mb: int = 100
    chunk_size: int = 1500  # caractères (environ 350 à 400 tokens)
    chunk_overlap: int = 200  # caractères repris du chunk précédent
    embed_batch_size: int = 16  # textes envoyés ensemble au modèle d'embeddings
    # Taille des vecteurs : doit correspondre à la colonne chunks.embedding (bge-m3 : 1024).
    # Changer de modèle d'embeddings demande une migration et une réindexation complète.
    embed_dimensions: int = 1024
    worker_poll_s: float = 3.0  # attente entre deux regards dans la file quand elle est vide
    job_timeout_s: int = 900  # au-delà, un job « running » est considéré comme abandonné
    job_max_attempts: int = 3
    # Phase 5 : connexion
    session_ttl_hours: int = 168  # durée d'un jeton de session (7 jours)
    # Phase 8 : cookie de session de l'interface web réservé à HTTPS. false seulement pour un
    # essai en HTTP sur une autre adresse que localhost (les navigateurs l'acceptent là).
    cookie_secure: bool = True
    # Phase 5.3 : questions (POST /ask)
    ask_top_k: int = 6  # passages envoyés au modèle
    ask_candidates: int = 30  # chunks retenus par chaque recherche (sens, mots) avant fusion
    ask_history_messages: int = 6  # derniers messages de la conversation envoyés au modèle
    ask_max_tokens: int = 1024  # longueur maximale d'une réponse
    ask_temperature: float = 0.1  # faible : réponses fidèles aux extraits
    # Modèles à raisonnement (gemma4) : "none" = répondre directement ; vide = ne rien envoyer
    ask_reasoning_effort: str = "none"
    # Phase 5.4 : reformulation des questions de suivi avant la recherche
    ask_rewrite: bool = True
    # Vide : le modèle de la réponse (pas de changement de modèle dans la VRAM)
    ask_rewrite_model: str = ""
    ask_rewrite_max_tokens: int = 200
    # Phase 6.1 : base métier (Text-to-SQL), interrogée par le rôle metier_query (app.metier).
    # Vide : pas de base métier. Son nom de base sert aussi au propriétaire (app.admin).
    metier_database_url: str = ""
    metier_db_password: str = ""  # posé sur metier_query au démarrage de l'API
    # Base archivizai (app.archivizai), extérieure, admins seulement. Hôte vide : désactivée.
    archivizai_host: str = ""
    archivizai_port: int = 5432
    archivizai_db: str = "archivizai"
    archivizai_user: str = "postgres"
    archivizai_password: str = ""
    archivizai_media_url: str = ""  # adresse des images (app.routes_archivizai) ; vide : sans
    # Compte d'équipe Archivizai (is_staff, sans permission) : ses médias sont protégés
    archivizai_media_email: str = ""
    archivizai_media_password: str = ""
    sql_max_rows: int = 200  # lignes gardées d'un résultat
    sql_timeout_ms: int = 5000  # au-delà, Postgres annule la requête
    # Phase 6.3 : POST /ask en mode sql
    sql_max_attempts: int = 2  # requête du LLM, puis une correction après une erreur
    sql_max_tokens: int = 800  # longueur maximale d'une requête générée
    sql_prompt_rows: int = 50  # lignes du résultat montrées au LLM pour la réponse
    # Phase 6.5 : mode de POST /ask quand la requête n'en donne pas (rag, sql ou auto).
    # rag hors docker compose ; docker-compose.yml passe auto (phase 8.2).
    ask_default_mode: str = "rag"
    # Phase 7.2 : file d'attente devant le serveur de modèles (app.llm_queue)
    llm_max_concurrent: int = 4  # questions traitées à la fois : comme OLLAMA_NUM_PARALLEL
    llm_max_queue: int = 30  # questions en attente au plus ; au-delà, 503 et Retry-After
    # Phase 7.4 : ingestion de nuit. Choix par défaut d'un envoi de PDF (night : attendre la
    # fenêtre, now : tout de suite), et fenêtre [début, fin[ en heure locale du fuseau donné.
    ingest_default: str = "now"
    ingest_window_start: time = time(1, 0)
    ingest_window_stop: time = time(6, 0)
    ingest_timezone: str = "Europe/Paris"
    # Phase 8.3 : mode vocal. Serveur de voix compatible OpenAI (speaches : faster-whisper pour
    # la transcription, Piper pour la voix). Vide : mode vocal indisponible (503).
    voice_base_url: str = ""
    voice_stt_model: str = "Systran/faster-whisper-large-v3"
    voice_tts_model: str = "speaches-ai/piper-fr_FR-siwis-medium"
    voice_tts_voice: str = "siwis"  # exigé par l'API ; une voix Piper n'en a qu'une
    voice_language: str = "fr"
    voice_prompt: str = ""  # indice de vocabulaire pour la transcription ; vide : aucun
    voice_speed: float = 1.0
    voice_timeout_s: float = 60.0
    voice_max_audio_mb: int = 10  # une question parlée de 30 s en webm/opus : environ 0,5 Mo
    # Phase 8.3 (sauvegardes) : au-delà de cet âge sans sauvegarde réussie, alerte dans la
    # supervision. 0 : pas de surveillance (dev, tests) ; docker-compose.yml passe 36.
    backup_max_age_hours: int = 0


# Indice donné à Whisper : une question type, avec les mots qu'il transcrit mal sans cela
VOICE_PROMPT = (
    "Questions sur l'application Archivizai : le nombre d'utilisateurs d'Archivizai, un pie"
    " chart du nombre d'images générées par utilisateur."
)

INGEST_CHOICES = ("now", "night")


def _mode(value: str) -> str:
    mode = value.strip().lower()
    if mode not in ("rag", "sql", "auto"):
        raise ValueError(f"ASK_DEFAULT_MODE : rag, sql ou auto, pas {value!r}")
    return mode


def _ingest(value: str) -> str:
    choice = value.strip().lower()
    if choice not in INGEST_CHOICES:
        raise ValueError(f"INGEST_DEFAULT : now ou night, pas {value!r}")
    return choice


def _window(value: str) -> tuple[time, time]:
    """« 01:00-06:00 » → (01:00, 06:00) ; la fin peut passer minuit (« 23:00-05:00 »)."""
    try:
        start, stop = (time.fromisoformat(part.strip()) for part in value.split("-"))
    except ValueError as exc:
        raise ValueError(f"INGEST_WINDOW : HH:MM-HH:MM, pas {value!r}") from exc
    if start == stop:
        raise ValueError(f"INGEST_WINDOW : fenêtre vide ({value!r})")
    return start, stop


def load_settings(env: Mapping[str, str]) -> Settings:
    # gemma4:12b par défaut (évaluation du 2026-11-26) : réponses aussi justes que mistral,
    # deux fois plus rapide, moitié moins de VRAM
    model = env.get("LLM_MODEL", "gemma4:12b")
    allowed = [
        name.strip()
        for name in env.get("LLM_ALLOWED_MODELS", "mistral-small3.2:24b,gemma4:12b").split(",")
        if name.strip()
    ]
    if model not in allowed:
        allowed.insert(0, model)  # le modèle par défaut est toujours autorisé
    window_start, window_stop = _window(env.get("INGEST_WINDOW", "01:00-06:00"))
    return Settings(
        llm_base_url=env.get("LLM_BASE_URL", "http://ollama:11434/v1"),
        llm_api_key=env.get("LLM_API_KEY", "ollama"),  # ignorée par Ollama, exigée par le client
        llm_model=model,
        llm_allowed_models=tuple(allowed),
        embed_model=env.get("EMBED_MODEL", "bge-m3"),
        llm_timeout_s=float(env.get("LLM_TIMEOUT_S", "300")),
        database_url=env.get("DATABASE_URL", ""),
        api_database_url=env.get("API_DATABASE_URL", ""),
        api_db_password=env.get("API_DB_PASSWORD", ""),
        upload_dir=env.get("UPLOAD_DIR", "/data/uploads"),
        max_upload_mb=int(env.get("MAX_UPLOAD_MB", "100")),
        chunk_size=int(env.get("CHUNK_SIZE", "1500")),
        chunk_overlap=int(env.get("CHUNK_OVERLAP", "200")),
        embed_batch_size=int(env.get("EMBED_BATCH_SIZE", "16")),
        worker_poll_s=float(env.get("WORKER_POLL_S", "3")),
        job_timeout_s=int(env.get("JOB_TIMEOUT_S", "900")),
        job_max_attempts=int(env.get("JOB_MAX_ATTEMPTS", "3")),
        session_ttl_hours=int(env.get("SESSION_TTL_HOURS", "168")),
        cookie_secure=env.get("COOKIE_SECURE", "true").strip().lower() not in ("0", "false", "no"),
        ask_top_k=int(env.get("ASK_TOP_K", "6")),
        ask_candidates=int(env.get("ASK_CANDIDATES", "30")),
        ask_history_messages=int(env.get("ASK_HISTORY_MESSAGES", "6")),
        ask_max_tokens=int(env.get("ASK_MAX_TOKENS", "1024")),
        ask_temperature=float(env.get("ASK_TEMPERATURE", "0.1")),
        ask_reasoning_effort=env.get("ASK_REASONING_EFFORT", "none"),
        ask_rewrite=env.get("ASK_REWRITE", "true").strip().lower() not in ("0", "false", "no"),
        ask_rewrite_model=env.get("ASK_REWRITE_MODEL", ""),
        ask_rewrite_max_tokens=int(env.get("ASK_REWRITE_MAX_TOKENS", "200")),
        metier_database_url=env.get("METIER_DATABASE_URL", ""),
        metier_db_password=env.get("METIER_DB_PASSWORD", ""),
        archivizai_host=env.get("ARCHIVIZAI_HOST", "").strip(),
        archivizai_port=int(env.get("ARCHIVIZAI_PORT") or "5432"),
        archivizai_db=env.get("ARCHIVIZAI_DB") or "archivizai",
        archivizai_user=env.get("ARCHIVIZAI_USER") or "postgres",
        archivizai_password=env.get("ARCHIVIZAI_PASSWORD", ""),
        archivizai_media_url=env.get("ARCHIVIZAI_MEDIA_URL", "").strip(),
        archivizai_media_email=env.get("ARCHIVIZAI_MEDIA_EMAIL", "").strip(),
        archivizai_media_password=env.get("ARCHIVIZAI_MEDIA_PASSWORD", ""),
        sql_max_rows=int(env.get("SQL_MAX_ROWS", "200")),
        sql_timeout_ms=int(env.get("SQL_TIMEOUT_MS", "5000")),
        sql_max_attempts=max(1, int(env.get("SQL_MAX_ATTEMPTS", "2"))),
        sql_max_tokens=int(env.get("SQL_MAX_TOKENS", "800")),
        sql_prompt_rows=int(env.get("SQL_PROMPT_ROWS", "50")),
        ask_default_mode=_mode(env.get("ASK_DEFAULT_MODE", "rag")),
        llm_max_concurrent=max(1, int(env.get("LLM_MAX_CONCURRENT", "4"))),
        llm_max_queue=max(0, int(env.get("LLM_MAX_QUEUE", "30"))),
        ingest_default=_ingest(env.get("INGEST_DEFAULT", "now")),
        ingest_window_start=window_start,
        ingest_window_stop=window_stop,
        ingest_timezone=env.get("INGEST_TIMEZONE", "Europe/Paris"),
        voice_base_url=env.get("VOICE_BASE_URL", ""),
        voice_stt_model=env.get("VOICE_STT_MODEL", "Systran/faster-whisper-large-v3"),
        voice_tts_model=env.get("VOICE_TTS_MODEL", "speaches-ai/piper-fr_FR-siwis-medium"),
        voice_tts_voice=env.get("VOICE_TTS_VOICE", "siwis"),
        voice_language=env.get("VOICE_LANGUAGE", "fr"),
        voice_prompt=env.get("VOICE_PROMPT") or VOICE_PROMPT,
        voice_speed=float(env.get("VOICE_SPEED", "1.0")),
        voice_timeout_s=float(env.get("VOICE_TIMEOUT_S", "60")),
        voice_max_audio_mb=int(env.get("VOICE_MAX_AUDIO_MB", "10")),
        backup_max_age_hours=max(0, int(env.get("BACKUP_MAX_AGE_HOURS", "0"))),
    )


@lru_cache
def get_settings() -> Settings:
    return load_settings(os.environ)
