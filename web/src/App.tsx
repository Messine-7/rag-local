import { useCallback, useEffect, useState } from "react";
import { ApiError, listCollections, listConversations, logout, me, warmup } from "./api";
import Administration from "./Administration";
import Chat from "./Chat";
import Dashboard from "./Dashboard";
import ImportPanel from "./ImportPanel";
import Login from "./Login";
import Semantic from "./Semantic";
import Sidebar, { type AdminPage } from "./Sidebar";
import Voice from "./Voice";
import type { Collection, ConversationSummary, User } from "./types";

const PANEL_KEY = "rag.panel"; // volet ouvert ou masqué, retenu par navigateur
const MODE_KEY = "rag.mode"; // chat écrit ou mode vocal, retenu par navigateur
type ViewMode = "chat" | "voice";
const ADMIN_TITLE: Record<AdminPage, string> = {
  admin: "Administration",
  monitoring: "Supervision",
  semantic: "Couche sémantique",
};

function initialMode(): ViewMode {
  try {
    return localStorage.getItem(MODE_KEY) === "voice" ? "voice" : "chat";
  } catch {
    return "chat";
  }
}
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
  const [imported, setImported] = useState(0); // relit la page d'administration après un import
  const [view, setView] = useState<ViewMode>(initialMode);
  // Page d'administration ouverte depuis le nom (admins), par-dessus le chat
  const [adminPage, setAdminPage] = useState<AdminPage | null>(null);

  const changeView = (next: ViewMode) => {
    setView(next);
    setAdminPage(null);
    try {
      localStorage.setItem(MODE_KEY, next);
    } catch {
      // stockage indisponible : le choix vaut pour la session
    }
  };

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

  // Modèles rechargés dès l'ouverture, et au retour sur l'onglet ou l'appli (téléphone) :
  // ils sont déchargés après une heure sans question, et le rechargement peut dépasser une
  // minute. L'API ignore les appels rapprochés ; un échec ne change rien à l'interface.
  useEffect(() => {
    if (!user) return;
    const warm = () => {
      if (document.visibilityState === "visible") warmup().catch(() => undefined);
    };
    warm();
    document.addEventListener("visibilitychange", warm);
    return () => document.removeEventListener("visibilitychange", warm);
  }, [user]);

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
    setAdminPage(null);
    if (narrow()) togglePanel(false);
  };
  // Pages d'administration : admins seulement (l'API refuse les autres, et le note)
  const page = user.is_admin ? adminPage : null;
  const title = page
    ? ADMIN_TITLE[page]
    : (conversations.find((c) => c.id === current)?.title ?? "Nouvelle conversation");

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
        onAdmin={(next) => {
          setAdminPage(next);
          if (narrow()) togglePanel(false);
        }}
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
          <div className="segmented view-switch" role="radiogroup" aria-label="Mode">
            {(
              [
                ["chat", "Chat"],
                ["voice", "Vocal"],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                role="radio"
                aria-checked={!page && view === value}
                className={!page && view === value ? "on" : ""}
                onClick={() => changeView(value)}
              >
                {label}
              </button>
            ))}
          </div>
        </header>
        {page === "admin" ? (
          <Administration
            key={imported}
            me={user}
            onImport={() => {
              // Collections créées entre-temps dans l'administration : relues avant l'import
              listCollections()
                .then(setCollections)
                .finally(() => setImporting(true));
            }}
            onUnauthorized={signedOut}
          />
        ) : page === "monitoring" ? (
          <Dashboard onUnauthorized={signedOut} />
        ) : page === "semantic" ? (
          <Semantic onUnauthorized={signedOut} />
        ) : view === "chat" ? (
          <Chat
            conversationId={current}
            onConversationStarted={(id) => setCurrent(id)}
            onAnswered={refresh}
            onUnauthorized={signedOut}
          />
        ) : (
          <Voice
            conversationId={current}
            onConversationStarted={(id) => setCurrent(id)}
            onAnswered={refresh}
            onUnauthorized={signedOut}
          />
        )}
      </main>
      {importing && (
        <ImportPanel
          collections={writable}
          onClose={() => {
            setImporting(false);
            setImported((n) => n + 1);
          }}
        />
      )}
    </div>
  );
}
