// Couche sémantique (phase 8.5, admins), une page par base : métier et archivizai. Ce qu'on ajoute au schéma pour
// que le modèle parle le langage de l'entreprise.
//
// - Vocabulaire : synonymes, indicateurs, jointures recommandées, règles. Une entrée qui
//   cite des tables n'est montrée qu'à ceux qui peuvent interroger toutes ces tables.
// - Descriptions : remplacent celles de la base métier (vide : retour à l'originale).
// - Aperçu : le schéma et la couche tels que les reçoit le modèle qui écrit le SQL.

import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  addSemanticEntry,
  deleteSemanticEntry,
  getSemantic,
  getSemanticPreview,
  setSemanticDescription,
  type SemanticEntryInput,
  updateSemanticEntry,
} from "./api";
import type { SemanticEntry, SemanticKind, SemanticLayer, SemanticSource, SemanticTable } from "./types";

const KINDS: { kind: SemanticKind; label: string; hint: string; term: string; definition: string }[] = [
  {
    kind: "synonym",
    label: "Synonymes",
    hint: "Les mots de l'entreprise et ce qu'ils désignent dans la base.",
    term: "écoute, morceau…",
    definition: "un titre vendu (table invoice_line)",
  },
  {
    kind: "metric",
    label: "Indicateurs",
    hint: "Les calculs à appliquer tels quels.",
    term: "chiffre d'affaires",
    definition: "sum(invoice.total)",
  },
  {
    kind: "join",
    label: "Jointures",
    hint: "Les chemins recommandés entre tables.",
    term: "titre → artiste",
    definition: "track.album_id = album.album_id puis album.artist_id = artist.artist_id",
  },
  {
    kind: "rule",
    label: "Règles",
    hint: "Les conventions à respecter dans chaque requête.",
    term: "l'année dernière",
    definition: "l'année civile précédente (du 1er janvier au 31 décembre)",
  },
];
const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.kind, k.label])) as Record<SemanticKind, string>;

const EMPTY: SemanticEntryInput = { kind: "synonym", term: "", definition: "", tables: [] };

type Draft = SemanticEntryInput & { id?: number };

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

// --- Formulaire d'une entrée --------------------------------------------------------------

