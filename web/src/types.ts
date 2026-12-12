// Formes des réponses de l'API (api/app/routes_*.py)

export interface User {
  id: number;
  username: string;
  is_admin: boolean;
}

export interface Citation {
  n: number;
  chunk_id: number;
  document_id: number;
  filename: string;
  collection: string;
  page: number;
  score: number;
  excerpt: string;
}

export interface SqlResult {
  query: string | null;
  source?: string; // base interrogée : metier ou archivizai
  columns: string[];
  rows: unknown[][];
  truncated: boolean;
  tables: string[];
  attempts: number;
  error: string | null;
  chart?: SqlChart | null; // graphique demandé dans la question (api/app/charts.py)
}

/** Graphique calculé par le serveur à partir des lignes du résultat ; error : impossible. */
export interface SqlChart {
  kind: "pie" | "line" | "bar";
  label?: string; // colonne des étiquettes
  labels?: string[];
  series?: { name: string; values: (number | null)[] }[];
  note?: string | null;
  error?: string;
}

export interface Route {
  chosen: string;
  reason: string;
  fallback: boolean;
}

/** Tentative interdite reconnue par l'API (app/security.py) */
export interface SecurityFlag {
  kind: string;
  reason: string;
  match: string;
}

export interface ConversationSummary {
  id: number;
  title: string;
  messages: number;
  created_at: string;
  updated_at: string;
}

export interface StoredMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  model: string | null;
  citations: Citation[] | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  latency_ms: number | null;
  search_query: string | null;
  sql: SqlResult | null;
  created_at: string;
  report?: AnswerReport | null; // réponse signalée comme incorrecte
}

/** Signalement d'une réponse incorrecte, par celui qui a posé la question */
export interface AnswerReport {
  comment: string;
  at: string;
}

export interface ConversationDetail extends ConversationSummary {
  history: StoredMessage[];
}

export type AskMode = "rag" | "sql" | "auto";

export type IngestChoice = "now" | "night";

export interface Collection {
  id: number;
  name: string;
  permission: "read" | "write";
}

export interface DocumentInfo {
  id: number;
  collection: string;
  filename: string;
  size_bytes: number;
  pages: number | null;
  status: "pending" | "processing" | "ready" | "failed";
  ingest: IngestChoice;
  scheduled_for: string | null;
  error: string | null;
  chunks: number;
  uploaded_by?: string | null;
  created_at?: string;
  updated_at?: string;
}

/** Message affiché : enregistré, ou en cours de réponse (streaming). */
export interface ChatMessage {
  key: string;
  role: "user" | "assistant";
  content: string;
  model?: string | null;
  mode?: string | null;
  route?: Route | null;
  citations?: Citation[] | null;
  sql?: SqlResult | null;
  searchQuery?: string | null;
  latencyMs?: number | null;
  pending?: boolean; // réponse en cours
  queue?: { position: number; wait_s: number } | null; // en file d'attente
  security?: SecurityFlag | null; // tentative interdite : refusée et signalée
  error?: string | null;
  messageId?: number | null; // réponse enregistrée : peut être signalée
  report?: AnswerReport | null;
}

// --- Supervision (GET /admin/monitoring/…) ------------------------------------------------

export interface Alert {
  level: "critical" | "warning" | "info";
  text: string;
}

export interface BackupStatus {
  max_age_hours: number;
  last: { started_at: string; ok: boolean | null; target: string; error: string | null } | null;
  last_ok_at: string | null;
  age_hours: number | null;
  size_bytes: number | null;
}

export interface SystemSnapshot {
  at: string;
  version: string;
  uptime_s: number;
  gpu: {
    name?: string;
    utilization_pct?: number | null;
    memory_used_mb?: number | null;
    memory_total_mb?: number | null;
    temperature_c?: number | null;
    power_w?: number | null;
    power_limit_w?: number | null;
    driver?: string;
    error?: string;
  } | null;
  host: {
    cpu_pct: number | null;
    cpus: number | null;
    memory_total_mb?: number;
    memory_available_mb?: number;
    load_1m?: number;
  } | null;
  ollama: {
    ok: boolean;
    error?: string;
    models: { name: string; size_mb: number; gpu_pct: number | null; context: number | null }[];
  };
  // failures : dernières transcriptions ou lectures en échec (le /health ne les voit pas)
  voice: { ok: boolean; error?: string; failures?: { at: string; operation: string; error: string }[] } | null;
  database: { ok: boolean; latency_ms: number; documents: Record<string, number> };
  backup?: BackupStatus;
  queue: {
    slots: number;
    active: number;
    waiting: number;
    max_waiting: number;
    average_seconds: number;
  };
  alerts: Alert[];
}

