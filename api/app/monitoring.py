"""Supervision (phase 8.4) : état du système en ce moment, et bilan des questions.

- system_snapshot : GPU (nvidia-smi, si le conteneur y a accès), processeur et mémoire de la
  machine (/proc : la VM WSL sur le PC fixe), modèles chargés par Ollama et leur place
  (GPU ou processeur : un modèle passé sur le processeur répond 20 à 50 fois plus lentement),
  serveur de voix, base, file d'attente ; et les alertes qui en découlent.
- questions_report : à partir de question_stats (migration 013) et du journal d'accès :
  nombre de questions, échecs, durées (médiane, p95) par période et par étape, par mode, par
  utilisateur, dernières erreurs et tentatives interdites (avec l'identifiant) ; réponses
  signalées comme incorrectes (migration 018, avec la question et la réponse).

Lu par les admins seulement (GET /admin/monitoring…), sous Row-Level Security.
"""

import asyncio
import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg

from app.config import Settings
from app.quality import count_reports, recent_reports
from app.voice import VOICE_HEALTH

STARTED = time.time()
PROBE_TIMEOUT_S = 3.0


# --- Système ----------------------------------------------------------------------------


async def _gpu() -> dict[str, Any] | None:
    """Première carte vue par nvidia-smi, ou None (pas de GPU dans le conteneur)."""
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return None
    fields = (
        "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,"
        "power.limit,driver_version"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            f"--query-gpu={fields}",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), PROBE_TIMEOUT_S)
    except (OSError, TimeoutError) as exc:
        return {"error": f"nvidia-smi : {exc}"}
    if proc.returncode != 0:
        return {"error": f"nvidia-smi : {err.decode(errors='replace').strip()[:200]}"}
    parts = [p.strip() for p in out.decode().splitlines()[0].split(",")]

    def num(value: str) -> float | None:
        try:
            return float(value)
        except ValueError:
            return None  # [N/A]

    name, util, used, total, temp, power, limit, driver = parts[:8]
    return {
        "name": name,
        "utilization_pct": num(util),
        "memory_used_mb": num(used),
        "memory_total_mb": num(total),
        "temperature_c": num(temp),
        "power_w": num(power),
        "power_limit_w": num(limit),
        "driver": driver,
    }


def _cpu_times() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", encoding="ascii") as f:
            values = [int(v) for v in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)  # idle + iowait
    return sum(values), idle


async def _host() -> dict[str, Any] | None:
    """Processeur (sur 300 ms) et mémoire de la machine ; None hors de Linux."""
    first = _cpu_times()
    if first is None:
        return None
    await asyncio.sleep(0.3)
    second = _cpu_times() or first
    total, idle = second[0] - first[0], second[1] - first[1]
    host: dict[str, Any] = {
        "cpu_pct": round(100 * (1 - idle / total), 1) if total > 0 else None,
        "cpus": os.cpu_count(),
    }
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            info = {line.split(":")[0]: int(line.split()[1]) for line in f if ":" in line}
        host["memory_total_mb"] = round(info["MemTotal"] / 1024)
        host["memory_available_mb"] = round(info["MemAvailable"] / 1024)
        with open("/proc/loadavg", encoding="ascii") as f:
            host["load_1m"] = float(f.read().split()[0])
    except (OSError, KeyError, ValueError, IndexError):
        pass
    return host


def _root(url: str) -> str:
    """http://ollama:11434/v1 → http://ollama:11434"""
    url = url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


async def _ollama(client: httpx.AsyncClient, settings: Settings) -> dict[str, Any]:
    """Modèles chargés, et part de chacun sur le GPU (100 : tout sur la carte)."""
    try:
        response = await client.get(f"{_root(settings.llm_base_url)}/api/ps")
        response.raise_for_status()
    except httpx.HTTPError as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__, "models": []}
    models = []
    for m in response.json().get("models", []):
        size, vram = m.get("size") or 0, m.get("size_vram") or 0
        models.append(
            {
                "name": m.get("name"),
                "size_mb": round(size / 2**20),
                "gpu_pct": round(100 * vram / size) if size else None,
                "context": m.get("context_length"),
                "expires_at": m.get("expires_at"),
            }
        )
    return {"ok": True, "models": models}


