// Administration (phase 8.2, admins) : documents et collections, comptes, groupes et droits
// (collections et tables de la base métier), sauvegardes (phase 8.3).
//
// Tout passe par les routes /admin de l'API, réservées aux admins et tracées au journal
// d'accès ; Postgres refuse de toute façon ces écritures à un non-admin (Row-Level Security).

import { type FormEvent, type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  addMember,
  createCollection,
  createGroup,
  createUser,
  deleteCollection,
  deleteDocument,
  deleteGroup,
  grantCollection,
  grantTable,
  listAdminCollections,
  listBackups,
  listDocuments,
  listGroups,
  listSqlTables,
  listUsers,
  removeMember,
  retryDocument,
  revokeCollection,
  revokeTable,
  setUserPassword,
  updateUser,
} from "./api";
import type {
  AdminCollection,
  AdminUser,
  BackupRun,
  DocumentInfo,
  Group,
  SqlTable,
  User,
} from "./types";

type Tab = "documents" | "users" | "groups" | "backups";
const TABS: [Tab, string][] = [
  ["documents", "Documents"],
  ["users", "Comptes"],
  ["groups", "Groupes et droits"],
  ["backups", "Sauvegardes"],
];

const STATUS: Record<DocumentInfo["status"], string> = {
  ready: "indexé",
  pending: "en attente",
  processing: "en cours",
  failed: "en échec",
};

const dateTime = (iso: string | null | undefined) =>
  iso
    ? new Date(iso).toLocaleString("fr-FR", {
        day: "2-digit",
        month: "2-digit",
        year: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";

function bytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  if (n < 1024) return `${n} o`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} Ko`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1).replace(".", ",")} Mo`;
  return `${(n / 1073741824).toFixed(2).replace(".", ",")} Go`;
}

/** Appel d'API avec message d'erreur et déconnexion sur 401. */
function useRunner(onUnauthorized: () => void) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const run = useCallback(
    async <T,>(action: () => Promise<T>): Promise<T | undefined> => {
      setBusy(true);
      setError("");
      try {
        return await action();
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) onUnauthorized();
        else setError(e instanceof Error ? e.message : String(e));
        return undefined;
      } finally {
        setBusy(false);
      }
    },
    [onUnauthorized],
  );
  return { run, error, busy, setError };
}

function Section(props: { title: string; actions?: ReactNode; children: ReactNode; hint?: string }) {
  return (
    <section className="dash-card adm-section">
      <div className="adm-head">
        <h3>{props.title}</h3>
        {props.actions}
      </div>
      {props.hint && <p className="dash-sub">{props.hint}</p>}
      {props.children}
    </section>
  );
}

function Chip(props: { children: ReactNode; onRemove?: () => void; label?: string; tone?: string }) {
  return (
    <span className={`adm-chip${props.tone ? ` ${props.tone}` : ""}`}>
      {props.children}
      {props.onRemove && (
        <button className="icon" aria-label={props.label} title={props.label} onClick={props.onRemove}>
          ×
        </button>
      )}
    </span>
  );
}

// --- Documents et collections ------------------------------------------------------------

