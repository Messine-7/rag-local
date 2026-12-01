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
  columns: string[];
  rows: unknown[][];
  truncated: boolean;
  tables: string[];
  attempts: number;
  error: string | null;
}

export interface Route {
  chosen: string;
  reason: string;
  fallback: boolean;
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
  error?: string | null;
}
