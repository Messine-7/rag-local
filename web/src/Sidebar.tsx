import { useEffect, useMemo, useRef, useState } from "react";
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
  onAdmin: (page: AdminPage) => void; // admins : supervision, couche sémantique
}

export type AdminPage = "admin" | "monitoring" | "semantic";
const ADMIN_PAGES: [AdminPage, string, string][] = [
  ["admin", "Administration", "documents, comptes, groupes et droits, sauvegardes"],
  ["monitoring", "Supervision", "système, questions, erreurs, tentatives interdites"],
  ["semantic", "Couche sémantique", "vocabulaire et descriptions : base métier, Archivizai"],
];

const dateFormat = new Intl.DateTimeFormat("fr-FR", { day: "numeric", month: "short" });

/** Minuscules, sans accents : « Résumé » se trouve en tapant « resume ». */
export const normalize = (text: string) =>
  text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

export default function Sidebar(props: Props) {
  const { user, conversations, current, canImport } = props;
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState(false);
  const footer = useRef<HTMLElement>(null);

  // Menu d'administration : fermé par Échap ou par un clic ailleurs
  useEffect(() => {
    if (!menu) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !footer.current?.contains(event.target as Node))
        setMenu(false);
    };
    window.addEventListener("keydown", close);
    window.addEventListener("pointerdown", close);
    return () => {
      window.removeEventListener("keydown", close);
      window.removeEventListener("pointerdown", close);
    };
  }, [menu]);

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
        <span className="brand">
          <img className="brand-logo" src={`${import.meta.env.BASE_URL}icone.svg`} alt="" width={28} height={28} />
          RAG local
        </span>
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

      <footer className="sidebar-footer" ref={footer}>
        {user.is_admin ? (
          <button
            className="who who-button"
            aria-haspopup="menu"
            aria-expanded={menu}
            title="Administration"
            onClick={() => setMenu(!menu)}
          >
            <span className="who-name">{user.username}</span>
            <span className="badge">admin</span>
            <svg aria-hidden className="who-caret" viewBox="0 0 10 6" width="10" height="6">
              <path d="M1 5l4-4 4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        ) : (
          <span className="who">{user.username}</span>
        )}
        {menu && (
          <div className="admin-menu" role="menu" aria-label="Administration">
            {ADMIN_PAGES.map(([page, label, hint]) => (
              <button
                key={page}
                role="menuitem"
                onClick={() => {
                  setMenu(false);
                  props.onAdmin(page);
                }}
              >
                <strong>{label}</strong>
                <span>{hint}</span>
              </button>
            ))}
          </div>
        )}
        <button className="link" onClick={props.onLogout}>
          Se déconnecter
        </button>
      </footer>
    </aside>
  );
}