function DocumentsTab(props: { run: Runner; onImport: () => void }) {
  const { run } = props;
  const [documents, setDocuments] = useState<DocumentInfo[] | null>(null);
  const [collections, setCollections] = useState<AdminCollection[]>([]);
  const [collection, setCollection] = useState("");
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  const [newCollection, setNewCollection] = useState("");

  const load = useCallback(async () => {
    const [docs, cols] = (await run(() => Promise.all([listDocuments(), listAdminCollections()]))) ?? [];
    if (docs) setDocuments(docs);
    if (cols) setCollections(cols);
  }, [run]);

  useEffect(() => {
    void load();
  }, [load]);

  // Ingestion en cours : relu toutes les 5 s
  const moving = documents?.some((d) => d.status === "pending" || d.status === "processing");
  useEffect(() => {
    if (!moving) return;
    const timer = window.setInterval(() => void listDocuments().then(setDocuments, () => undefined), 5000);
    return () => window.clearInterval(timer);
  }, [moving]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (documents ?? []).filter(
      (d) =>
        (!collection || d.collection === collection) &&
        (!status || d.status === status) &&
        (!q || d.filename.toLowerCase().includes(q)),
    );
  }, [documents, collection, status, query]);

  const remove = async (d: DocumentInfo) => {
    if (!window.confirm(`Supprimer « ${d.filename} » (${d.collection}), ses ${d.chunks} passages indexés et son PDF ?`))
      return;
    await run(() => deleteDocument(d.id));
    await load();
  };

  const addCollection = async (e: FormEvent) => {
    e.preventDefault();
    const name = newCollection.trim();
    if (!name) return;
    if (await run(() => createCollection(name))) {
      setNewCollection("");
      await load();
    }
  };

  return (
    <>
      <Section
        title={`Documents${documents ? ` (${documents.length})` : ""}`}
        actions={
          <button className="accent" onClick={props.onImport}>
            Importer des PDF
          </button>
        }
      >
        <div className="adm-filters">
          <input
            type="search"
            placeholder="Chercher un fichier"
            aria-label="Chercher un fichier"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select aria-label="Collection" value={collection} onChange={(e) => setCollection(e.target.value)}>
            <option value="">Toutes les collections</option>
            {collections.map((c) => (
              <option key={c.id} value={c.name}>
                {c.name}
              </option>
            ))}
          </select>
          <select aria-label="État" value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Tous les états</option>
            {Object.entries(STATUS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </div>
        {documents === null ? (
          <p className="muted">Chargement…</p>
        ) : shown.length === 0 ? (
          <p className="muted">Aucun document.</p>
        ) : (
          <div className="dash-table-wrap">
            <table className="dash-table adm-docs">
              <thead>
                <tr>
                  <th>Fichier</th>
                  <th>Collection</th>
                  <th>État</th>
                  <th className="num">Pages</th>
                  <th className="num">Passages</th>
                  <th className="num">Taille</th>
                  <th>Envoyé</th>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {shown.map((d) => (
                  <tr key={d.id}>
                    <td className="adm-file" title={d.filename}>
                      {d.filename}
                    </td>
                    <td>{d.collection}</td>
                    <td>
                      <span className={`adm-state ${d.status}`}>{STATUS[d.status]}</span>
                      {d.status === "pending" && d.ingest === "night" && (
                        <span className="muted small"> · cette nuit</span>
                      )}
                      {d.error && <div className="adm-error small">{d.error}</div>}
                    </td>
                    <td className="num">{d.pages ?? "—"}</td>
                    <td className="num">{d.chunks}</td>
                    <td className="num">{bytes(d.size_bytes)}</td>
                    <td>
                      {dateTime(d.created_at)}
                      {d.uploaded_by && <div className="muted small">{d.uploaded_by}</div>}
                    </td>
                    <td className="adm-actions">
                      {d.status === "failed" && (
                        <button className="small" onClick={() => void run(() => retryDocument(d.id)).then(load)}>
                          Relancer
                        </button>
                      )}
                      <button
                        className="icon"
                        title="Supprimer"
                        aria-label={`Supprimer ${d.filename}`}
                        disabled={d.status === "processing"}
                        onClick={() => void remove(d)}
                      >
                        ×
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section
        title="Collections"
        hint="Les droits de lecture et d'écriture se donnent par groupe (onglet « Groupes et droits ») ; une collection ne peut être supprimée que vide."
      >
        <div className="adm-list">
          {collections.map((c) => (
            <div key={c.id} className="adm-list-row">
              <strong>{c.name}</strong>
              <span className="muted">
                {c.documents} document{c.documents > 1 ? "s" : ""}
              </span>
              <button
                className="icon"
                title={c.documents ? "Supprimer d'abord ses documents" : "Supprimer"}
                aria-label={`Supprimer la collection ${c.name}`}
                disabled={c.documents > 0}
                onClick={() => {
                  if (window.confirm(`Supprimer la collection « ${c.name} » ?`))
                    void run(() => deleteCollection(c.id)).then(load);
                }}
              >
                ×
              </button>
            </div>
          ))}
        </div>
        <form className="adm-inline" onSubmit={(e) => void addCollection(e)}>
          <input
            placeholder="Nouvelle collection"
            aria-label="Nom de la nouvelle collection"
            maxLength={100}
            value={newCollection}
            onChange={(e) => setNewCollection(e.target.value)}
          />
          <button type="submit" disabled={!newCollection.trim()}>
            Créer
          </button>
        </form>
      </Section>
    </>
  );
}

// --- Comptes ---------------------------------------------------------------------------

function UsersTab(props: { run: Runner; me: User }) {
  const { run, me } = props;
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [form, setForm] = useState({ username: "", password: "", is_admin: false });
  const [passwordFor, setPasswordFor] = useState<AdminUser | null>(null);
  const [password, setPassword] = useState("");
  const [done, setDone] = useState("");

  const load = useCallback(async () => {
    const list = await run(listUsers);
    if (list) setUsers(list);
  }, [run]);
  useEffect(() => {
    void load();
  }, [load]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    const created = await run(() =>
      createUser(form.username.trim(), form.password || null, form.is_admin),
    );
    if (created) {
      setDone(`Compte ${created.username} créé.`);
      setForm({ username: "", password: "", is_admin: false });
      await load();
    }
  };

  const patch = async (u: AdminUser, change: { is_admin?: boolean; disabled?: boolean }) => {
    if (await run(() => updateUser(u.id, change))) await load();
  };

  const savePassword = async (e: FormEvent) => {
    e.preventDefault();
    if (!passwordFor) return;
    const target = passwordFor;
    // 204 sans corps : true marque le succès (une erreur est déjà affichée)
    if (await run(() => setUserPassword(target.id, password).then(() => true))) {
      setPassword("");
      setPasswordFor(null);
      setDone(`Mot de passe de ${target.username} changé ; ses sessions ouvertes sont fermées.`);
    }
  };

  return (
    <>
      <Section title="Nouveau compte" hint="Sans mot de passe, le compte ne sert qu'avec une clé API (scripts).">
        <form className="adm-form" onSubmit={(e) => void create(e)}>
          <label>
            <span>Identifiant</span>
            <input
              required
              pattern="[a-z0-9][a-z0-9._\-]{1,63}"
              title="minuscules, chiffres, « . _ - », 2 à 64 caractères"
              value={form.username}
              onChange={(e) => setForm({ ...form, username: e.target.value.toLowerCase() })}
              autoComplete="off"
            />
          </label>
          <label>
            <span>Mot de passe (10 caractères au moins)</span>
            <input
              type="password"
              minLength={10}
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
              autoComplete="new-password"
            />
          </label>
          <label className="adm-check">
            <input
              type="checkbox"
              checked={form.is_admin}
              onChange={(e) => setForm({ ...form, is_admin: e.target.checked })}
            />
            Administrateur
          </label>
          <button type="submit" className="accent" disabled={!form.username}>
            Créer le compte
          </button>
        </form>
        {done && <p className="adm-done">{done}</p>}
      </Section>

      {passwordFor && (
        <Section title={`Nouveau mot de passe pour ${passwordFor.username}`}>
          <form className="adm-inline" onSubmit={(e) => void savePassword(e)}>
            <input
              type="password"
              required
              minLength={10}
              autoFocus
              aria-label="Nouveau mot de passe"
              placeholder="10 caractères au moins"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button type="button" onClick={() => setPasswordFor(null)}>
              Annuler
            </button>
            <button type="submit" className="accent">
              Enregistrer
            </button>
          </form>
        </Section>
      )}

      <Section title={`Comptes${users ? ` (${users.length})` : ""}`}>
        {users === null ? (
          <p className="muted">Chargement…</p>
        ) : (
          <div className="dash-table-wrap">
            <table className="dash-table">
              <thead>
                <tr>
                  <th>Identifiant</th>
                  <th>Rôle</th>
                  <th>Groupes</th>
                  <th>Créé</th>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {users.map((u) => {
                  const self = u.id === me.id;
                  return (
                    <tr key={u.id} className={u.disabled ? "adm-off" : ""}>
                      <td>
                        <strong>{u.username}</strong>
                        {self && <span className="muted small"> (vous)</span>}
                        {u.disabled && <div className="adm-error small">désactivé</div>}
                      </td>
                      <td>{u.is_admin ? <Chip tone="strong">admin</Chip> : "utilisateur"}</td>
                      <td>{u.groups.length ? u.groups.join(", ") : <span className="muted">aucun</span>}</td>
                      <td>{dateTime(u.created_at)}</td>
                      <td className="adm-actions">
                        <button className="small" onClick={() => setPasswordFor(u)}>
                          Mot de passe
                        </button>
                        <button
                          className="small"
                          disabled={self}
                          title={self ? "Pas sur son propre compte" : undefined}
                          onClick={() => void patch(u, { is_admin: !u.is_admin })}
                        >
                          {u.is_admin ? "Retirer admin" : "Rendre admin"}
                        </button>
                        <button
                          className="small"
                          disabled={self}
                          title={self ? "Pas sur son propre compte" : undefined}
                          onClick={() => {
                            if (u.disabled || window.confirm(`Désactiver ${u.username} ? Ses sessions et clés API seront refusées.`))
                              void patch(u, { disabled: !u.disabled });
                          }}
                        >
                          {u.disabled ? "Réactiver" : "Désactiver"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </>
  );
}

// --- Groupes et droits -------------------------------------------------------------------

function GroupCard(props: {
  group: Group;
  users: AdminUser[];
  collections: AdminCollection[];
  tables: SqlTable[];
  run: Runner;
  onChange: (g: Group | null) => void;
}) {
  const { group: g, run } = props;
  const [collection, setCollection] = useState("");
  const [permission, setPermission] = useState<"read" | "write">("read");
  const userId = (name: string) => props.users.find((u) => u.username === name)?.id;
  const apply = async (action: () => Promise<Group>) => {
    const updated = await run(action);
    if (updated) props.onChange(updated);
  };
  const others = props.users.filter((u) => !g.members.includes(u.username));
  const freeCollections = props.collections.filter((c) => !g.collections.some((x) => x.collection_id === c.id));
  const freeTables = props.tables.filter((t) => t.ready && !g.tables.includes(t.table));

  return (
    <section className="dash-card adm-group">
      <div className="adm-head">
        <h3>{g.name}</h3>
        <button
          className="link small"
          onClick={() => {
            if (window.confirm(`Supprimer le groupe « ${g.name} » ? Ses membres perdent les droits qu'il donnait.`))
              void run(() => deleteGroup(g.id)).then(() => props.onChange(null));
          }}
        >
          Supprimer le groupe
        </button>
      </div>

      <h4>Membres</h4>
      <div className="adm-chips">
        {g.members.length === 0 && <span className="muted small">aucun</span>}
        {g.members.map((m) => (
          <Chip
            key={m}
            label={`Retirer ${m} du groupe`}
            onRemove={() => {
              const id = userId(m);
              if (id) void apply(() => removeMember(g.id, id));
            }}
          >
            {m}
          </Chip>
        ))}
        {others.length > 0 && (
          <select
            aria-label={`Ajouter un membre à ${g.name}`}
            value=""
            onChange={(e) => void apply(() => addMember(g.id, Number(e.target.value)))}
          >
            <option value="">+ membre</option>
            {others.map((u) => (
              <option key={u.id} value={u.id}>
                {u.username}
              </option>
            ))}
          </select>
        )}
      </div>

      <h4>Collections (documents)</h4>
      <div className="adm-chips">
        {g.collections.length === 0 && <span className="muted small">aucune</span>}
        {g.collections.map((c) => (
          <Chip
            key={c.collection_id}
            tone={c.permission === "write" ? "strong" : undefined}
            label={`Retirer le droit sur ${c.collection}`}
            onRemove={() => void apply(() => revokeCollection(g.id, c.collection_id))}
          >
            {c.collection} · {c.permission === "write" ? "écriture" : "lecture"}
          </Chip>
        ))}
      </div>
      {freeCollections.length > 0 && (
        <div className="adm-inline">
          <select aria-label="Collection" value={collection} onChange={(e) => setCollection(e.target.value)}>
            <option value="">Collection…</option>
            {freeCollections.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          <select
            aria-label="Droit"
            value={permission}
            onChange={(e) => setPermission(e.target.value as "read" | "write")}
          >
            <option value="read">lecture</option>
            <option value="write">lecture et envoi de PDF</option>
          </select>
          <button
            disabled={!collection}
            onClick={() => {
              void apply(() => grantCollection(g.id, Number(collection), permission));
              setCollection("");
            }}
          >
            Donner
          </button>
        </div>
      )}

      <h4>Tables de la base métier (questions SQL)</h4>
      <div className="adm-chips">
        {g.tables.length === 0 && <span className="muted small">aucune</span>}
        {g.tables.map((t) => (
          <Chip key={t} label={`Retirer la table ${t}`} onRemove={() => void apply(() => revokeTable(g.id, t))}>
            {t}
          </Chip>
        ))}
        {freeTables.length > 0 && (
          <select
            aria-label={`Donner une table à ${g.name}`}
            value=""
            onChange={(e) => void apply(() => grantTable(g.id, e.target.value))}
          >
            <option value="">+ table</option>
            {freeTables.map((t) => (
              <option key={t.table} value={t.table}>
                {t.table}
              </option>
            ))}
          </select>
        )}
      </div>
    </section>
  );
}

function GroupsTab(props: { run: Runner }) {
  const { run } = props;
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [collections, setCollections] = useState<AdminCollection[]>([]);
  const [tables, setTables] = useState<SqlTable[]>([]);
  const [name, setName] = useState("");

  const load = useCallback(async () => {
    const all = await run(() => Promise.all([listGroups(), listUsers(), listAdminCollections()]));
    if (all) {
      setGroups(all[0]);
      setUsers(all[1]);
      setCollections(all[2]);
    }
    // Base métier absente : la gestion des collections reste possible
    listSqlTables().then(setTables, () => setTables([]));
  }, [run]);
  useEffect(() => {
    void load();
  }, [load]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    const created = await run(() => createGroup(name.trim()));
    if (created) {
      setName("");
      setGroups((gs) => [...(gs ?? []), created].sort((a, b) => a.name.localeCompare(b.name)));
    }
  };

  return (
    <>
      <Section
        title="Groupes"
        hint="Un compte a les droits de tous ses groupes. Les admins voient tout, sans groupe."
      >
        <form className="adm-inline" onSubmit={(e) => void create(e)}>
          <input
            placeholder="Nouveau groupe"
            aria-label="Nom du nouveau groupe"
            maxLength={100}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <button type="submit" disabled={!name.trim()}>
            Créer
          </button>
        </form>
      </Section>
      {groups === null ? (
        <p className="muted">Chargement…</p>
      ) : (
        <div className="dash-grid-cards two">
          {groups.map((g) => (
            <GroupCard
              key={g.id}
              group={g}
              users={users}
              collections={collections}
              tables={tables}
              run={run}
              onChange={(updated) =>
                setGroups((gs) =>
                  (gs ?? []).flatMap((x) => (x.id !== g.id ? [x] : updated ? [updated] : [])),
                )
              }
            />
          ))}
        </div>
      )}
    </>
  );
}

// --- Sauvegardes -------------------------------------------------------------------------

function BackupsTab(props: { run: Runner }) {
  const { run } = props;
  const [runs, setRuns] = useState<BackupRun[] | null>(null);
  useEffect(() => {
    void run(listBackups).then((r) => r && setRuns(r));
  }, [run]);
  const lastOk = runs?.find((r) => r.ok);

  return (
    <>
      <Section
        title="Sauvegardes"
        hint="Chaque nuit à 00:30 : les deux bases (pg_dump, relu avant d'être gardé) et les nouveaux PDF, sur un autre disque. Dumps gardés 14 jours, plus celui du 1er de chaque mois pendant un an."
      >
        {runs === null ? (
          <p className="muted">Chargement…</p>
        ) : runs.length === 0 ? (
          <p className="adm-error">
            Aucune sauvegarde pour l'instant. Sur le PC fixe, dans WSL : bash deploy/install-backup-timer.sh
          </p>
        ) : (
          <>
            <div className="dash-stats">
              <div className="dash-stat">
                <span className="dash-stat-value">{lastOk ? dateTime(lastOk.finished_at) : "—"}</span>
                <span className="dash-stat-label">dernière réussie</span>
              </div>
              <div className="dash-stat">
                <span className="dash-stat-value">{bytes(lastOk?.detail.total_bytes)}</span>
                <span className="dash-stat-label">taille (bases + PDF)</span>
              </div>
              <div className="dash-stat">
                <span className="dash-stat-value">{lastOk?.detail.pdf_count ?? "—"}</span>
                <span className="dash-stat-label">PDF sauvegardés</span>
              </div>
            </div>
            <p className="dash-sub">Destination : {runs[0].target}</p>
            <div className="dash-table-wrap">
              <table className="dash-table">
                <thead>
                  <tr>
                    <th>Début</th>
                    <th>État</th>
                    <th className="num">Durée</th>
                    <th className="num">Base RAG</th>
                    <th className="num">Base métier</th>
                    <th className="num">PDF (nouveaux)</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.id}>
                      <td>{dateTime(r.started_at)}</td>
                      <td>
                        <span className={`adm-state ${r.ok ? "ready" : r.ok === false ? "failed" : "processing"}`}>
                          {r.ok ? "réussie" : r.ok === false ? "en échec" : "en cours ou interrompue"}
                        </span>
                        {r.detail.error && <div className="adm-error small">{r.detail.error}</div>}
                      </td>
                      <td className="num">{r.detail.seconds !== undefined ? `${r.detail.seconds} s` : "—"}</td>
                      <td className="num">{bytes(r.detail.rag_bytes)}</td>
                      <td className="num">{bytes(r.detail.metier_bytes)}</td>
                      <td className="num">
                        {r.detail.pdf_count ?? "—"}
                        {r.detail.pdf_copied ? ` (+${r.detail.pdf_copied})` : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        <p className="dash-sub">
          Vérifier qu'une sauvegarde se restaure, sans toucher au service : bash deploy/restore-check.sh
          (README, « Sauvegardes »).
        </p>
      </Section>
    </>
  );
}

// --- Page ----------------------------------------------------------------------------------

type Runner = <T>(action: () => Promise<T>) => Promise<T | undefined>;

export default function Administration(props: {
  me: User;
  onImport: () => void;
  onUnauthorized: () => void;
}) {
  const [tab, setTab] = useState<Tab>("documents");
  const { run, error, setError } = useRunner(props.onUnauthorized);

  return (
    <section className="dash adm">
      <div className="dash-filters">
        <div className="segmented adm-tabs" role="tablist" aria-label="Administration">
          {TABS.map(([value, label]) => (
            <button
              key={value}
              role="tab"
              aria-selected={tab === value}
              className={tab === value ? "on" : ""}
              onClick={() => {
                setError("");
                setTab(value);
              }}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {tab === "documents" && <DocumentsTab run={run} onImport={props.onImport} />}
      {tab === "users" && <UsersTab run={run} me={props.me} />}
      {tab === "groups" && <GroupsTab run={run} />}
      {tab === "backups" && <BackupsTab run={run} />}
    </section>
  );
}
