/**
 * Hologramme circulaire (Charte LinkedIn) : anneaux sculptés qui tournent, arcs qui sortent du
 * fond puis y rentrent. Repris de D:\DATA\2026-12-02_Hologramme\HologrammeAnneaux.jsx (projet
 * « hologramme circulaire » du second brain), porté en TypeScript ; options `carre` et `titre`
 * ajoutées pour l'écran d'accueil.
 *
 * - Matière unique `scene`, volume par les ombres (relief-1/2/3, creux-1/2), lumière haut-gauche.
 * - Les ombres restent fixes : le filtre est posé sur un <g> immobile, la rotation sur le <g> qu'il contient.
 * - Si l'utilisateur préfère réduire les animations : tout reste affiché et immobile.
 * - `reflexion` (le RAG réfléchit) : six anneaux de plus sortent du fond, un par un, et les
 *   anneaux s'écartent (extérieurs vers le bord, intérieurs vers le centre) ; tout revient
 *   en place après.
 * - `alerte` (tentative interdite) : certains anneaux passent en rouge pastel.
 * - `leger` (par défaut sur écran tactile) : ombres sans filtre SVG. Les filtres (flous,
 *   compositions) sont recalculés à chaque image puisque les anneaux tournent dessous ; Safari
 *   sur iPhone les calcule sur le processeur, à la résolution de l'écran, et rame. En léger,
 *   l'ombre et la lumière sont des copies décalées de l'arc (décalage fixe, hors rotation : la
 *   lumière reste en haut à gauche), sans flou ; les creux gardent leur teinte, sans ombre
 *   intérieure ; pas d'extrusions en boucle.
 */
