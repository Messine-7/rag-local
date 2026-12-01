-- Phase 7.4 : ingestion de nuit. Les embeddings de l'ingestion partagent le GPU avec les
-- réponses et les ralentissent de moitié ou plus (docs/benchmarks/2026-12-01-charge-ingestion.md).
-- Un envoi peut donc demander « night » : le PDF attend la fenêtre de nuit (INGEST_WINDOW).
-- « now » (par défaut, INGEST_DEFAULT) l'indexe tout de suite, comme avant ; les documents
-- déjà présents gardent « now ».
ALTER TABLE documents ADD COLUMN ingest text NOT NULL DEFAULT 'now'
    CHECK (ingest IN ('now', 'night'));

-- Fenêtre ouverte en ce moment ? [début, fin[ en heure locale du fuseau p_tz, avec passage
-- de minuit possible (23:00-05:00). Calculée par Postgres, qui a les fuseaux horaires
-- (changements d'heure compris) ; l'API et le worker passent les valeurs de leur config.
CREATE FUNCTION rag_ingest_window_open(p_start time, p_stop time, p_tz text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN p_start < p_stop THEN t >= p_start AND t < p_stop
                ELSE t >= p_start OR t < p_stop END
    FROM (SELECT (now() AT TIME ZONE p_tz)::time AS t) AS local_now
$$;

-- Prochaine ouverture de la fenêtre : maintenant si elle est ouverte.
CREATE FUNCTION rag_ingest_window_next(p_start time, p_stop time, p_tz text) RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN rag_ingest_window_open(p_start, p_stop, p_tz) THEN now()
        ELSE (date_trunc('day', l) + p_start
              + CASE WHEN l::time >= p_start THEN interval '1 day' ELSE interval '0' END)
             AT TIME ZONE p_tz
    END
    FROM (SELECT now() AT TIME ZONE p_tz AS l) AS local_now
$$;

REVOKE EXECUTE ON FUNCTION rag_ingest_window_open(time, time, text),
    rag_ingest_window_next(time, time, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION rag_ingest_window_open(time, time, text),
    rag_ingest_window_next(time, time, text) TO rag_api;
