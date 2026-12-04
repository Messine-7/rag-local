import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { ApiError, askStream, getConversation } from "./api";
import Answer from "./Answer";
import Hologramme from "./Hologramme";
import type { AskMode, ChatMessage, StoredMessage } from "./types";

interface Props {
  conversationId: number | null;
  onConversationStarted: (id: number) => void;
  onAnswered: () => void;
  onUnauthorized: () => void;
}

// Auto d'abord : le modèle choisit entre documents et base ; les deux autres forcent la source
const MODES: { value: AskMode; label: string }[] = [
  { value: "auto", label: "Auto" },
  { value: "rag", label: "Documents" },
  { value: "sql", label: "Base métier" },
];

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
  };
}

let nextKey = 0;
const newKey = () => `local${nextKey++}`;

export default function Chat({
  conversationId,
  onConversationStarted,
  onAnswered,
  onUnauthorized,
}: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<AskMode>("auto");
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const startedHere = useRef<number | null>(null); // conversation créée par la question en cours
  const end = useRef<HTMLDivElement>(null);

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

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const update = (key: string, change: (m: ChatMessage) => Partial<ChatMessage>) =>
    setMessages((all) => all.map((m) => (m.key === key ? { ...m, ...change(m) } : m)));

  const send = async (event?: FormEvent) => {
    event?.preventDefault();
    const question = input.trim();
    if (!question || busy) return;
    const answerKey = newKey();
    setInput("");
    setBusy(true);
    setMessages((all) => [
      ...all,
      { key: newKey(), role: "user", content: question },
      { key: answerKey, role: "assistant", content: "", pending: true },
    ]);
    const controller = new AbortController();
    abort.current = controller;
    try {
      const body = { question, conversation_id: conversationId, mode };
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
          }));
        } else if (name === "token") {
          update(answerKey, (m) => ({ content: m.content + payload.text }));
        } else if (name === "done") {
          update(answerKey, () => ({ pending: false, latencyMs: payload.latency_ms }));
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
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  return (
    <section className="chat">
      <div className="messages">
        {messages.length === 0 && !loadError && (
          <div className="empty">
            <h2 className="sr-only">Posez une question</h2>
            <Hologramme carre fond={false} className="holo" style={{ width: "min(360px, 70vw, 48vh)" }} />
            <p className="muted">
              <strong>Auto</strong> : le modèle choisit entre vos PDF et la base métier.{" "}
              <strong>Documents</strong> : réponse tirée de vos PDF, avec les sources.{" "}
              <strong>Base métier</strong> : réponse calculée par une requête SQL.
            </p>
          </div>
        )}
        {loadError && <p className="error">{loadError}</p>}
        {messages.map((m) =>
          m.role === "user" ? (
            <div key={m.key} className="question">
              {m.content}
            </div>
          ) : (
            <Answer key={m.key} message={m} />
          ),
        )}
        <div ref={end} />
      </div>
      <form className="composer" onSubmit={send}>
        <div className="composer-inner">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Votre question… (Entrée pour envoyer, Maj+Entrée pour aller à la ligne)"
            rows={2}
            aria-label="Question"
          />
          <div className="composer-actions">
            <select value={mode} onChange={(e) => setMode(e.target.value as AskMode)} aria-label="Source">
              {MODES.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
            {busy ? (
              <button type="button" onClick={() => abort.current?.abort()}>
                Arrêter
              </button>
            ) : (
              <button type="submit" className="accent" disabled={!input.trim()}>
                Envoyer
              </button>
            )}
          </div>
        </div>
      </form>
    </section>
  );
}
