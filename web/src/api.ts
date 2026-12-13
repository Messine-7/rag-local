// Appels à l'API, à la même adresse que l'interface. Le jeton de session est dans un cookie
// HttpOnly posé par /auth/login (cookie: true) : le JavaScript ne le voit jamais. Toute
// requête qui modifie porte l'en-tête X-RAG-CSRF, exigé par l'API avec le cookie.

import { SseParser, type SseEvent } from "./sse";
import type {
  AdminCollection,
  AnswerReport,
  AdminUser,
  AskMode,
  BackupRun,
  Collection,
  ConversationDetail,
  ConversationSummary,
  DocumentInfo,
  Evaluation,
  Group,
  IngestChoice,
  QuestionsReport,
  SemanticEntry,
  SemanticLayer,
  SemanticSource,
  SqlTable,
  SystemSnapshot,
  User,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

function headersFor(init: RequestInit): Headers {
  const headers = new Headers(init.headers);
  if (UNSAFE.has((init.method ?? "GET").toUpperCase())) headers.set("X-RAG-CSRF", "1");
  // FormData (envoi de fichier) : le navigateur pose lui-même le Content-Type multipart
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  return headers;
}

async function errorOf(response: Response): Promise<ApiError> {
  let message = response.statusText || `erreur ${response.status}`;
  try {
    const body = await response.json();
    if (typeof body.detail === "string") message = body.detail;
    else if (body.detail) message = JSON.stringify(body.detail);
  } catch {
    // corps vide ou pas en JSON : on garde le statut
  }
  return new ApiError(response.status, message);
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: headersFor(init),
    credentials: "same-origin",
  });
  if (!response.ok) throw await errorOf(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const login = (username: string, password: string) =>
  request<{ expires_at: string | null }>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password, cookie: true }),
  });

export const logout = () => request<void>("/auth/logout", { method: "POST" });

export const me = () => request<User>("/auth/me");

/** Demande le chargement des modèles déchargés (réponse, transcription), sans attendre. */
export const warmup = () => request<{ started: boolean }>("/warmup", { method: "POST" });

export const listConversations = () => request<ConversationSummary[]>("/conversations");

export const getConversation = (id: number) =>
  request<ConversationDetail>(`/conversations/${id}`);

export const deleteConversation = (id: number) =>
  request<void>(`/conversations/${id}`, { method: "DELETE" });

/** Signale une de ses réponses comme incorrecte (à nouveau : remplace le commentaire). */
export const reportAnswer = (messageId: number, comment: string) =>
  request<AnswerReport & { message_id: number }>(`/messages/${messageId}/report`, {
    method: "PUT",
    body: JSON.stringify({ comment }),
  });

export const withdrawReport = (messageId: number) =>
  request<void>(`/messages/${messageId}/report`, { method: "DELETE" });

export const listCollections = () => request<Collection[]>("/collections");

export const getDocument = (id: number) => request<DocumentInfo>(`/documents/${id}`);

/** Envoie un PDF à indexer : tout de suite (now) ou à la fenêtre de nuit (night). */
export function uploadDocument(file: File, collection: string, ingest: IngestChoice) {
  const form = new FormData();
  form.append("file", file);
  form.append("collection", collection);
  form.append("ingest", ingest);
  return request<DocumentInfo>("/documents", { method: "POST", body: form });
}

export interface AskBody {
  question: string;
  conversation_id: number | null;
  mode: AskMode;
  voice?: boolean; // mode vocal : réponse faite pour être lue à voix haute
}

/** POST /ask en streaming : évènements queued, meta, token, done ou error, au fil de l'eau. */
export async function* askStream(body: AskBody, signal: AbortSignal): AsyncGenerator<SseEvent> {
  const init: RequestInit = { method: "POST", body: JSON.stringify({ ...body, stream: true }) };
  const response = await fetch("/ask", {
    ...init,
    headers: headersFor(init),
    credentials: "same-origin",
    signal,
  });
  if (!response.ok) throw await errorOf(response);
  if (!response.body) throw new ApiError(500, "réponse vide");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SseParser();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    yield* parser.feed(value);
  }
  yield* parser.flush();
}

// --- Supervision (phase 8.4, admins) -----------------------------------------------------

export const getSystem = (signal?: AbortSignal) =>
  request<SystemSnapshot>("/admin/monitoring/system", { signal });

export const getQuestionsReport = (hours: number, signal?: AbortSignal) =>
  request<QuestionsReport>(`/admin/monitoring/questions?hours=${hours}`, { signal });

export const getEvaluations = (signal?: AbortSignal) =>
  request<Evaluation[]>("/admin/evaluations?limit=20", { signal });

// --- Administration (phase 8.2) et sauvegardes (phase 8.3), admins ---------------------

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const listDocuments = () => request<DocumentInfo[]>("/documents");
export const deleteDocument = (id: number) =>
  request<void>(`/admin/documents/${id}`, json("DELETE"));
