// "Watch it being built": toca o BuildDoc por cima do desenho de agora e volta para ele. Só isto pinta algo que não está acontecendo, e só quando a pessoa
// pede.

import {redraw, set, state} from "./state.js";

/** `state.replay` = {nodes: {<nó>: {state, progress, by}}, badge, messages}. A coluna do agente mostra `messages` enquanto ele existe. */
export function replay({seconds, frames}) {
  const now = {nodes: {}, badge: null, messages: []};
  set({replay: now});
  for (const frame of frames) after(frame.t, now, () => {
    Object.assign(now.nodes, frame.nodes);
    if (frame.badge) now.badge = frame.badge;
    if (frame.message) now.messages = [...now.messages, frame.message];
    redraw();
  });
  after(seconds, now, () => set({replay: null}));
}

/** Outra tela aberta ou outro replay começado: este para. */
const after = (seconds, mine, run) => (seconds ? setTimeout(() => state.replay === mine && run(), seconds * 1000) : run());
