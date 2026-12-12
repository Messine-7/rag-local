// Conversation affichée : chargement de l'historique, question posée en streaming, arrêt.
// Partagé par le chat écrit (Chat.tsx) et le mode vocal (Voice.tsx) : même conversation,
// mêmes messages, on passe de l'un à l'autre sans rien perdre.

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, askStream, getConversation } from "./api";
import type { AskMode, ChatMessage, StoredMessage } from "./types";

export interface ConversationProps {
  conversationId: number | null;
  onConversationStarted: (id: number) => void;
  onAnswered: () => void;
  onUnauthorized: () => void;
}

export interface AskOptions {
  mode: AskMode;
  voice?: boolean; // réponse faite pour être lue à voix haute
  onToken?: (text: string) => void; // chaque morceau de la réponse, au fil de l'eau
}

function fromStored(m: StoredMessage): ChatMessage {
  return {
    key: `m${m.id}`,
    role: m.role,
    content: m.content,
    model: m.model,
    mode: m.role === "assistant" ? (m.sql ? "sql" : "rag") : null,
    citations: m.citations,
    sql: m.sql,
    searchQuery: m.search_query,
    latencyMs: m.latency_ms,
    messageId: m.role === "assistant" ? m.id : null,
    report: m.report ?? null,
  };
}

let nextKey = 0;
const newKey = () => `local${nextKey++}`;

export function useConversation({
  conversationId,
  onConversationStarted,
  onAnswered,
  onUnauthorized,
}: ConversationProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const startedHere = useRef<number | null>(null); // conversation créée par la question en cours

  // Changement de conversation : on charge son historique (sauf celle qu'on vient de créer)
  useEffect(() => {
    if (conversationId !== null && conversationId === startedHere.current) return;
    abort.current?.abort();
    startedHere.current = null;
    setLoadError(null);
    if (conversationId === null) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    getConversation(conversationId)
      .then((detail) => !cancelled && setMessages(detail.history.map(fromStored)))
      .catch((error) => {
        if (cancelled) return;
        if (error instanceof ApiError && error.status === 401) onUnauthorized();
        else setLoadError(error instanceof Error ? error.message : String(error));
      });
    return () => {
      cancelled = true;
    };
  }, [conversationId, onUnauthorized]);

  const update = (key: string, change: (m: ChatMessage) => Partial<ChatMessage>) =>
    setMessages((all) => all.map((m) => (m.key === key ? { ...m, ...change(m) } : m)));

  /** Pose la question ; se termine quand la réponse est complète, en erreur ou arrêtée.
   * Renvoie true si la réponse est arrivée jusqu'au bout. */
  const ask = async (question: string, { mode, voice, onToken }: AskOptions): Promise<boolean> => {
    const answerKey = newKey();
    let complete = false;
    setBusy(true);
    setMessages((all) => [
      ...all,
      { key: newKey(), role: "user", content: question },
      { key: answerKey, role: "assistant", content: "", pending: true },
    ]);
    const controller = new AbortController();
    abort.current = controller;
    try {
      const body = { question, conversation_id: conversationId, mode, voice };
      for await (const { event: name, data } of askStream(body, controller.signal)) {
        const payload = JSON.parse(data);
        if (name === "queued") {
          update(answerKey, () => ({ queue: payload }));
        } else if (name === "meta") {
          if (conversationId === null && payload.conversation_id) {
            startedHere.current = payload.conversation_id;
            onConversationStarted(payload.conversation_id);
          }
          update(answerKey, () => ({
            queue: null,
            model: payload.model,
            mode: payload.mode,
            route: payload.route,
            citations: payload.citations,
            sql: payload.sql,
            searchQuery: payload.search_query,
            security: payload.security ?? null,
          }));
        } else if (name === "token") {
          onToken?.(payload.text);
          update(answerKey, (m) => ({ content: m.content + payload.text }));
        } else if (name === "done") {
          complete = true;
          update(answerKey, () => ({
            pending: false,
            latencyMs: payload.latency_ms,
            messageId: payload.message_id ?? null,
          }));
        } else if (name === "error") {
          update(answerKey, () => ({ pending: false, queue: null, error: payload.detail }));
        }
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        update(answerKey, () => ({ error: "Réponse interrompue." }));
      } else if (error instanceof ApiError && error.status === 401) {
        onUnauthorized();
      } else {
        const message = error instanceof Error ? error.message : String(error);
        update(answerKey, () => ({ error: message }));
      }
    } finally {
      update(answerKey, () => ({ pending: false, queue: null }));
      abort.current = null;
      setBusy(false);
      onAnswered();
    }
    return complete;
  };

  const stop = useCallback(() => abort.current?.abort(), []);

  return { messages, busy, loadError, ask, stop };
}
