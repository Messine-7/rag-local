import { useMemo, useState } from "react";
import { deleteConversation } from "./api";
import type { ConversationSummary, User } from "./types";

interface Props {
  user: User;
  conversations: ConversationSummary[];
  current: number | null;
  canImport: boolean;
  onSelect: (id: number | null) => void;
  onDeleted: (id: number) => void;
  onImport: () => void;
  onClose: () => void;
  onLogout: () => void;
}

const dateFormat = new Intl.DateTimeFormat("fr-FR", { day: "numeric", month: "short" });

/** Minuscules, sans accents : « Résumé » se trouve en tapant « resume ». */
export const normalize = (text: string) =>
  text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

export default function Sidebar(props: Props) {
  const { user, conversations, current, canImport } = props;
  const [query, setQuery] = useState("");

  const shown = useMemo(() => {
    const words = normalize(query).split(/\s+/).filter(Boolean);
    if (words.length === 0) return conversations;
    return conversations.filter((c) => words.every((w) => normalize(c.title).includes(w)));
  }, [conversations, query]);

  const remove = async (conversation: ConversationSummary) => {
    if (!window.confirm(`Supprimer la conversation « ${conversation.title} » ?`)) return;
    await deleteConversation(conversation.id);
    props.onDeleted(conversation.id);
  };

  return (
    <aside className="sidebar" aria-label="Volet des conversations">
      <header className="sidebar-head">
        <span className="brand">RAG local</span>
        <button className="icon" onClick={props.onClose} aria-label="Masquer le volet" title="Masquer le volet">
          «
        </button>
      </header>

      <div className="sidebar-actions">
        <button className="tile" onClick={() => props.onSelect(null)}>
          <span className="tile-icon" aria-hidden>
            +
          </span>
          Nouvelle conversation
        </button>
        {canImport && (
          <button className="tile" onClick={props.onImport}>
            <span className="tile-icon" aria-hidden>
              ↑
            </span>
            Importer des documents
          </button>
        )}
      </div>

      <label className="search">
        <span className="sr-only">Chercher une conversation</span>
        <input
          type="search"
          placeholder="Chercher une conversation"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>

      <nav className="conversations" aria-label="Conversations">
        {shown.length === 0 && (
          <p className="muted small empty-list">
            {conversations.length === 0 ? "Aucune conversation." : "Aucun résultat."}
          </p>
        )}
        {shown.map((c) => (
          <div key={c.id} className={`conversation${c.id === current ? " active" : ""}`}>
            <button className="conversation-open" onClick={() => props.onSelect(c.id)} title={c.title}>
              <span className="conversation-title">{c.title}</span>
              <span className="conversation-date">{dateFormat.format(new Date(c.updated_at))}</span>
            </button>
            <button
              className="icon delete"
              aria-label={`Supprimer « ${c.title} »`}
              title="Supprimer"
              onClick={() => void remove(c)}
            >
              ×
            </button>
          </div>
        ))}
      </nav>

      <footer className="sidebar-footer">
        <span className="who">
          {user.username}
          {user.is_admin && <span className="badge">admin</span>}
        </span>
        <button className="link" onClick={props.onLogout}>
          Se déconnecter
        </button>
      </footer>
    </aside>
  );
}
