// Enregistre une question au micro : démarre au clic, s'arrête seul après un silence, ou
// quand l'utilisateur dit qu'il a fini (`done`). Le niveau sonore (0 à 1) est envoyé au fil
// de l'eau pour animer l'hologramme.
//
// Le silence se juge par rapport au bruit de la pièce, mesuré au début puis suivi : un seuil
// fixe ne suffit pas (ventilateur, micro de casque, gain automatique), la parole n'était
// alors jamais suivie d'un « silence » et rien n'était envoyé.

export interface RecordOptions {
  signal: AbortSignal; // annulation (Échap, changement de mode) : rien n'est envoyé
  done?: AbortSignal; // « j'ai fini » (nouveau clic) : l'enregistrement est envoyé tel quel
  onLevel: (level: number) => void;
  onSpeech?: () => void; // la voix est détectée : l'écoute a vraiment commencé
  silenceMs?: number; // silence après la parole qui termine la question
  waitMs?: number; // personne ne parle : on abandonne
  maxMs?: number; // durée maximale d'une question
}

const SPEECH_LEVEL = 0.06; // seuil minimal de parole (niveau RMS, de 0 à 1 après mise à l'échelle)
const NOISE_RATIO = 2.5; // parole : au moins 2,5 fois le bruit de fond
const MAX_THRESHOLD = 0.3; // si l'on parlait déjà pendant la calibration
const CALIBRATION_MS = 300; // début de l'écoute : mesure du bruit de fond

/** Seuil de parole pour un bruit de fond donné. */
export function speechThreshold(noise: number): number {
  return Math.min(MAX_THRESHOLD, Math.max(SPEECH_LEVEL, noise * NOISE_RATIO));
}

export class MicrophoneError extends Error {}

/** Enregistrement de la question, ou null si personne n'a parlé (ou si c'est annulé). */
export async function recordQuestion({
  signal,
  done,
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
  // Créé après l'autorisation du micro, donc parfois hors du geste : sans resume(), il peut
  // rester suspendu et l'analyse ne lit que des zéros
  if (context.state === "suspended") await context.resume().catch(() => undefined);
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
    let noise = 0; // bruit de fond estimé
    let calibration = 0; // mesures pendant la calibration

    const finish = (keep: boolean) => {
      if (finished) return;
      finished = true;
      cancelAnimationFrame(frame);
      signal.removeEventListener("abort", onAbort);
      done?.removeEventListener("abort", onDone);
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
    const onDone = () => finish(true); // envoyé même si la parole n'a pas été détectée
    signal.addEventListener("abort", onAbort);
    done?.addEventListener("abort", onDone);

    const tick = () => {
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const s of samples) sum += s * s;
      const level = Math.min(1, Math.sqrt(sum / samples.length) * 4);
      onLevel(level);
      const now = performance.now();
      if (now - begin < CALIBRATION_MS) {
        noise = (noise * calibration + level) / (calibration + 1);
        calibration += 1;
        frame = requestAnimationFrame(tick);
        return;
      }
      const threshold = speechThreshold(noise);
      // Bruit de fond suivi lentement, hors parole (il peut changer pendant l'écoute)
      if (level < threshold) noise = noise * 0.98 + level * 0.02;
      if (level > threshold) {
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
    else if (done?.aborted) finish(true);
    else frame = requestAnimationFrame(tick);
  });
}