async def _voice(client: httpx.AsyncClient, settings: Settings) -> dict[str, Any] | None:
    if not settings.voice_base_url:
        return None  # mode vocal désactivé
    # failures : dernières vraies transcriptions ou lectures en échec (le /health ne voit pas
    # un Whisper qui ne peut plus se charger sur le GPU)
    failures = VOICE_HEALTH.snapshot()
    try:
        response = await client.get(f"{_root(settings.voice_base_url)}/health")
        return {"ok": response.status_code == 200, "failures": failures}
    except httpx.HTTPError as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__, "failures": failures}


async def _database(conn: psycopg.AsyncConnection) -> dict[str, Any]:
    begin = time.perf_counter()
    cur = await conn.execute(
        "SELECT status, count(*) FROM documents GROUP BY status ORDER BY status"
    )
    documents = {status: n for status, n in await cur.fetchall()}
    return {
        "ok": True,
        "latency_ms": round((time.perf_counter() - begin) * 1000, 1),
        "documents": documents,
    }


def _ago(iso: str) -> str:
    seconds = max(0, (datetime.now(UTC) - datetime.fromisoformat(iso)).total_seconds())
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} min"
    return f"{round(seconds / 3600)} h"


def alerts_for(snapshot: dict[str, Any]) -> list[dict[str, str]]:
    """Ce qui demande une action, du plus grave au moins grave."""
    alerts: list[dict[str, str]] = []

    def add(level: str, text: str) -> None:
        alerts.append({"level": level, "text": text})

    ollama = snapshot["ollama"]
    if not ollama["ok"]:
        add("critical", f"Serveur de modèles injoignable : {ollama.get('error')}")
    for m in ollama["models"]:
        if m["gpu_pct"] is not None and m["gpu_pct"] < 100:
            where = "sur le processeur" if m["gpu_pct"] == 0 else f"à {m['gpu_pct']} % sur le GPU"
            add(
                "critical",
                f"{m['name']} tourne {where} : réponses très lentes. "
                "Redémarrer Ollama (docker restart rag-local-ollama-1).",
            )
    gpu = snapshot["gpu"]
    if gpu and gpu.get("error"):
        add("warning", f"GPU illisible : {gpu['error']}")
    elif gpu:
        if (gpu.get("temperature_c") or 0) >= 85:
            add("warning", f"GPU à {gpu['temperature_c']:.0f} °C")
        total = gpu.get("memory_total_mb") or 0
        if total and (gpu.get("memory_used_mb") or 0) / total > 0.95:
            add("warning", "Mémoire du GPU presque pleine : un modèle risque de passer sur le CPU")
    voice = snapshot["voice"]
    if voice is not None and not voice["ok"]:
        add("warning", "Serveur de voix injoignable : mode vocal indisponible")
    for failure in (voice or {}).get("failures") or []:
        what = "La transcription" if failure["operation"] == "transcription" else "La lecture"
        add(
            "critical" if failure["operation"] == "transcription" else "warning",
            f"{what} du mode vocal échoue (dernier essai il y a {_ago(failure['at'])}) : "
            f"{failure['error']}. "
            "Si le journal du conteneur voice parle de CUDA (GPU inaccessible dans WSL) : "
            "wsl --shutdown, puis relancer la tâche wsl-keepalive",
        )
    host = snapshot["host"]
    if host and host.get("memory_total_mb"):
        if host["memory_available_mb"] / host["memory_total_mb"] < 0.08:
            add("warning", "Mémoire de la machine presque pleine")
    queue = snapshot["queue"]
    if queue["waiting"] >= max(1, queue["max_waiting"] // 2):
        add("warning", f"File d'attente chargée : {queue['waiting']} question(s) en attente")
    backup = snapshot.get("backup")
    if backup and backup["max_age_hours"]:
        if backup["last_ok_at"] is None:
            add(
                "warning",
                "Aucune sauvegarde réussie : lancer deploy/backup.sh (README, « Sauvegardes »)",
            )
        elif backup["age_hours"] > backup["max_age_hours"]:
            add(
                "warning",
                f"Dernière sauvegarde réussie il y a {backup['age_hours']:.0f} h "
                f"(attendue toutes les 24 h) : vérifier le timer rag-local-backup",
            )
        if backup["last"] and backup["last"]["ok"] is False:
            add(
                "warning",
                f"Dernière sauvegarde en échec : {backup['last']['error'] or 'voir backup.log'}",
            )
    failed = snapshot["database"].get("documents", {}).get("failed", 0)
    if failed:
        add("info", f"{failed} document(s) en échec d'ingestion")
    return alerts


async def _backup(conn: psycopg.AsyncConnection, settings: Settings) -> dict[str, Any]:
    """Dernière sauvegarde (deploy/backup.sh) et dernière réussie, avec son âge."""
    cur = await conn.execute(
        "SELECT started_at, finished_at, ok, target, detail FROM backup_runs"
        " ORDER BY started_at DESC LIMIT 1"
    )
    last = await cur.fetchone()
    cur = await conn.execute(
        "SELECT finished_at, detail FROM backup_runs WHERE ok ORDER BY started_at DESC LIMIT 1"
    )
    good = await cur.fetchone()
    age = (datetime.now(UTC) - good[0]).total_seconds() / 3600 if good and good[0] else None
    return {
        "max_age_hours": settings.backup_max_age_hours,
        "last": None
        if last is None
        else {
            "started_at": last[0].isoformat(timespec="seconds"),
            "ok": last[2],
            "target": last[3],
            "error": last[4].get("error"),
        },
        "last_ok_at": good[0].isoformat(timespec="seconds") if good and good[0] else None,
        "age_hours": round(age, 1) if age is not None else None,
        "size_bytes": good[1].get("total_bytes") if good else None,
    }


async def system_snapshot(
    conn: psycopg.AsyncConnection, settings: Settings, queue: Any
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S) as client:
        gpu, host, ollama, voice = await asyncio.gather(
            _gpu(), _host(), _ollama(client, settings), _voice(client, settings)
        )
    snapshot = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "version": os.getenv("APP_VERSION", "dev"),
        "uptime_s": round(time.time() - STARTED),
        "gpu": gpu,
        "host": host,
        "ollama": ollama,
        "voice": voice,
        "database": await _database(conn),
        "backup": await _backup(conn, settings),
        "queue": {
            "slots": queue.slots,
            "active": queue.active,
            "waiting": queue.waiting,
            "max_waiting": queue.max_waiting,
            "average_seconds": round(queue.average_seconds, 2),
        },
    }
    snapshot["alerts"] = alerts_for(snapshot)
    return snapshot


