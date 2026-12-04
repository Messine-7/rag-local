// Réponse lue phrase par phrase : la première phrase part à la synthèse vocale pendant que le
// modèle écrit la suite, au lieu d'attendre la réponse complète.

const MIN_CHARS = 60; // plus court : on attend la phrase suivante (moins d'appels, voix plus fluide)
// Fin de phrase : . ! ? … ou : suivis d'un espace ; ou un saut de ligne. Pas un point décimal
// (« 3.5 ») ni une abréviation collée au mot suivant.
const BOUNDARY = /(?:[.!?…:]+["»)\]]*\s+|\n+)/g;

export interface Split {
  sentences: string[]; // prêtes à être lues
  rest: string; // début de phrase, en attente de la suite
}

/** Découpe le texte reçu jusqu'ici ; final : la réponse est complète, tout est à lire. */
export function takeSentences(text: string, final = false): Split {
  const sentences: string[] = [];
  let start = 0;
  let current = "";
  BOUNDARY.lastIndex = 0;
  for (let match = BOUNDARY.exec(text); match; match = BOUNDARY.exec(text)) {
    const end = match.index + match[0].length;
    current += text.slice(start, end);
    start = end;
    if (current.trim().length >= MIN_CHARS) {
      sentences.push(current.trim());
      current = "";
    }
  }
  let rest = current + text.slice(start);
  if (final) {
    if (rest.trim()) sentences.push(rest.trim());
    rest = "";
  }
  return { sentences, rest };
}
