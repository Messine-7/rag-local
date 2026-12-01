import { useCallback, useEffect, useState } from "react";
import { ApiError, listCollections, listConversations, logout, me } from "./api";
import Chat from "./Chat";
import ImportPanel from "./ImportPanel";
import Login from "./Login";
import Sidebar from "./Sidebar";
import type { Collection, ConversationSummary, User } from "./types";

const PANEL_KEY = "rag.panel"; // volet ouvert ou masqué, retenu par navigateur
const narrow = () => window.matchMedia("(max-width: 760px)").matches;

function initialPanel(): boolean {
  if (narrow()) return false; // téléphone : le volet passe par-dessus, fermé au départ
  try {
    return localStorage.getItem(PANEL_KEY) !== "closed";
  } catch {
    return true;
  }
}

export default function App() {
  // undefined : on ne sait pas encore ; null : pas connecté
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [current, setCurrent] = useState<number | null>(null);
  const [panelOpen, setPanelOpen] = useState(initialPanel);
  const [importing, setImporting] = useState(false);

  useEffect(() => {
    me()
      .then(setUser)
      .catch(() => setUser(null));
  }, []);

  const signedOut = useCallback(() => {
    setUser(null);
    setCurrent(null);
    setConversations([]);
  }, []);

  const refresh = useCallback(async () => {
    try {
      setConversations(await listConversations());
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) signedOut();
    }
  }, [signedOut]);

  useEffect(() => {
    if (!user) return;
    void refresh();
    listCollections()
      .then(setCollections)
      .catch(() => setCollections([]));
  }, [user, refresh]);

  const togglePanel = (open: boolean) => {
    setPanelOpen(open);
    if (!narrow()) {
      try {
        localStorage.setItem(PANEL_KEY, open ? "open" : "closed");
      } catch {
        // stockage indisponible (navigation privée) : le choix vaut pour la session
      }
    }
  };

  if (user === undefined) return <div className="splash">Chargement…</div>;
  if (user === null) return <Login onLoggedIn={setUser} />;

  const writable = collections.filter((c) => c.permission === "write");
  const select = (id: number | null) => {
    setCurrent(id);
    if (narrow()) togglePanel(false);
  };
  const title = conversations.find((c) => c.id === current)?.title ?? "Nouvelle conversation";

  return (
    <div className={`layout${panelOpen ? " panel-open" : ""}`}>
      <Sidebar
        user={user}
        conversations={conversations}
        current={current}
        canImport={writable.length > 0}
        onSelect={select}
        onDeleted={(id) => {
          if (id === current) setCurrent(null);
          void refresh();
        }}
        onImport={() => setImporting(true)}
        onClose={() => togglePanel(false)}
        onLogout={async () => {
          await logout().catch(() => undefined);
          signedOut();
        }}
      />
      <div className="scrim" onClick={() => togglePanel(false)} aria-hidden />
      <main className="main">
        <header className="topbar">
          {!panelOpen && (
            <button
              className="icon panel-toggle"
              onClick={() => togglePanel(true)}
              aria-label="Afficher le volet"
              title="Afficher le volet"
            >
              ☰
            </button>
          )}
          <h1 className="topbar-title">{title}</h1>
        </header>
        <Chat
          conversationId={current}
          onConversationStarted={(id) => setCurrent(id)}
          onAnswered={refresh}
          onUnauthorized={signedOut}
        />
      </main>
      {importing && <ImportPanel collections={writable} onClose={() => setImporting(false)} />}
    </div>
  );
}
