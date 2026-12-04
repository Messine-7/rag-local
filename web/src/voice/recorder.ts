// Enregistre une question au micro : démarre au clic, s'arrête seul après un silence.
// Le niveau sonore (0 à 1) est envoyé au fil de l'eau pour animer l'hologramme.

export interface RecordOptions {
  signal: AbortSignal; // arrêt demandé (nouveau clic, changement de mode)
  onLevel: (level: number) => void;
  onSpeech?: () => void; // la voix est détectée : l'écoute a vraiment commencé
  silenceMs?: number; // silence après la parole qui termine la question
  waitMs?: number; // personne ne parle : on abandonne
  maxMs?: number; // durée maximale d'une question
}

const SPEECH_LEVEL = 0.06; // au-dessus : quelqu'un parle (niveau RMS, de 0 à 1 après mise à l'échelle)

export class MicrophoneError extends Error {}

/** Enregistrement de la question, ou null si personne n'a parlé (ou si c'est annulé). */
export async function recordQuestion({
  signal,
  onLevel,
  onSpeech,
  silenceMs = 1300,
  waitMs = 8000,
  maxMs = 30000,
}: RecordOptions): Promise<Blob | null> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new MicrophoneError(
      "Micro inaccessible : l'interface doit être ouverte en HTTPS (ou sur localhost).",
    );
  }
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch {
    throw new MicrophoneError("Micro refusé ou introuvable : autorisez-le dans le navigateur.");
  }

  const context = new AudioContext();
  const analyser = context.createAnalyser();
  analyser.fftSize = 1024;
  context.createMediaStreamSource(stream).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);

  const recorder = new MediaRecorder(stream);
  const chunks: Blob[] = [];
  recorder.ondataavailable = (event) => event.data.size > 0 && chunks.push(event.data);

  return new Promise<Blob | null>((resolve) => {
    const begin = performance.now();
    let spoke = false;
    let lastVoice = begin;
    let frame = 0;
    let finished = false;

    const finish = (keep: boolean) => {
      if (finished) return;
      finished = true;
      cancelAnimationFrame(frame);
      signal.removeEventListener("abort", onAbort);
      recorder.onstop = () => {
        stream.getTracks().forEach((track) => track.stop());
        void context.close();
        onLevel(0);
        resolve(keep && chunks.length ? new Blob(chunks, { type: recorder.mimeType }) : null);
      };
      if (recorder.state !== "inactive") recorder.stop();
      else recorder.onstop(new Event("stop"));
    };
    const onAbort = () => finish(false);
    signal.addEventListener("abort", onAbort);

    const tick = () => {
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const s of samples) sum += s * s;
      const level = Math.min(1, Math.sqrt(sum / samples.length) * 4);
      onLevel(level);
      const now = performance.now();
      if (level > SPEECH_LEVEL) {
        if (!spoke) onSpeech?.();
        spoke = true;
        lastVoice = now;
      }
      if (spoke && now - lastVoice > silenceMs) return finish(true);
      if (!spoke && now - begin > waitMs) return finish(false);
      if (now - begin > maxMs) return finish(spoke);
      frame = requestAnimationFrame(tick);
    };

    recorder.start(250);
    if (signal.aborted) finish(false);
    else frame = requestAnimationFrame(tick);
  });
}