import { type CSSProperties, type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";

const L = 1080, H = 1350, CX = 540, CY = 675;
const COULEUR = { scene: "#FAF9F8", creux: "#EFEDEC", ombre: "#1C1C1E", lumiere: "#FFFFFF" };
/** Alerte : rouge pastel, en relief et en creux */
const ALERTE = { scene: "#F6D5D2", creux: "#EDBFBA" };
/** Anneaux qui rougissent (un sur deux environ, de l'extérieur vers le centre) */
const ANNEAUX_ALERTE = new Set(["A", "D", "Z", "F", "K", "R", "T"]);
const COURBE_MATIERE = "cubic-bezier(0.2, 0.7, 0.2, 1)";

/* ---------- Géométrie ---------- */

type Point = [angle: number, epaisseur: number];
type Ancrage = "int" | "ext" | "centre";

const arrondi = (n: number) => Math.round(n * 10) / 10;
const point = (r: number, deg: number) => {
  const a = ((deg - 90) * Math.PI) / 180; // 0° = midi, sens horaire
  return `${arrondi(CX + r * Math.cos(a))} ${arrondi(CY + r * Math.sin(a))}`;
};

/** Marche : à l'angle `a`, l'épaisseur passe de w0 à w1. pente 90 = marche droite ; 80–85 = presque droite. */
const S = (a: number, w0: number, w1: number, pente = 90, rRef = 1): Point[] => {
  if (pente === 90) return [[a, w0], [a, w1]];
  const d = (Math.abs(w1 - w0) / Math.tan((pente * Math.PI) / 180) / rRef) * (180 / Math.PI);
  return [[a, w0], [a + d, w1]];
};

const bords = (r: number, w: number, ancrage: Ancrage): [number, number] =>
  ancrage === "ext" ? [r - w, r] : ancrage === "centre" ? [r - w / 2, r + w / 2] : [r, r + w];

/** Chemin d'un arc : épaisseur constante → arc ; changement d'épaisseur et bouts → segments droits. */
function cheminArc(r: number, ancrage: Ancrage, points: (Point | Point[])[]) {
  const pts = points.flatMap((p): Point[] => (Array.isArray(p[0]) ? (p as Point[]) : [p as Point]));
  const troncons: [number, number, number, number, boolean][] = [];
  for (let i = 0; i < pts.length - 1; i++) {
    const [a0, w0] = pts[i], [a1, w1] = pts[i + 1];
    if (a1 === a0) continue;
    if (w0 !== w1) { troncons.push([a0, a1, w0, w1, true]); continue; }
    const k = Math.max(1, Math.ceil((a1 - a0) / 15));
    for (let j = 0; j < k; j++)
      troncons.push([a0 + ((a1 - a0) * j) / k, a0 + ((a1 - a0) * (j + 1)) / k, w0, w0, false]);
  }
  const bord = (r0: number, r1: number, a1: number, droit: boolean, sens: 0 | 1) =>
    droit && Math.abs(r0 - r1) > 0.01 ? `L${point(r1, a1)}` : `A${arrondi(r1)} ${arrondi(r1)} 0 0 ${sens} ${point(r1, a1)}`;
  let d = "";
  troncons.forEach(([aa, ab, wa, wb, droit], i) => {
    const eA = bords(r, wa, ancrage)[1], eB = bords(r, wb, ancrage)[1];
    d += `${i === 0 ? "M" : "L"}${point(eA, aa)}${bord(eA, eB, ab, droit, 1)}`;
  });
  [...troncons].reverse().forEach(([aa, ab, wa, wb, droit]) => {
    const iA = bords(r, wa, ancrage)[0], iB = bords(r, wb, ancrage)[0];
    d += `L${point(iB, ab)}${bord(iB, iA, aa, droit, 0)}`;
  });
  return d + "Z";
}

/* ---------- Données ---------- */

type Niveau = "relief-1" | "relief-2" | "relief-3" | "creux-1" | "creux-2";

/** sens : 1 horaire, -1 antihoraire ; tour : secondes pour un tour complet */
const ANNEAUX: Record<string, { sens: 1 | -1; tour: number }> = {
  A: { sens: -1, tour: 40 }, B: { sens: 1, tour: 52 }, C: { sens: -1, tour: 30 }, D: { sens: 1, tour: 36 },
  E: { sens: -1, tour: 24 }, F: { sens: 1, tour: 20 }, G: { sens: -1, tour: 16 }, K: { sens: 1, tour: 12 },
  Y: { sens: -1, tour: 46 }, Z: { sens: -1, tour: 26 }, W: { sens: 1, tour: 32 },
  // anneaux de la réflexion
  R: { sens: 1, tour: 60 }, S: { sens: -1, tour: 28 }, T: { sens: 1, tour: 22 },
  U: { sens: -1, tour: 18 }, V: { sens: 1, tour: 10 }, Q: { sens: -1, tour: 34 },
};

/** Réflexion : écartement des anneaux (échelle autour du centre). Absent : 1. */
const ECART: Record<string, number> = {
  A: 1.07, B: 1.07, Y: 1.07, W: 1.07, C: 1.02, D: 1.02, Z: 1.02, E: 0.95, F: 0.9, G: 0.9, K: 0.82,
};

// [id, anneau, niveau, rayon d'ancrage, ancrage, points [angle°, épaisseur px]]
const ARCS: [string, string, Niveau, number, Ancrage, (Point | Point[])[]][] = [
  ["A1", "A", "relief-2", 420, "ext", [[0, 8], S(50, 8, 30, 80, 410), S(110, 30, 70), [170, 70]]],
  ["A2", "A", "creux-1", 420, "ext", [[185, 40], S(215, 40, 16), [250, 16]]],
  ["B1", "B", "relief-3", 392, "ext", [[150, 12], S(200, 12, 48, 85, 370), [262, 48]]],
  ["B2", "B", "relief-1", 392, "ext", [[275, 30], S(320, 30, 8, 80, 380), [400, 8]]],
  ["N3", "B", "creux-1", 386, "ext", [[44, 24], S(78, 24, 10, 85, 375), [112, 10]]],
  ["C1", "C", "creux-2", 300, "int", [[-60, 20], S(-10, 20, 44), [60, 44]]],
  ["C2", "C", "relief-2", 300, "int", [[75, 60], S(120, 60, 24, 80, 330), S(160, 24, 10), [215, 10]]],
  ["D1", "D", "relief-3", 300, "ext", [[120, 14], S(170, 14, 40), S(230, 40, 74, 80, 260), [300, 74]]],
  ["D2", "D", "creux-1", 300, "ext", [[312, 26], S(322, 26, 10), [345, 10]]],
  ["E1", "E", "relief-2", 236, "int", [[-40, 10], S(30, 10, 36, 80, 250), [100, 36]]],
  ["E2", "E", "creux-1", 236, "int", [[112, 22], S(130, 22, 8), [150, 8]]],
  ["N1", "E", "creux-2", 236, "int", [[255, 30], S(290, 30, 14), [335, 14]]],
  ["F1", "F", "creux-2", 190, "centre", [[160, 12], S(210, 12, 40, 85, 190), [260, 40]]],
  ["F2", "F", "relief-1", 190, "centre", [[272, 16], S(300, 16, 6), [330, 6]]],
  ["G1", "G", "relief-3", 170, "ext", [[-20, 50], S(40, 50, 20, 80, 150), [100, 20]]],
  ["G2", "G", "relief-2", 170, "ext", [[115, 12], S(135, 12, 30), [160, 30]]],
  ["N2", "G", "creux-1", 170, "ext", [[175, 24], S(215, 24, 10), [262, 10]]],
  ["K1", "K", "creux-2", 60, "int", [[180, 40], S(260, 40, 20, 80, 80), [300, 20]]],
  ["K2", "K", "relief-2", 70, "int", [[-40, 20], S(60, 20, 40), [130, 40]]],
  ["K3", "K", "relief-1", 125, "centre", [[200, 8], S(250, 8, 22, 80, 125), [290, 22]]],
  // Blocs : arcs épais sur plusieurs anneaux, chacun à sa profondeur
  ["Y1", "Y", "creux-1", 412, "ext", [[250, 110], S(272, 110, 50), [296, 50]]],
  ["W1", "W", "relief-2", 400, "ext", [[330, 140], S(350, 140, 80), [376, 80]]],
  ["Z1", "Z", "relief-3", 330, "ext", [[194, 60], S(215, 60, 120), [245, 120]]],
];

/** Anneaux de la réflexion, dans l'ordre où ils sortent du fond (rayons déjà écartés). */
const ARCS_REFLEXION: typeof ARCS = [
  ["R1", "R", "relief-1", 472, "ext", [[20, 6], S(60, 6, 10), [140, 10]]],
  ["R2", "R", "relief-1", 472, "ext", [[200, 10], S(240, 10, 4), [320, 4]]],
  ["T1", "T", "relief-2", 282, "centre", [[-30, 8], S(20, 8, 18, 85, 282), [80, 18]]],
  ["T2", "T", "relief-2", 282, "centre", [[160, 12], S(200, 12, 6), [250, 6]]],
  ["U1", "U", "creux-1", 206, "centre", [[30, 10], [110, 10]]],
  ["U2", "U", "creux-1", 206, "centre", [[210, 6], S(250, 6, 12), [300, 12]]],
  ["S1", "S", "creux-2", 362, "centre", [[100, 10], S(140, 10, 20), [190, 20]]],
  ["S2", "S", "creux-2", 362, "centre", [[280, 14], [340, 14]]],
  ["V1", "V", "relief-2", 26, "int", [[0, 10], [160, 10]]],
  ["V2", "V", "relief-2", 26, "int", [[200, 10], S(260, 10, 20), [330, 20]]],
  ["Q1", "Q", "relief-3", 336, "ext", [[20, 34], S(44, 34, 16), [70, 16]]],
];
const RANG_REFLEXION = Object.fromEntries(
  [...new Set(ARCS_REFLEXION.map(([, anneau]) => anneau))].map((anneau, i) => [anneau, i]),
);
const DUREE_ECART = 1400; // ms : écartement et sortie d'un anneau
const PAS_REFLEXION = 160; // ms entre deux anneaux qui sortent

/** Calques du fond vers l'avant : un niveau = tous ses arcs ; un id = un bloc seul */
const PROFONDEUR = ["creux-2", "Y1", "creux-1", "W1", "relief-1", "relief-2", "Z1", "relief-3"];
const BLOCS = new Set(["Y1", "Z1", "W1"]);

/**
 * Arcs qui sortent du fond puis y rentrent, en boucle (les autres restent toujours visibles).
 * periode : durée d'un cycle (s) ; visible : temps en relief plein (s) ; delai : décalage du premier cycle (s).
 */
type Cycle = { periode: number; visible: number; delai: number };
const CYCLES: Record<string, Cycle> = {
  Y1: { periode: 44, visible: 20, delai: 16 },
  Z1: { periode: 34, visible: 14, delai: 2 },
  W1: { periode: 40, visible: 16, delai: 24 },
  C2: { periode: 30, visible: 12, delai: 10 },
  E1: { periode: 26, visible: 10, delai: 4 },
  K3: { periode: 24, visible: 9, delai: 13 },
  D2: { periode: 28, visible: 11, delai: 19 },
  N1: { periode: 32, visible: 13, delai: 8 },
  G2: { periode: 22, visible: 8, delai: 15 },
};
const MONTEE = 3.2, DESCENTE = 3.8; // s : sortie du fond (courbe-matiere), retour au fond (courbe-glisse)
// courbes des 4 intervalles : montée, relief plein, descente, à plat
const COURBES = "0.2 0.7 0.2 1;0 0 1 1;0.45 0 0.25 1;0 0 1 1";

/** Ombres de la charte (décalages et flous en px, opacités) */
type DefFiltre = { type: "relief" | "creux"; lum: [number, number]; omb: [number, number, number] };
const FILTRES: Record<Niveau, DefFiltre> = {
  "relief-1": { type: "relief", lum: [-3, 2.5], omb: [5, 4, 0.16] },
  "relief-2": { type: "relief", lum: [-6, 5], omb: [12, 8, 0.18] },
  "relief-3": { type: "relief", lum: [-10, 8], omb: [22, 14, 0.2] },
  "creux-1": { type: "creux", lum: [-4, 3.5], omb: [5, 4, 0.16] },
  "creux-2": { type: "creux", lum: [-9, 7], omb: [12, 8, 0.2] },
};
const estNiveau = (cle: string): cle is Niveau => cle in FILTRES;

/** Réglages SMIL d'un cycle (mêmes temps pour toutes les valeurs animées de l'arc) */
type ReglageCycle = { keyTimes: string; calcMode: "spline"; keySplines: string; dur: string; begin: string; repeatCount: "indefinite" };

/**
 * Filtre d'ombre. Avec `cycle`, chaque réglage s'anime : à plat (aucun décalage, aucune ombre)
 * → niveau de la charte → à plat. C'est l'extrusion (ou le creusement) depuis le fond.
 */
function Filtre({ id, def, cycle }: { id: string; def: DefFiltre; cycle?: ReglageCycle }) {
  const [ld, lb] = def.lum, [od, ob, oa] = def.omb;
  const zone = { filterUnits: "userSpaceOnUse", x: 0, y: 0, width: L, height: H } as const;
  // valeur de départ (à plat si cycle) et animation plat → plein → plein → plat → plat
  const depart = (plein: number) => (cycle ? 0 : plein);
  const anim = (attr: string, plein: number): ReactNode =>
    cycle ? <animate attributeName={attr} values={[0, plein, plein, 0, 0].join(";")} {...cycle} /> : null;
  const decalage = (val: number, result: string, entree: string) => (
    <feOffset in={entree} dx={depart(val)} dy={depart(val)} result={result}>
      {anim("dx", val)}
      {anim("dy", val)}
    </feOffset>
  );
  const flood = (couleur: string, opacite: number, result?: string) => (
    <feFlood floodColor={couleur} floodOpacity={depart(opacite)} result={result}>
      {anim("flood-opacity", opacite)}
    </feFlood>
  );

  if (def.type === "relief") {
    return (
      <filter id={id} {...zone}>
        <feGaussianBlur in="SourceAlpha" stdDeviation={lb} result="b1" />
        {decalage(ld, "o1", "b1")}
        {flood(COULEUR.lumiere, 0.85)}
        <feComposite in2="o1" operator="in" result="lum" />
        <feGaussianBlur in="SourceAlpha" stdDeviation={ob} result="b2" />
        {decalage(od, "o2", "b2")}
        {flood(COULEUR.ombre, oa)}
        <feComposite in2="o2" operator="in" result="omb" />
        <feMerge><feMergeNode in="lum" /><feMergeNode in="omb" /><feMergeNode in="SourceGraphic" /></feMerge>
      </filter>
    );
  }
  return (
    <filter id={id} {...zone}>
      {flood(COULEUR.ombre, oa, "fd")}
      <feComposite in="fd" in2="SourceAlpha" operator="out" result="outd" />
      {decalage(od, "od", "outd")}
      <feGaussianBlur in="od" stdDeviation={ob} result="bd" />
      <feComposite in="bd" in2="SourceAlpha" operator="in" result="omb" />
      {flood(COULEUR.lumiere, 0.85, "fl")}
      <feComposite in="fl" in2="SourceAlpha" operator="out" result="outl" />
      {decalage(ld, "ol", "outl")}
      <feGaussianBlur in="ol" stdDeviation={lb} result="bl" />
      <feComposite in="bl" in2="SourceAlpha" operator="in" result="lum" />
      <feMerge><feMergeNode in="SourceGraphic" /><feMergeNode in="omb" /><feMergeNode in="lum" /></feMerge>
    </filter>
  );
}

/* ---------- Composant ---------- */

type Arc = { id: string; anneau: string; niveau: Niveau; d: string };

export default function Hologramme({
  vitesse = 1, // multiplie toutes les vitesses (rotation et extrusions)
  enPause = false,
  intro = true, // les calques apparaissent du fond vers l'avant, décalés de 180 ms
  cycles = true, // certains arcs sortent du fond puis y rentrent en boucle (voir CYCLES)
  fond = true, // dessine la scène #FAF9F8 derrière
  carre = false, // cadre carré serré autour des anneaux, au lieu du 1080 × 1350 LinkedIn
  reflexion, // true : anneaux en plus et écartés ; absent : les anneaux de réflexion ne sont pas dessinés
  alerte = false, // tentative interdite : certains anneaux en rouge pastel
  leger, // ombres sans filtre (voir en tête) ; absent : léger sur écran tactile
  titre, // texte pour les lecteurs d'écran ; sans titre, l'image est décorative
  className,
  style,
}: {
  vitesse?: number;
  enPause?: boolean;
  intro?: boolean;
  cycles?: boolean;
  fond?: boolean;
  carre?: boolean;
  reflexion?: boolean;
  alerte?: boolean;
  leger?: boolean;
  titre?: string;
  className?: string;
  style?: CSSProperties;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const p = (nom: string) => `holo-${uid}-${nom}`;
  const svgRef = useRef<SVGSVGElement>(null);

  // Mouvements réduits : pas de rotation, pas de cycle
  const [reduit, setReduit] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const maj = () => setReduit(mq.matches);
    maj();
    mq.addEventListener("change", maj);
    return () => mq.removeEventListener("change", maj);
  }, []);
  const [tactile] = useState(() => !!window.matchMedia?.("(pointer: coarse)").matches);
  const simple = leger ?? tactile;
  const avecCycles = cycles && !reduit && !simple;

  // Réflexion appliquée une image plus tard : la transition joue aussi quand l'hologramme
  // apparaît déjà en réflexion (chat écrit)
  const [actif, setActif] = useState(false);
  useEffect(() => {
    const image = requestAnimationFrame(() => setActif(!!reflexion));
    return () => cancelAnimationFrame(image);
  }, [reflexion]);
  const avecReflexion = reflexion !== undefined;

  // Les extrusions (SMIL) suivent la pause
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg?.pauseAnimations) return;
    if (enPause) svg.pauseAnimations();
    else svg.unpauseAnimations();
  }, [enPause]);

  const calques = useMemo(() => {
    const tous = avecReflexion ? [...ARCS, ...ARCS_REFLEXION] : ARCS;
    const avecChemin: Arc[] = tous.map(([id, anneau, niveau, r, ancrage, pts]) => ({ id, anneau, niveau, d: cheminArc(r, ancrage, pts) }));
    return PROFONDEUR.map((cle) => ({
      cle,
      arcs: estNiveau(cle) ? avecChemin.filter((a) => a.niveau === cle && !BLOCS.has(a.id)) : avecChemin.filter((a) => a.id === cle),
    }));
  }, [avecReflexion]);

  const reglageCycle = (c: Cycle): ReglageCycle => {
    const kt = [0, MONTEE, MONTEE + c.visible, MONTEE + c.visible + DESCENTE, c.periode].map((t) => (t / c.periode).toFixed(4));
    return { keyTimes: kt.join(";"), calcMode: "spline", keySplines: COURBES, dur: `${c.periode / vitesse}s`, begin: `${c.delai / vitesse}s`, repeatCount: "indefinite" };
  };

  const css = `
    @keyframes ${p("tour")} { from { transform: rotate(0deg) } to { transform: rotate(360deg) } }
    @keyframes ${p("entree")} { from { opacity: 0 } to { opacity: 1 } }
    .${p("rot")} { transform-box: view-box; transform-origin: ${CX}px ${CY}px; animation-name: ${p("tour")};
      animation-timing-function: linear; animation-iteration-count: infinite; will-change: transform; }
    .${p("calque")} { animation: ${p("entree")} 900ms ${COURBE_MATIERE} both; }
    .${p("teinte")} { transition: fill ${DUREE_ECART}ms ${COURBE_MATIERE}; }
    .${p("ecart")} { transform-box: view-box; transform-origin: ${CX}px ${CY}px;
      transition: transform ${DUREE_ECART}ms ${COURBE_MATIERE}, opacity ${DUREE_ECART}ms ${COURBE_MATIERE}; }
    @media (prefers-reduced-motion: reduce) { .${p("rot")}, .${p("calque")} { animation: none; } }
  `;

  const rotation = (anneau: string): CSSProperties => {
    const { sens, tour } = ANNEAUX[anneau];
    return {
      animationDuration: `${tour / vitesse}s`,
      animationDirection: sens < 0 ? "reverse" : "normal",
      animationPlayState: enPause ? "paused" : "running",
    };
  };

  // Mode léger : ombre et lumière d'un relief en copies décalées, sans flou ; deux copies
  // sombres à mi-chemin et aux trois quarts imitent le dégradé du flou
  const ombresLegeres = ({ id, anneau, niveau, d }: Arc) => {
    const def = FILTRES[niveau];
    if (def.type !== "relief") return null;
    const [ld] = def.lum, [od, , oa] = def.omb;
    const copies: [number, string, number][] = [
      [ld * 0.6, COULEUR.lumiere, 0.85],
      [od * 0.35, COULEUR.ombre, oa * 0.5],
      [od * 0.7, COULEUR.ombre, oa * 0.4],
    ];
    return (
      <g key={`o-${id}`} className={p("ecart")} style={ecartDe(anneau)}>
        {copies.map(([dec, couleur, opacite], k) => (
          <g key={k} transform={`translate(${dec} ${dec})`}>
            <g className={p("rot")} style={rotation(anneau)}>
              <path d={d} fill={couleur} fillOpacity={opacite} />
            </g>
          </g>
        ))}
      </g>
    );
  };

  const ecartDe = (anneau: string): CSSProperties => {
    const rang = RANG_REFLEXION[anneau];
    const enPlus = rang !== undefined;
    const echelle = enPlus ? (actif ? 1 : 0.9) : actif ? (ECART[anneau] ?? 1) : 1;
    return {
      transform: echelle === 1 ? undefined : `scale(${echelle})`,
      opacity: enPlus && !actif ? 0 : undefined,
      transitionDelay: enPlus && actif ? `${300 + rang * PAS_REFLEXION}ms` : undefined,
    };
  };

  const arcTournant = ({ id, anneau, niveau, d }: Arc, cycle: ReglageCycle | null) => {
    const creux = niveau.startsWith("creux");
    // Anneau de réflexion : sort du fond (opacité, léger grossissement), chacun à son tour ;
    // anneau d'origine : s'écarte. Au retour, tout rentre ensemble.
    const rouge = alerte && ANNEAUX_ALERTE.has(anneau);
    return (
      <g key={id} className={p("ecart")} style={ecartDe(anneau)}>
        <g data-arc={id} className={p("rot")} style={rotation(anneau)}>
          <path
            d={d}
            className={cycle ? undefined : p("teinte")}
            fill={creux && !cycle ? COULEUR.creux : COULEUR.scene}
            // Couleur par style (et non par attribut) : la transition vers le rouge est douce ;
            // les arcs qui sortent du fond gardent leur animation de teinte
            style={cycle ? undefined : { fill: rouge ? (creux ? ALERTE.creux : ALERTE.scene) : undefined }}
            opacity={cycle ? 0 : undefined}
          >
            {/* à plat, l'arc se fond dans le fond sans masquer les anneaux qu'il recouvre */}
            {cycle && <animate attributeName="opacity" values="0;1;1;0;0" {...cycle} />}
            {/* un creux prend sa teinte en se creusant */}
            {creux && cycle && (
              <animate attributeName="fill" values={[COULEUR.scene, COULEUR.creux, COULEUR.creux, COULEUR.scene, COULEUR.scene].join(";")} {...cycle} />
            )}
          </path>
        </g>
      </g>
    );
  };

  // Carré : anneaux (rayon max 420) + marge pour les ombres ; même centre, donc même origine de rotation
  const cadre = carre ? `${CX - 490} ${CY - 490} 980 980` : `0 0 ${L} ${H}`;

  return (
    <svg
      ref={svgRef}
      viewBox={cadre}
      className={className}
      style={{ display: "block", width: "100%", height: "auto", ...style }}
      {...(titre ? { role: "img", "aria-label": titre } : { "aria-hidden": true })}
    >
      <style>{css}</style>
      <defs>
        {!simple && Object.entries(FILTRES).map(([nom, def]) => <Filtre key={nom} id={p(nom)} def={def} />)}
        {avecCycles &&
          ARCS.filter(([id]) => CYCLES[id]).map(([id, , niveau]) => (
            <Filtre key={id} id={p(`f-${id}`)} def={FILTRES[niveau]} cycle={reglageCycle(CYCLES[id])} />
          ))}
      </defs>
      {fond && <rect width={L} height={H} fill={COULEUR.scene} />}
      {calques.map(({ cle, arcs }, i) => {
        const fixes = arcs.filter((a) => !(avecCycles && CYCLES[a.id]));
        const mobiles = arcs.filter((a) => avecCycles && CYCLES[a.id]);
        const entree = intro ? { className: p("calque"), style: { animationDelay: `${i * 180}ms` } } : {};
        if (simple) {
          // Ombres du calque sous tous ses arcs, comme le feMerge des filtres
          return (
            <g key={cle} {...entree}>
              {fixes.map(ombresLegeres)}
              {fixes.map((a) => arcTournant(a, null))}
            </g>
          );
        }
        return (
          <g key={cle} {...entree}>
            {fixes.length > 0 && <g filter={`url(#${p(fixes[0].niveau)})`}>{fixes.map((a) => arcTournant(a, null))}</g>}
            {/* chaque arc qui sort du fond a son propre filtre animé, à la même profondeur */}
            {mobiles.map((a) => (
              <g key={a.id} filter={`url(#${p(`f-${a.id}`)})`}>
                {arcTournant(a, reglageCycle(CYCLES[a.id]))}
              </g>
            ))}
          </g>
        );
      })}
    </svg>
  );
}