export interface SeriesPoint {
  t: string;
  ok: number;
  failed: number;
  cancelled: number;
  flagged: number;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface SecurityEvent {
  id: number;
  at: string;
  user_id: number | null;
  username: string | null;
  client: string | null;
  kind: string;
  reason: string;
  match: string | null;
  path: string | null;
  conversation_id: number | null;
}

export interface QuestionsReport {
  hours: number;
  bucket: "hour" | "day";
  since: string;
  totals: {
    questions: number;
    ok: number;
    failed: number;
    cancelled: number;
    flagged: number;
    users: number;
    p50_ms: number | null;
    p95_ms: number | null;
    first_token_p50_ms: number | null;
    prompt_tokens: number;
    completion_tokens: number;
    failed_logins: number;
    reported: number; // réponses signalées comme incorrectes sur la période
  };
  series: SeriesPoint[];
  steps: { step: string; count: number; p50_ms: number; p95_ms: number }[];
  modes: { mode: string; questions: number; failed: number; p50_ms: number | null }[];
  users: {
    user_id: number | null;
    username: string | null;
    questions: number;
    failed: number;
    flagged: number;
    last_at: string;
  }[];
  errors: {
    at: string;
    username: string | null;
    outcome: string;
    status: number | null;
    mode: string | null;
    model: string | null;
    error: string | null;
    total_ms: number | null;
  }[];
  security: SecurityEvent[];
  reports: ReportedAnswer[];
}

/** Réponse signalée (GET /admin/monitoring/questions) : question et réponse partagées par
 * l'utilisateur en signalant. */
export interface ReportedAnswer {
  id: number;
  at: string;
  username: string | null;
  comment: string;
  question: string;
  answer: string;
  model: string | null;
  mode: string | null;
  search_query: string | null;
  citations: { n: number; filename: string; page: number }[] | null;
  conversation_deleted: boolean;
}

/** Passage du jeu d'évaluation publié par scripts/eval_ask.py --publish ; parts de 0 à 1. */
export interface Evaluation {
  id: number;
  at: string;
  model: string;
  questions: string;
  judge: string;
  metrics: {
    questions: number;
    errors: number;
    k: number | null;
    recall: number | null;
    precision: number | null;
    mrr: number | null;
    hit_rate: number | null;
    cites_expected: number | null;
    correct: number | null;
    correct_or_partial: number | null;
    refusal_ok: number | null;
    keywords: number | null;
    latency_p50_s: number | null;
    retrieval_cases: number | null;
    judged_cases: number | null;
  };
}

// --- Couche sémantique (GET /admin/semantic) ----------------------------------------------

/** Base décrite par la couche sémantique ; archivizai : admins seulement. */
export type SemanticSource = "metier" | "archivizai";

export type SemanticKind = "synonym" | "metric" | "join" | "rule";

export interface SemanticEntry {
  id: number;
  kind: SemanticKind;
  term: string;
  definition: string;
  tables: string[];
}

export interface SemanticColumn {
  name: string;
  type: string;
  original: string | null;
  description: string | null;
}

export interface SemanticTable {
  name: string;
  ready: boolean;
  original: string | null;
  description: string | null;
  columns: SemanticColumn[];
}

export interface SemanticLayer {
  tables: SemanticTable[];
  entries: SemanticEntry[];
}

// --- Administration (phase 8.2) et sauvegardes (phase 8.3) -----------------------------

export interface AdminUser {
  id: number;
  username: string;
  is_admin: boolean;
  disabled: boolean;
  groups: string[];
  created_at: string;
}

export interface AdminCollection {
  id: number;
  name: string;
  documents: number;
  created_at: string;
}

export interface GroupGrant {
  collection_id: number;
  collection: string;
  permission: "read" | "write";
}

export interface Group {
  id: number;
  name: string;
  members: string[];
  collections: GroupGrant[];
  tables: string[];
}

export interface SqlTable {
  table: string;
  description: string | null;
  ready: boolean;
  groups: string[];
}

export interface BackupRun {
  id: number;
  started_at: string;
  finished_at: string | null;
  ok: boolean | null;
  target: string;
  detail: {
    error?: string;
    seconds?: number;
    rag_bytes?: number;
    metier_bytes?: number;
    pdf_count?: number;
    pdf_copied?: number;
    total_bytes?: number;
  };
}
