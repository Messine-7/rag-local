// Mode vocal : la question se pose à l'oral, la réponse est lue à voix haute. L'hologramme,
// grand et central, montre l'état (repos, écoute, réflexion, parole) ; les échanges forment
// une pile de cadres en haut à droite, qu'on ouvre ensemble (un seul cadre devant
// l'hologramme) ou un par un, puis qu'on replie.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { imagesOf } from "./images";
import { ApiError, transcribe } from "./api";
import Answer from "./Answer";
import Hologramme from "./Hologramme";
import type { ChatMessage } from "./types";
import { type ConversationProps, useConversation } from "./useConversation";
import { MicrophoneError, recordQuestion } from "./voice/recorder";
import { takeSentences } from "./voice/sentences";
import { Speaker } from "./voice/speaker";

type Phase = "idle" | "listening" | "transcribing" | "thinking" | "speaking";

const STATUS: Record<Phase, string> = {
  idle: "Touchez l'hologramme ou appuyez sur Espace pour parler",
  listening: "Je vous écoute… touchez l'hologramme quand vous avez fini",
  transcribing: "Transcription…",
  thinking: "Je réfléchis…",
  speaking: "Réponse…",
};

interface Exchange {
  key: string;
  question: ChatMessage;
  answer: ChatMessage | null;
}

/** Messages → échanges question / réponse, dans l'ordre. */
export function exchangesOf(messages: ChatMessage[]): Exchange[] {
  const exchanges: Exchange[] = [];
  for (const m of messages) {
    if (m.role === "user") exchanges.push({ key: m.key, question: m, answer: null });
    else if (exchanges.length && !exchanges[exchanges.length - 1].answer)
      exchanges[exchanges.length - 1].answer = m;
  }
  return exchanges;
}

