import { type FormEvent, useState } from "react";
import { reportAnswer, withdrawReport } from "./api";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { imagesOf, type ResultImage } from "./images";
import Hologramme from "./Hologramme";
import SqlChart from "./SqlChart";
import type { AnswerReport, ChatMessage, Citation, SqlResult } from "./types";

/** « [2] » ou « [1, 3] » dans la réponse → liens vers les sources, rendus en pastilles. */
export function linkCitations(text: string): string {
  return text.replace(/\[(\d+(?:\s*,\s*\d+)*)\](?!\()/g, (_, numbers: string) =>
    numbers
      .split(",")
      .map((n) => `[${n.trim()}](#cite-${n.trim()})`)
      .join(""),
  );
}

const MODE_LABEL: Record<string, string> = {
  rag: "Documents",
  sql: "Base métier",
  blocked: "Refusée",
};

/** `chat` (chat écrit) : pendant l'attente, l'hologramme occupe la place libre sous la question,
 * sans texte visible. Sans lui (cadres du mode vocal), l'attente garde son libellé. */
export default function Answer({ message, chat = false }: { message: ChatMessage; chat?: boolean }) {
  const [active, setActive] = useState<number | null>(null);
  const { content, pending, queue, error, citations, sql, security } = message;
  const waiting = chat && pending && !content;

  return (
    <article className={waiting ? "answer attente" : "answer"} aria-busy={pending}>
      {security && (
        <div className="security-notice" role="alert">
          <div className="holo">
            <Hologramme carre fond={false} alerte />
          </div>
          <p>
            <strong>Demande signalée</strong> : {security.reason}. L'administrateur en est
            informé.
          </p>
        </div>
      )}
      {pending && !content && (
        <div className="reflexion">
          {waiting ? (
            // Hologramme pose sa largeur (100 %) en style en ligne, plus fort que la feuille de
            // style : c'est le cadre autour qui fixe la taille, le dessin s'y inscrit en entier
            <div className="attente-holo">
              <Hologramme carre fond={false} reflexion style={{ height: "100%" }} />
            </div>
          ) : (
            <Hologramme carre fond={false} reflexion className="holo" />
          )}
          {queue ? (
            <p className="queue">
              En file d'attente : position {queue.position}, environ {Math.ceil(queue.wait_s)} s
            </p>
          ) : (
            <p className={waiting ? "sr-only" : "muted thinking"}>Recherche en cours…</p>
          )}
        </div>
      )}
      {content && (
        <div className="markdown">
          <Markdown
            remarkPlugins={[remarkGfm]}
            components={{
              a: ({ href, children }) => {
                if (href?.startsWith("#cite-")) {
                  const n = Number(href.slice(6));
                  return (
                    <button
                      className={n === active ? "cite on" : "cite"}
                      onClick={() => setActive(n === active ? null : n)}
                      title="Voir la source"
                    >
                      {n}
                    </button>
                  );
                }
                return (
                  <a href={href} target="_blank" rel="noreferrer">
                    {children}
                  </a>
                );
              },
            }}
          >
            {linkCitations(content)}
          </Markdown>
          {pending && <span className="caret" aria-hidden />}
        </div>
      )}
      {error && <p className="error">{error}</p>}
      {sql?.chart && (content || !pending) && <SqlChart chart={sql.chart} />}
      {sql && (content || !pending) && <Gallery images={imagesOf(sql)} />}
      {sql && <SqlBlock sql={sql} />}
      {citations && citations.length > 0 && (
        <Sources citations={citations} active={active} onSelect={setActive} />
      )}
      {!pending && (message.model || message.latencyMs) && (
        <p className="meta muted small">
          {[
            message.mode &&
              MODE_LABEL[message.mode] &&
              `${sql?.source === "archivizai" ? "Archivizai" : MODE_LABEL[message.mode]}${message.route && !message.route.fallback ? " (choix auto)" : ""}`,
            message.route?.fallback && "repli vers les documents",
            message.model,
            message.latencyMs != null && `${(message.latencyMs / 1000).toFixed(1)} s`,
            message.searchQuery && `recherche : « ${message.searchQuery} »`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      )}
      {!pending && content && message.messageId != null && (
        <ReportAnswer messageId={message.messageId} initial={message.report ?? null} />
      )}
    </article>
  );
}

/** Signaler une réponse incorrecte, avec un commentaire facultatif. Une réponse non
 * signalée est considérée comme bonne : pas de vote positif. */
function ReportAnswer({ messageId, initial }: { messageId: number; initial: AnswerReport | null }) {
  const [report, setReport] = useState<AnswerReport | null>(initial);
  const [editing, setEditing] = useState(false);
  const [comment, setComment] = useState(initial?.comment ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const send = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const saved = await reportAnswer(messageId, comment);
      setReport({ comment: saved.comment, at: saved.at });
      setComment(saved.comment);
      setEditing(false);
    });
  };

  const withdraw = () =>
    void run(async () => {
      await withdrawReport(messageId);
      setReport(null);
      setComment("");
    });

  if (editing) {
    return (
      <form className="report-form" onSubmit={send}>
        <label htmlFor={`report-${messageId}`}>Qu'est-ce qui ne va pas ? (facultatif)</label>
        <textarea
          id={`report-${messageId}`}
          rows={3}
          maxLength={2000}
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="Par exemple : le chiffre est faux, la bonne source est le contrat de 2025…"
          autoFocus
        />
        <p className="muted small">
          La question et cette réponse seront visibles des administrateurs, pour corriger le
          problème.
        </p>
        {error && <p className="error small">{error}</p>}
        <div className="report-actions">
          <button type="submit" className="accent" disabled={busy}>
            {report ? "Enregistrer" : "Signaler"}
          </button>
          <button
            type="button"
            className="link"
            disabled={busy}
            onClick={() => {
              setEditing(false);
              setComment(report?.comment ?? "");
              setError(null);
            }}
          >
            Annuler
          </button>
        </div>
      </form>
    );
  }

  if (report) {
    return (
      <div className="report-done" role="status">
        <p className="small">
          <span aria-hidden>⚑</span> Réponse signalée comme incorrecte
          {report.comment && <> : « {report.comment} »</>}
        </p>
        <div className="report-actions">
          <button className="link" disabled={busy} onClick={() => setEditing(true)}>
            {report.comment ? "Modifier le commentaire" : "Ajouter un commentaire"}
          </button>
          <button className="link" disabled={busy} onClick={withdraw}>
            Retirer le signalement
          </button>
        </div>
        {error && <p className="error small">{error}</p>}
      </div>
    );
  }

  return (
    <button className="link report-open" onClick={() => setEditing(true)}>
      Signaler une réponse incorrecte
    </button>
  );
}

function Sources(props: {
  citations: Citation[];
  active: number | null;
  onSelect: (n: number | null) => void;
}) {
  const { citations, active, onSelect } = props;
  return (
    <details className="sources" open={active !== null}>
      <summary>Sources ({citations.length})</summary>
      <ol>
        {citations.map((c) => (
          <li
            key={c.n}
            className={c.n === active ? "source active" : "source"}
            onClick={() => onSelect(c.n === active ? null : c.n)}
          >
            <div className="source-head">
              <span className={c.n === active ? "cite on" : "cite"}>{c.n}</span>
              <strong>{c.filename}</strong>
              <span className="muted small">
                p. {c.page} · {c.collection}
              </span>
            </div>
            {c.n === active && <p className="excerpt">{c.excerpt}</p>}
          </li>
        ))}
      </ol>
    </details>
  );
}

const MAX_ROWS = 50;

/** Images d'Archivizai ; un clic ouvre l'image en grand dans un nouvel onglet. */
function Gallery({ images }: { images: ResultImage[] }) {
  const [missing, setMissing] = useState<ReadonlySet<string>>(new Set());
  if (images.length === 0) return null;
  return (
    <div className="gallery">
      {images.slice(0, MAX_ROWS).map((image) => (
        <figure key={image.path}>
          {missing.has(image.path) ? (
            <div className="gallery-missing muted small">Image indisponible</div>
          ) : (
            <a href={image.url} target="_blank" rel="noreferrer" title="Ouvrir en grand">
              <img
                src={image.url}
                alt={image.caption || image.path}
                loading="lazy"
                onError={() => setMissing((m) => new Set(m).add(image.path))}
              />
            </a>
          )}
          {image.caption && <figcaption className="muted small">{image.caption}</figcaption>}
        </figure>
      ))}
    </div>
  );
}

function SqlBlock({ sql }: { sql: SqlResult }) {
  return (
    <details className="sql" open={Boolean(sql.error)}>
      <summary>
        Requête SQL{sql.tables.length > 0 && ` · ${sql.tables.join(", ")}`}
        {sql.rows.length > 0 && ` · ${sql.rows.length}${sql.truncated ? "+" : ""} lignes`}
      </summary>
      {sql.query && <pre>{sql.query}</pre>}
      {sql.error && <p className="error">{sql.error}</p>}
      {sql.columns.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                {sql.columns.map((column) => (
                  <th key={column}>{column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sql.rows.slice(0, MAX_ROWS).map((row, i) => (
                <tr key={i}>
                  {row.map((cell, j) => (
                    <td key={j}>{cell === null ? "—" : String(cell)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(sql.truncated || sql.rows.length > MAX_ROWS) && (
        <p className="muted small">Résultat tronqué : seules les premières lignes sont affichées.</p>
      )}
    </details>
  );
}
