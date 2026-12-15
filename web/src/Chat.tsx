import { type FormEvent, type KeyboardEvent, useLayoutEffect, useRef, useState } from "react";
import Answer from "./Answer";
import type { AskMode } from "./types";
import { type ConversationProps, useConversation } from "./useConversation";

// Auto d'abord : le modèle choisit entre documents et base ; les deux autres forcent la source
const MODES: { value: AskMode; label: string }[] = [
  { value: "auto", label: "Auto" },
  { value: "rag", label: "Documents" },
  { value: "sql", label: "Base métier" },
];

export default function Chat(props: ConversationProps) {
  const { messages, busy, loadError, ask, stop } = useConversation(props);
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<AskMode>("auto");
  const end = useRef<HTMLDivElement>(null);

  // Avant l'affichage : sinon l'hologramme d'attente apparaît coupé le temps d'une image
  useLayoutEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const send = async (event?: FormEvent) => {
    event?.preventDefault();
    const question = input.trim();
    if (!question || busy) return;
    setInput("");
    await ask(question, { mode });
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
            <h2>Posez une question</h2>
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
            <Answer key={m.key} message={m} chat />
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
              <button type="button" onClick={stop}>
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