/** Aperçu d'une réponse dans un cadre : texte brut, sans renvois ni Markdown. */
export function preview(text: string): string {
  return text
    .replace(/\s*\[\d+(?:\s*,\s*\d+)*\]/g, "")
    .replace(/[*_`#>|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export default function Voice(props: ConversationProps) {
  const { messages, loadError, ask, stop } = useConversation(props);
  const [phase, setPhase] = useState<Phase>("idle");
  const phaseRef = useRef<Phase>("idle");
  phaseRef.current = phase;
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<"all" | string | null>(null); // tous, un échange, aucun
  const holo = useRef<HTMLDivElement>(null);
  // Échange en cours ; conversationId : celle où il a commencé (null : il va la créer)
  const run = useRef<{
    controller: AbortController;
    done: AbortController; // fin de la question demandée (clic pendant l'écoute)
    speaker: Speaker;
    conversationId: number | null;
  } | null>(null);
  const panelEnd = useRef<HTMLDivElement>(null);
  const exchanges = exchangesOf(messages);

  // Une réponse arrivée avec un graphique s'ouvre d'elle-même : dans un cadre replié, on ne
  // verrait que son texte. Seulement pour une réponse attendue ici (pas en rouvrant une
  // ancienne conversation).
  const awaited = useRef(new Set<string>());
  const last = exchanges[exchanges.length - 1];
  if (last?.answer?.pending) awaited.current.add(last.key);
  const chartReady =
    last &&
    !last.answer?.pending &&
    ((last.answer?.sql?.chart && !last.answer.sql.chart.error) ||
      imagesOf(last.answer?.sql).length > 0)
      ? last.key
      : null;
  useEffect(() => {
    if (!chartReady || !awaited.current.has(chartReady)) return;
    awaited.current.delete(chartReady);
    setOpen((o) => (o === "all" ? o : chartReady));
  }, [chartReady]);

  // Niveau sonore (micro ou voix) → taille de l'hologramme, sans repasser par React
  const setLevel = useCallback((level: number) => {
    holo.current?.style.setProperty("--niveau", level.toFixed(3));
  }, []);

  const cancel = useCallback(() => {
    const current = run.current;
    run.current = null;
    current?.controller.abort();
    current?.speaker.stop();
    stop();
    setLevel(0);
    setPhase("idle");
  }, [stop, setLevel]);

  // Quitter le mode vocal : on coupe tout
  useEffect(() => cancel, [cancel]);

  // Autre conversation choisie dans le volet : on coupe aussi. Mais pas quand c'est la
  // question en cours qui vient de créer la conversation.
  useEffect(() => {
    const current = run.current;
    if (!current) return;
    if (current.conversationId === null) current.conversationId = props.conversationId;
    else if (current.conversationId !== props.conversationId) cancel();
  }, [props.conversationId, cancel]);

  const start = async () => {
    if (run.current) {
      // Clic pendant l'écoute : la question est finie, on l'envoie ; plus tard : on arrête
      if (phaseRef.current === "listening") return run.current.done.abort();
      return cancel();
    }
    setError(null);
    const controller = new AbortController();
    const done = new AbortController();
    let ended: (error: string | null) => void = () => undefined;
    const spoken = new Promise<string | null>((resolve) => (ended = resolve));
    // Créé pendant le clic : le navigateur n'autorise le son qu'après un geste
    const speaker = new Speaker(setLevel, (e) => ended(e));
    const current = { controller, done, speaker, conversationId: props.conversationId };
    run.current = current;
    const live = () => run.current === current;
    setPhase("listening");
    try {
      const audio = await recordQuestion({
        signal: controller.signal,
        done: done.signal,
        onLevel: setLevel,
      });
      if (!live()) return;
      if (!audio) {
        setError("Je n'ai rien entendu.");
        return;
      }
      setPhase("transcribing");
      const { text } = await transcribe(audio, controller.signal);
      if (!live()) return;
      if (!text) {
        setError("Je n'ai pas compris la question.");
        return;
      }
      setPhase("thinking");
      let pending = "";
      const complete = await ask(text, {
        mode: "auto",
        voice: true,
        onToken: (token) => {
          const { sentences, rest } = takeSentences(pending + token);
          pending = rest;
          if (sentences.length && live()) setPhase("speaking");
          sentences.forEach((sentence) => speaker.say(sentence));
        },
      });
      if (!live()) return;
      if (complete) {
        takeSentences(pending, true).sentences.forEach((sentence) => speaker.say(sentence));
        setPhase("speaking");
      } else {
        setError("La réponse n'a pas abouti : voir le dernier échange.");
      }
      speaker.close();
      const failure = await spoken;
      if (failure && live()) setError(`Lecture impossible : ${failure}`);
    } catch (e) {
      if (!live()) return;
      if (e instanceof ApiError && e.status === 401) props.onUnauthorized();
      else if (e instanceof MicrophoneError) setError(e.message);
      else setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (live()) {
        run.current = null;
        speaker.stop();
        setLevel(0);
        setPhase("idle");
      }
    }
  };

  // Espace : parler (ou arrêter) ; Échap : arrêter, puis replier les cadres
  const startRef = useRef(start);
  startRef.current = start;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, button, [contenteditable]")) return;
      if (event.code === "Space" && !event.repeat) {
        event.preventDefault();
        void startRef.current();
      } else if (event.key === "Escape") {
        if (run.current) cancel();
        else setOpen(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cancel]);

  // Avant l'affichage, comme dans le chat : l'hologramme d'attente n'apparaît pas coupé
  useLayoutEffect(() => {
    if (open === "all") panelEnd.current?.scrollIntoView({ block: "end" });
  }, [open, messages]);

  const shown = open === "all" ? exchanges : exchanges.filter((x) => x.key === open);
  const active = phase !== "idle";
  // Tentative interdite dans le dernier échange : anneaux en rouge jusqu'à la question suivante
  const flagged = exchanges[exchanges.length - 1]?.answer?.security ?? null;
  const alerte = flagged !== null && phase !== "listening" && phase !== "transcribing";

  return (
    <section className="voice" data-phase={phase} data-alerte={alerte || undefined}>
      <div className="voice-stage">
        <div
          ref={holo}
          className="voice-holo"
          role="button"
          tabIndex={0}
          aria-label={phase === "listening" ? "Envoyer" : active ? "Arrêter" : "Parler"}
          onClick={() => void start()}
          onKeyDown={(e) => e.key === "Enter" && void start()}
        >
          <Hologramme
            carre
            fond={false}
            intro
            reflexion={phase === "transcribing" || phase === "thinking"}
            alerte={alerte}
            titre="Assistant vocal"
          />
        </div>
        <p className="voice-status" aria-live="polite">
          {error ??
            (alerte && phase === "idle" ? `Demande signalée : ${flagged?.reason}` : STATUS[phase])}
        </p>
        <div className="voice-actions">
          <button
            className={active && phase !== "listening" ? "voice-mic" : "voice-mic accent"}
            onClick={() => void start()}
          >
            <MicIcon /> {phase === "listening" ? "J'ai fini" : active ? "Arrêter" : "Parler"}
          </button>
          {phase === "listening" && (
            <button className="voice-mic" onClick={cancel}>
              Annuler
            </button>
          )}
        </div>
        {loadError && <p className="error">{loadError}</p>}
      </div>

      {open === null && exchanges.length > 0 && (
        <aside className="voice-cards" aria-label="Échanges">
          <button className="voice-open-all" onClick={() => setOpen("all")}>
            Tout ouvrir ({exchanges.length})
          </button>
          {exchanges.map((x) => (
            <button key={x.key} className="voice-card" onClick={() => setOpen(x.key)}>
              <span className="voice-card-q">{x.question.content}</span>
              <span className="voice-card-a">
                {x.answer?.error
                  ? x.answer.error
                  : x.answer?.content
                    ? preview(x.answer.content)
                    : "…"}
              </span>
            </button>
          ))}
        </aside>
      )}

      {open !== null && (
        <div className="voice-panel" role="dialog" aria-label="Échanges">
          <header className="voice-panel-head">
            <strong>{open === "all" ? "Tous les échanges" : "Échange"}</strong>
            <div className="voice-panel-actions">
              {open !== "all" && exchanges.length > 1 && (
                <button className="link" onClick={() => setOpen("all")}>
                  Tout ouvrir
                </button>
              )}
              <button onClick={() => setOpen(null)}>Replier</button>
            </div>
          </header>
          <div className="voice-panel-body">
            {shown.map((x) => (
              <div key={x.key} className="voice-exchange">
                <div className="question">{x.question.content}</div>
                {x.answer && <Answer message={x.answer} />}
              </div>
            ))}
            <div ref={panelEnd} />
          </div>
        </div>
      )}
    </section>
  );
}

function MicIcon() {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
    </svg>
  );
}
