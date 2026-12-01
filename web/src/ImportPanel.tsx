import { type DragEvent, useEffect, useRef, useState } from "react";
import { getDocument, uploadDocument } from "./api";
import type { Collection, DocumentInfo, IngestChoice } from "./types";

interface Props {
  collections: Collection[]; // collections où l'utilisateur peut écrire
  onClose: () => void;
}

interface Item {
  key: string;
  name: string;
  state: "sending" | "sent" | "error";
  document?: DocumentInfo;
  error?: string;
}

const timeFormat = new Intl.DateTimeFormat("fr-FR", { weekday: "long", hour: "2-digit", minute: "2-digit" });

function statusOf(item: Item): { text: string; tone: "muted" | "ok" | "error" | "accent" } {
  if (item.state === "sending") return { text: "Envoi…", tone: "muted" };
  if (item.state === "error") return { text: item.error ?? "Échec de l'envoi", tone: "error" };
  const doc = item.document!;
  if (doc.status === "ready") return { text: `Indexé · ${doc.pages ?? "?"} p.`, tone: "ok" };
  if (doc.status === "failed") return { text: doc.error ?? "Échec de l'indexation", tone: "error" };
  if (doc.status === "processing") return { text: "Indexation en cours…", tone: "accent" };
  if (doc.scheduled_for) {
    return { text: `Prévu ${timeFormat.format(new Date(doc.scheduled_for))}`, tone: "muted" };
  }
  return { text: "En file d'attente…", tone: "accent" };
}

const isWaiting = (item: Item) =>
  item.state === "sent" &&
  item.document !== undefined &&
  (item.document.status === "processing" ||
    (item.document.status === "pending" && !item.document.scheduled_for));

let nextKey = 0;

export default function ImportPanel({ collections, onClose }: Props) {
  const [collection, setCollection] = useState(collections[0]?.name ?? "");
  const [ingest, setIngest] = useState<IngestChoice>("now");
  const [files, setFiles] = useState<File[]>([]);
  const [items, setItems] = useState<Item[]>([]);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  // Suivi de l'indexation des documents envoyés « maintenant »
  useEffect(() => {
    if (!items.some(isWaiting)) return;
    const timer = window.setTimeout(async () => {
      const updated = await Promise.all(
        items.map(async (item) =>
          isWaiting(item)
            ? { ...item, document: await getDocument(item.document!.id).catch(() => item.document) }
            : item,
        ),
      );
      setItems(updated);
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [items]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const addFiles = (list: FileList | null) => {
    const pdfs = Array.from(list ?? []).filter(
      (f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"),
    );
    setFiles((current) => [...current, ...pdfs]);
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  };

  const send = async () => {
    const batch = files.map((file) => ({ file, key: `f${nextKey++}` }));
    setFiles([]);
    setItems((current) => [
      ...batch.map(({ file, key }) => ({ key, name: file.name, state: "sending" as const })),
      ...current,
    ]);
    for (const { file, key } of batch) {
      try {
        const document = await uploadDocument(file, collection, ingest);
        setItems((all) => all.map((i) => (i.key === key ? { ...i, state: "sent", document } : i)));
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        setItems((all) =>
          all.map((i) => (i.key === key ? { ...i, state: "error", error: message } : i)),
        );
      }
    }
  };

  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <section className="dialog" role="dialog" aria-modal="true" aria-labelledby="import-title">
        <header className="dialog-head">
          <h2 id="import-title">Importer des documents</h2>
          <button className="icon" onClick={onClose} aria-label="Fermer">
            ×
          </button>
        </header>

        <div
          className={`dropzone${dragging ? " dragging" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
        >
          <p>Glissez vos PDF ici</p>
          <button className="soft" onClick={() => input.current?.click()}>
            Choisir des fichiers
          </button>
          <input
            ref={input}
            type="file"
            accept="application/pdf,.pdf"
            multiple
            hidden
            onChange={(e) => {
              addFiles(e.target.files);
              e.target.value = "";
            }}
          />
        </div>

        {files.length > 0 && (
          <ul className="file-list">
            {files.map((f, i) => (
              <li key={`${f.name}-${i}`}>
                <span className="file-name">{f.name}</span>
                <button
                  className="icon"
                  aria-label={`Retirer ${f.name}`}
                  onClick={() => setFiles((all) => all.filter((_, j) => j !== i))}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className="field-row">
          <label className="field">
            <span>Collection</span>
            <select value={collection} onChange={(e) => setCollection(e.target.value)}>
              {collections.map((c) => (
                <option key={c.id} value={c.name}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
          <fieldset className="field">
            <legend>Indexation</legend>
            <div className="segmented" role="radiogroup">
              <button
                role="radio"
                aria-checked={ingest === "now"}
                className={ingest === "now" ? "on" : ""}
                onClick={() => setIngest("now")}
              >
                Maintenant
              </button>
              <button
                role="radio"
                aria-checked={ingest === "night"}
                className={ingest === "night" ? "on" : ""}
                onClick={() => setIngest("night")}
              >
                Cette nuit
              </button>
            </div>
          </fieldset>
        </div>
        <p className="hint">
          {ingest === "now"
            ? "Indexé tout de suite : les réponses aux questions ralentissent pendant l'indexation."
            : "Indexé la nuit, quand le RAG est peu utilisé : aucune gêne pour les questions."}
        </p>

        <footer className="dialog-foot">
          <button className="soft" onClick={onClose}>
            Fermer
          </button>
          <button className="accent" disabled={files.length === 0 || !collection} onClick={send}>
            Envoyer {files.length > 0 && `(${files.length})`}
          </button>
        </footer>

        {items.length > 0 && (
          <ul className="upload-list" aria-live="polite">
            {items.map((item) => {
              const status = statusOf(item);
              return (
                <li key={item.key}>
                  <span className="file-name">{item.name}</span>
                  <span className={`status ${status.tone}`}>{status.text}</span>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
