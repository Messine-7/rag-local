// Lecture de la réponse : chaque phrase est envoyée à la synthèse vocale dès qu'elle est
// complète, et les phrases sont jouées dans l'ordre, sans blanc entre elles quand la synthèse
// suit. Le niveau sonore anime l'hologramme pendant la lecture.

import { speak } from "../api";

export class Speaker {
  private queue: Promise<Blob | null>[] = [];
  private playing = false;
  private stopped = false;
  private controller = new AbortController();
  private audio = new Audio();
  private context: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private frame = 0;
  private closed = false; // plus de phrase à venir

  /** À créer pendant le clic de l'utilisateur : le navigateur n'autorise le son qu'après
   * un geste, et un AudioContext créé plus tard pourrait rester suspendu (donc muet). */
  constructor(
    private onLevel: (level: number) => void,
    private onEnd: (error: string | null) => void, // tout est lu (ou arrêt, ou erreur)
  ) {
    // Un seul graphe audio pour toutes les phrases : l'élément <audio> ne s'y branche qu'une fois
    try {
      this.context = new AudioContext();
      this.analyser = this.context.createAnalyser();
      this.analyser.fftSize = 1024;
      this.context.createMediaElementSource(this.audio).connect(this.analyser);
      this.analyser.connect(this.context.destination);
    } catch {
      // pas d'analyse possible : la voix est lue directement, l'hologramme ne pulse pas
      void this.context?.close();
      this.context = null;
      this.analyser = null;
    }
  }

  /** Ajoute une phrase : sa synthèse commence tout de suite, sa lecture à son tour. */
  say(text: string) {
    if (this.stopped) return;
    const audio = speak(text, this.controller.signal);
    audio.catch(() => undefined); // l'erreur est traitée à son tour de lecture
    this.queue.push(audio);
    if (!this.playing) void this.play();
  }

  /** Plus de phrase à venir : onEnd sera appelé à la fin de la dernière. */
  close() {
    this.closed = true;
    if (!this.playing) this.end(null);
  }

  stop() {
    if (this.stopped) return;
    this.stopped = true;
    this.controller.abort();
    this.audio.pause();
    this.end(null);
  }

  private end(error: string | null) {
    cancelAnimationFrame(this.frame);
    this.onLevel(0);
    void this.context?.close();
    this.context = null;
    this.onEnd(error);
    this.onEnd = () => undefined; // une seule fois
  }

  private async play() {
    this.playing = true;
    while (this.queue.length && !this.stopped) {
      let blob: Blob | null;
      try {
        blob = await this.queue.shift()!;
      } catch (error) {
        if (this.stopped) return;
        this.stopped = true;
        this.controller.abort();
        this.end(error instanceof Error ? error.message : String(error));
        return;
      }
      if (blob && !this.stopped) await this.playOne(blob);
    }
    this.playing = false;
    if (this.closed && !this.stopped) this.end(null);
  }

  private playOne(blob: Blob): Promise<void> {
    const url = URL.createObjectURL(blob);
    this.audio.src = url;
    void this.context?.resume();
    this.watchLevel();
    return new Promise((resolve) => {
      const done = () => {
        URL.revokeObjectURL(url);
        resolve();
      };
      this.audio.onended = done;
      this.audio.onerror = done;
      this.audio.onpause = () => this.stopped && done();
      this.audio.play().catch(done);
    });
  }

  private watchLevel() {
    const analyser = this.analyser;
    if (!analyser || this.frame) return;
    const samples = new Float32Array(analyser.fftSize);
    const tick = () => {
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const s of samples) sum += s * s;
      this.onLevel(Math.min(1, Math.sqrt(sum / samples.length) * 4));
      this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
  }
}