# --- Questions --------------------------------------------------------------------------

FAILED = ("error", "queue_full")


async def _rows(conn: psycopg.AsyncConnection, query: str, params: Any) -> list[dict[str, Any]]:
    cur = await conn.execute(query, params)
    names = [c.name for c in cur.description or []]
    return [dict(zip(names, row, strict=True)) for row in await cur.fetchall()]


async def questions_report(conn: psycopg.AsyncConnection, hours: int) -> dict[str, Any]:
    """Bilan des questions des `hours` dernières heures (par heure jusqu'à 48 h, par jour
    au-delà)."""
    since = datetime.now(UTC) - timedelta(hours=hours)
    bucket = "hour" if hours <= 48 else "day"
    total_ms = "(ms->>'total')::int"

    [totals] = await _rows(
        conn,
        f"""SELECT count(*) AS questions,
                   count(*) FILTER (WHERE outcome = 'ok') AS ok,
                   count(*) FILTER (WHERE outcome = ANY(%(failed)s)) AS failed,
                   count(*) FILTER (WHERE outcome = 'cancelled') AS cancelled,
                   count(*) FILTER (WHERE security IS NOT NULL) AS flagged,
                   count(DISTINCT user_id) AS users,
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY {total_ms})
                       FILTER (WHERE outcome = 'ok') AS p50_ms,
                   percentile_disc(0.95) WITHIN GROUP (ORDER BY {total_ms})
                       FILTER (WHERE outcome = 'ok') AS p95_ms,
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY (ms->>'first_token')::int)
                       FILTER (WHERE outcome = 'ok') AS first_token_p50_ms,
                   coalesce(sum((detail->>'prompt_tokens')::int), 0) AS prompt_tokens,
                   coalesce(sum((detail->>'completion_tokens')::int), 0) AS completion_tokens
            FROM question_stats WHERE at >= %(since)s""",
        {"since": since, "failed": list(FAILED)},
    )
    series = await _rows(
        conn,
        f"""SELECT date_trunc(%(bucket)s, at) AS t,
                   count(*) FILTER (WHERE outcome = 'ok') AS ok,
                   count(*) FILTER (WHERE outcome = ANY(%(failed)s)) AS failed,
                   count(*) FILTER (WHERE outcome = 'cancelled') AS cancelled,
                   count(*) FILTER (WHERE security IS NOT NULL) AS flagged,
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY {total_ms})
                       FILTER (WHERE outcome = 'ok') AS p50_ms,
                   percentile_disc(0.95) WITHIN GROUP (ORDER BY {total_ms})
                       FILTER (WHERE outcome = 'ok') AS p95_ms
            FROM question_stats WHERE at >= %(since)s GROUP BY 1 ORDER BY 1""",
        {"since": since, "bucket": bucket, "failed": list(FAILED)},
    )
    steps = await _rows(
        conn,
        """SELECT s.key AS step, count(*) AS count,
                  percentile_disc(0.5) WITHIN GROUP (ORDER BY s.value::int) AS p50_ms,
                  percentile_disc(0.95) WITHIN GROUP (ORDER BY s.value::int) AS p95_ms
           FROM question_stats q, jsonb_each_text(q.ms) s
           WHERE q.at >= %(since)s AND q.outcome = 'ok'
           GROUP BY s.key""",
        {"since": since},
    )
    modes = await _rows(
        conn,
        f"""SELECT coalesce(mode, '—') AS mode, count(*) AS questions,
                   count(*) FILTER (WHERE outcome = ANY(%(failed)s)) AS failed,
                   percentile_disc(0.5) WITHIN GROUP (ORDER BY {total_ms})
                       FILTER (WHERE outcome = 'ok') AS p50_ms
            FROM question_stats WHERE at >= %(since)s GROUP BY 1 ORDER BY 2 DESC""",
        {"since": since, "failed": list(FAILED)},
    )
    users = await _rows(
        conn,
        """SELECT q.user_id, u.username, count(*) AS questions,
                  count(*) FILTER (WHERE q.outcome = ANY(%(failed)s)) AS failed,
                  count(*) FILTER (WHERE q.security IS NOT NULL) AS flagged,
                  max(q.at) AS last_at
           FROM question_stats q LEFT JOIN users u ON u.id = q.user_id
           WHERE q.at >= %(since)s GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 50""",
        {"since": since, "failed": list(FAILED)},
    )
    errors = await _rows(
        conn,
        """SELECT q.at, u.username, q.outcome, q.status, q.mode, q.model,
                  q.detail->>'error' AS error, (q.ms->>'total')::int AS total_ms
           FROM question_stats q LEFT JOIN users u ON u.id = q.user_id
           WHERE q.at >= %(since)s AND q.outcome = ANY(%(failed)s)
           ORDER BY q.at DESC LIMIT 30""",
        {"since": since, "failed": list(FAILED)},
    )
    security = await _rows(
        conn,
        """SELECT l.id, l.at, l.user_id, u.username, l.client,
                  l.detail->>'kind' AS kind, l.detail->>'reason' AS reason,
                  l.detail->>'match' AS match, l.detail->>'path' AS path,
                  (l.detail->>'conversation_id')::bigint AS conversation_id
           FROM access_log l LEFT JOIN users u ON u.id = l.user_id
           WHERE l.action = 'security' AND l.at >= %(since)s
           ORDER BY l.id DESC LIMIT 100""",
        {"since": since},
    )
    [failed_logins] = await _rows(
        conn,
        "SELECT count(*) AS n FROM access_log WHERE action = 'login_failed' AND at >= %(since)s",
        {"since": since},
    )
    # Réponses signalées comme incorrectes (app.quality) : une réponse non signalée est
    # considérée comme bonne. Seule exception au « métadonnées seulement » : question et
    # réponse, partagées par l'utilisateur en signalant.
    reported = await count_reports(conn, since)
    reports = await recent_reports(conn, since)
    return {
        "hours": hours,
        "bucket": bucket,
        "since": since.isoformat(timespec="seconds"),
        "totals": {**totals, "failed_logins": failed_logins["n"], "reported": reported},
        "series": series,
        "steps": steps,
        "modes": modes,
        "users": users,
        "errors": errors,
        "security": security,
        "reports": reports,
    }