export const retryDocument = (id: number) =>
  request<{ id: number; status: string }>(`/admin/documents/${id}/retry`, json("POST"));

export const listUsers = () => request<AdminUser[]>("/admin/users");
export const createUser = (username: string, password: string | null, is_admin: boolean) =>
  request<AdminUser>("/admin/users", json("POST", { username, password, is_admin }));
export const updateUser = (id: number, patch: { is_admin?: boolean; disabled?: boolean }) =>
  request<AdminUser>(`/admin/users/${id}`, json("PATCH", patch));
export const setUserPassword = (id: number, password: string) =>
  request<void>(`/admin/users/${id}/password`, json("PUT", { password }));

export const listAdminCollections = () => request<AdminCollection[]>("/admin/collections");
export const createCollection = (name: string) =>
  request<AdminCollection>("/admin/collections", json("POST", { name }));
export const deleteCollection = (id: number) =>
  request<void>(`/admin/collections/${id}`, json("DELETE"));

export const listGroups = () => request<Group[]>("/admin/groups");
export const createGroup = (name: string) => request<Group>("/admin/groups", json("POST", { name }));
export const deleteGroup = (id: number) => request<void>(`/admin/groups/${id}`, json("DELETE"));
export const addMember = (group: number, user: number) =>
  request<Group>(`/admin/groups/${group}/members/${user}`, json("PUT"));
export const removeMember = (group: number, user: number) =>
  request<Group>(`/admin/groups/${group}/members/${user}`, json("DELETE"));
export const grantCollection = (group: number, collection: number, permission: "read" | "write") =>
  request<Group>(`/admin/groups/${group}/collections/${collection}`, json("PUT", { permission }));
export const revokeCollection = (group: number, collection: number) =>
  request<Group>(`/admin/groups/${group}/collections/${collection}`, json("DELETE"));
export const listSqlTables = () => request<SqlTable[]>("/admin/sql/tables");
export const grantTable = (group: number, table: string) =>
  request<Group>(`/admin/groups/${group}/tables/${encodeURIComponent(table)}`, json("PUT"));
export const revokeTable = (group: number, table: string) =>
  request<Group>(`/admin/groups/${group}/tables/${encodeURIComponent(table)}`, json("DELETE"));

export const listBackups = () => request<BackupRun[]>("/admin/backups");

// --- Couche sémantique (phase 8.5, admins) -----------------------------------------------

export const getSemantic = (source: SemanticSource) =>
  request<SemanticLayer>(`/admin/semantic?source=${source}`);

export const setSemanticDescription = (
  source: SemanticSource,
  table: string,
  column: string,
  description: string,
) =>
  request<SemanticLayer>(`/admin/semantic/descriptions?source=${source}`, {
    method: "PUT",
    body: JSON.stringify({ table, column, description }),
  });

export type SemanticEntryInput = Omit<SemanticEntry, "id">;

export const addSemanticEntry = (source: SemanticSource, entry: SemanticEntryInput) =>
  request<SemanticEntry>(`/admin/semantic/entries?source=${source}`, {
    method: "POST",
    body: JSON.stringify(entry),
  });

export const updateSemanticEntry = (source: SemanticSource, id: number, entry: SemanticEntryInput) =>
  request<SemanticEntry>(`/admin/semantic/entries/${id}?source=${source}`, {
    method: "PUT",
    body: JSON.stringify(entry),
  });

export const deleteSemanticEntry = (id: number) =>
  request<void>(`/admin/semantic/entries/${id}`, { method: "DELETE" });

export const getSemanticPreview = (source: SemanticSource) =>
  request<{ schema: string; semantic: string }>(`/admin/semantic/preview?source=${source}`);

// --- Mode vocal (phase 8.3) ---------------------------------------------------------------

/** Question enregistrée au micro → texte (Whisper, sur le serveur). */
export function transcribe(audio: Blob, signal?: AbortSignal) {
  const extension = audio.type.includes("mp4") ? "mp4" : audio.type.includes("ogg") ? "ogg" : "webm";
  const form = new FormData();
  form.append("file", audio, `question.${extension}`);
  return request<{ text: string }>("/voice/transcribe", { method: "POST", body: form, signal });
}

/** Texte → audio (mp3) ; null s'il n'y a rien à lire (renvois [n] seuls, par exemple). */
export async function speak(text: string, signal?: AbortSignal): Promise<Blob | null> {
  const init: RequestInit = { method: "POST", body: JSON.stringify({ text }) };
  const response = await fetch("/voice/speak", {
    ...init,
    headers: headersFor(init),
    credentials: "same-origin",
    signal,
  });
  if (!response.ok) throw await errorOf(response);
  if (response.status === 204) return null;
  return response.blob();
}