function EntryForm(props: {
  draft: Draft;
  tables: string[];
  busy: boolean;
  onCancel: () => void;
  onSave: (draft: Draft) => void;
}) {
  const [draft, setDraft] = useState(props.draft);
  const kind = KINDS.find((k) => k.kind === draft.kind) ?? KINDS[0];
  const toggle = (table: string) =>
    setDraft({
      ...draft,
      tables: draft.tables.includes(table)
        ? draft.tables.filter((t) => t !== table)
        : [...draft.tables, table].sort(),
    });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    props.onSave(draft);
  };

  return (
    <form className="sem-form dash-card" onSubmit={submit}>
      <h3>{draft.id ? "Modifier l'entrée" : "Nouvelle entrée"}</h3>
      <label>
        <span>Type</span>
        <select
          value={draft.kind}
          onChange={(e) => setDraft({ ...draft, kind: e.target.value as SemanticKind })}
        >
          {KINDS.map((k) => (
            <option key={k.kind} value={k.kind}>
              {k.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span>Terme</span>
        <input
          required
          maxLength={200}
          value={draft.term}
          placeholder={kind.term}
          onChange={(e) => setDraft({ ...draft, term: e.target.value })}
          autoFocus
        />
      </label>
      <label>
        <span>Définition</span>
        <textarea
          required
          maxLength={2000}
          rows={3}
          value={draft.definition}
          placeholder={kind.definition}
          onChange={(e) => setDraft({ ...draft, definition: e.target.value })}
        />
      </label>
      <fieldset>
        <legend>
          Tables concernées{" "}
          <span className="muted small">
            (l'entrée n'est montrée qu'à ceux qui peuvent interroger toutes ces tables ; aucune :
            à tous)
          </span>
        </legend>
        <div className="sem-chips">
          {props.tables.map((t) => (
            <label key={t} className={draft.tables.includes(t) ? "on" : ""}>
              <input type="checkbox" checked={draft.tables.includes(t)} onChange={() => toggle(t)} />
              {t}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="sem-actions">
        <button type="button" onClick={props.onCancel} disabled={props.busy}>
          Annuler
        </button>
        <button type="submit" className="accent" disabled={props.busy}>
          Enregistrer
        </button>
      </div>
    </form>
  );
}

// --- Description éditable (table ou colonne) ----------------------------------------------

function Description(props: {
  label: string;
  original: string | null;
  value: string | null;
  onSave: (text: string) => Promise<void>;
}) {
  const overridden = props.value !== props.original;
  const current = overridden ? (props.value ?? "") : "";
  const [text, setText] = useState(current);
  const [busy, setBusy] = useState(false);
  useEffect(() => setText(current), [current]);
  const dirty = text.trim() !== current;

  const save = async (value: string) => {
    setBusy(true);
    try {
      await props.onSave(value);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`sem-desc${overridden ? " overridden" : ""}`}>
      <input
        aria-label={props.label}
        value={text}
        maxLength={1000}
        placeholder={props.original ?? "Aucune description dans la base"}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && dirty) void save(text);
          if (e.key === "Escape") setText(current);
        }}
      />
      {dirty ? (
        <button className="small" disabled={busy} onClick={() => void save(text)}>
          Enregistrer
        </button>
      ) : (
        overridden && (
          <button
            className="link small"
            disabled={busy}
            title={props.original ? `Revenir à : ${props.original}` : "Supprimer la description"}
            onClick={() => void save("")}
          >
            Rétablir
          </button>
        )
      )}
    </div>
  );
}

function TableCard(props: {
  table: SemanticTable;
  onDescribe: (table: string, column: string, text: string) => Promise<void>;
}) {
  const t = props.table;
  const changed = t.columns.filter((c) => c.description !== c.original).length + (t.description !== t.original ? 1 : 0);
  return (
    <details className="sem-table dash-card">
      <summary>
        <strong>{t.name}</strong>
        <span className="muted small">
          {t.columns.length} colonnes
          {changed > 0 && ` · ${changed} description${changed > 1 ? "s" : ""} modifiée${changed > 1 ? "s" : ""}`}
          {!t.ready && " · pas encore interrogeable"}
        </span>
      </summary>
      <Description
        label={`Description de la table ${t.name}`}
        original={t.original}
        value={t.description}
        onSave={(text) => props.onDescribe(t.name, "", text)}
      />
      <table className="dash-table">
        <thead>
          <tr>
            <th>Colonne</th>
            <th>Type</th>
            <th>Description montrée au modèle</th>
          </tr>
        </thead>
        <tbody>
          {t.columns.map((c) => (
            <tr key={c.name}>
              <td>
                <code>{c.name}</code>
              </td>
              <td className="muted">{c.type}</td>
              <td>
                <Description
                  label={`Description de ${t.name}.${c.name}`}
                  original={c.original}
                  value={c.description}
                  onSave={(text) => props.onDescribe(t.name, c.name, text)}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

// --- Page ---------------------------------------------------------------------------------

const SOURCES: { source: SemanticSource; label: string }[] = [
  { source: "metier", label: "Base métier" },
  { source: "archivizai", label: "Archivizai" },
];

export default function Semantic({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [source, setSource] = useState<SemanticSource>("metier");
  return (
    <section className="dash sem">
      <div className="segmented sem-source" role="radiogroup" aria-label="Base décrite">
        {SOURCES.map((s) => (
          <button
            key={s.source}
            role="radio"
            aria-checked={source === s.source}
            className={source === s.source ? "on" : ""}
            onClick={() => setSource(s.source)}
          >
            {s.label}
          </button>
        ))}
      </div>
      {/* key : chaque base a son propre état (formulaire, filtre, aperçu) */}
      <SemanticPage key={source} source={source} onUnauthorized={onUnauthorized} />
    </section>
  );
}

function SemanticPage(props: { source: SemanticSource; onUnauthorized: () => void }) {
  const { source, onUnauthorized } = props;
  const [layer, setLayer] = useState<SemanticLayer | null>(null);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("");
  const [preview, setPreview] = useState<{ schema: string; semantic: string } | null>(null);

  const fail = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) onUnauthorized();
      else setError(message(e));
    },
    [onUnauthorized],
  );

  useEffect(() => {
    getSemantic(source).then(setLayer, fail);
  }, [source, fail]);

  const tableNames = useMemo(() => (layer?.tables ?? []).map((t) => t.name), [layer]);
  const shownTables = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!layer || !q) return layer?.tables ?? [];
    return layer.tables.filter(
      (t) => t.name.includes(q) || t.columns.some((c) => c.name.includes(q)),
    );
  }, [layer, filter]);

  const refreshPreview = () => {
    if (preview) getSemanticPreview(source).then(setPreview, fail);
  };

  const save = async (d: Draft) => {
    setBusy(true);
    setError("");
    try {
      const input: SemanticEntryInput = {
        kind: d.kind,
        term: d.term,
        definition: d.definition,
        tables: d.tables,
      };
      const saved = d.id ? await updateSemanticEntry(source, d.id, input) : await addSemanticEntry(source, input);
      setLayer((l) =>
        l && {
          ...l,
          entries: d.id ? l.entries.map((e) => (e.id === d.id ? saved : e)) : [...l.entries, saved],
        },
      );
      setDraft(null);
      refreshPreview();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  };

  const remove = async (entry: SemanticEntry) => {
    if (!window.confirm(`Supprimer « ${entry.term} » (${KIND_LABEL[entry.kind]}) ?`)) return;
    setError("");
    try {
      await deleteSemanticEntry(entry.id);
      setLayer((l) => l && { ...l, entries: l.entries.filter((e) => e.id !== entry.id) });
      refreshPreview();
    } catch (e) {
      fail(e);
    }
  };

  const describe = async (table: string, column: string, text: string) => {
    setError("");
    try {
      setLayer(await setSemanticDescription(source, table, column, text));
      refreshPreview();
    } catch (e) {
      fail(e);
    }
  };

  const togglePreview = () => {
    if (preview) setPreview(null);
    else getSemanticPreview(source).then(setPreview, fail);
  };

  return (
    <div className="sem-page" aria-busy={!layer}>
      {source === "archivizai" && (
        <p className="muted sem-intro">
          Base <strong>archivizai</strong>, en lecture seule, considérée en entier comme la
          collection « archivizai ». Réservée aux administrateurs : personne d'autre ne peut
          l'interroger ni voir cette page.
        </p>
      )}
      <p className="muted sem-intro">
        Ce que le modèle doit savoir de cette base pour écrire le bon SQL : le vocabulaire de
        l'entreprise, les indicateurs, les chemins entre tables, les règles et des descriptions
        plus parlantes. Une entrée n'est montrée qu'aux utilisateurs autorisés sur toutes les
        tables qu'elle cite.
      </p>

      {error && <p className="error">{error}</p>}
      {!layer && !error && <p className="muted">Chargement…</p>}

      {layer && (
        <>
          <div className="sem-head">
            <h2 className="dash-title">Vocabulaire</h2>
            <button className="accent" onClick={() => setDraft({ ...EMPTY })} disabled={!!draft}>
              Ajouter une entrée
            </button>
          </div>

          {draft && (
            <EntryForm
              key={draft.id ?? "new"}
              draft={draft}
              tables={tableNames}
              busy={busy}
              onCancel={() => setDraft(null)}
              onSave={(d) => void save(d)}
            />
          )}

          <div className="dash-grid-cards two">
            {KINDS.map((k) => {
              const entries = layer.entries.filter((e) => e.kind === k.kind);
              return (
                <div key={k.kind} className="dash-card sem-kind">
                  <h3>
                    {k.label} <span className="muted">({entries.length})</span>
                  </h3>
                  <p className="dash-sub">{k.hint}</p>
                  {entries.length === 0 ? (
                    <button
                      className="link small sem-empty"
                      onClick={() => setDraft({ ...EMPTY, kind: k.kind })}
                      disabled={!!draft}
                    >
                      Aucune entrée — en ajouter une
                    </button>
                  ) : (
                    <ul className="sem-entries">
                      {entries.map((e) => (
                        <li key={e.id}>
                          <div>
                            <strong>{e.term}</strong> <span className="muted">→</span> {e.definition}
                            {e.tables.length > 0 && (
                              <div className="sem-tags">
                                {e.tables.map((t) => (
                                  <span key={t}>{t}</span>
                                ))}
                              </div>
                            )}
                          </div>
                          <div className="sem-entry-actions">
                            <button
                              className="icon"
                              title="Modifier"
                              aria-label={`Modifier « ${e.term} »`}
                              disabled={!!draft}
                              onClick={() => setDraft({ ...e })}
                            >
                              ✎
                            </button>
                            <button
                              className="icon"
                              title="Supprimer"
                              aria-label={`Supprimer « ${e.term} »`}
                              onClick={() => void remove(e)}
                            >
                              ×
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
          </div>

          <div className="sem-head">
            <h2 className="dash-title">Descriptions des tables et des colonnes</h2>
            <input
              type="search"
              className="sem-filter"
              placeholder="Filtrer (table ou colonne)"
              aria-label="Filtrer les tables"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>
          <p className="dash-sub">
            En gris, la description présente dans la base ; ce que vous écrivez la remplace pour le
            modèle. « Rétablir » revient à l'originale.
          </p>
          <div className="sem-tables">
            {shownTables.map((t) => (
              <TableCard key={t.name} table={t} onDescribe={describe} />
            ))}
            {shownTables.length === 0 && <p className="muted">Aucune table ne correspond.</p>}
          </div>

          <div className="sem-head">
            <h2 className="dash-title">Ce que reçoit le modèle</h2>
            <button onClick={togglePreview}>{preview ? "Masquer" : "Afficher l'aperçu"}</button>
          </div>
          {preview && (
            <div className="dash-grid-cards two">
              <div className="dash-card">
                <h3>Schéma (toutes les tables interrogeables)</h3>
                <pre className="sem-pre">{preview.schema}</pre>
              </div>
              <div className="dash-card">
                <h3>Couche sémantique</h3>
                <pre className="sem-pre">{preview.semantic || "(vide : aucune entrée)"}</pre>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
