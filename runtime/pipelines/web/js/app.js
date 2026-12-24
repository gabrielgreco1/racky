// Começa aqui: a sessão, o endereço, os fluxos e o desenho.

import {arrived, focusCanvas, letGo} from "./canvas.js";
import {App, Rail} from "./frame.js";
import {start, follow} from "./net.js";
import {Over, closeTop} from "./over.js";
import {pages} from "./pages.js";
import {run} from "./pulse.js";
import {sheets} from "./sheets.js";
import {arrive, choose, doc, drawWith, go, panelTopic, redraw, set, state} from "./state.js";
import {h, mount} from "./view.js";

const KEPT = 24;       // documentos guardados para a tela já conhecida abrir na hora

/** Sem sessão não há nada para mostrar: só o app abre a página. */
const Locked = () => h("main.locked", null, h("img", {src: "/assets/racky.png", alt: "", width: 44, height: 44}), h("h1", null, "Open this page from Racky"),
  h("p", null, "In Racky, open Pipelines, click the name of a pipeline and choose Open in browser."));

const paint = mount(document.getElementById("page"), () => (state.locked ? Locked() : [App(), Rail(), ...Over()]));

drawWith(() => {
  if (!state.locked) listen();
  paint();
  document.title = state.at.page === "pipeline" ? `${state.at.name}, Racky` : "Racky";
});

/** Cada lugar da página acompanha o que está mostrando agora. Chamar de novo com os mesmos tópicos não faz nada. */
function listen() {
  const {at} = state, panel = panelTopic(), topic = state.sheet && sheets[state.sheet.kind].topic?.(state.sheet);
  follow("home", ["home"]);
  follow("page", (pages[at.page] ?? pages.other).topics(at));
  follow("panel", panel ? [panel] : []);
  follow("sheet", topic ? [topic] : []);
}

const hears = {
  doc(topic, doc) {
    state.docs.delete(topic);
    state.docs.set(topic, doc);
    for (const old of [...state.docs.keys()].slice(0, -KEPT)) if (old !== "home") state.docs.delete(old);
    if (topic === `pipeline/${state.at.name}/${state.at.view}`) opened(doc);
    redraw();
  },
  pulse(name, pulse) {
    const now = doc(`pipeline/${name}/steps`);
    if (state.held || !now || name !== state.at.name || state.at.view !== "steps") return;
    set({last: pulse});
    run(pulse, now);
  },
  gone(topic) {
    state.docs.delete(topic);
    if (topic === `pipeline/${state.at.name}/${state.at.view}`) go({page: "pipelines"}, {replace: true});
    if (state.sheet && topic === sheets[state.sheet.kind].topic?.(state.sheet)) set({sheet: null});
    redraw();
  },
  down(why) {
    if (why === state.down) return;
    letGo();
    set({down: why});
  },
  locked: () => set({locked: true}),
};

/** O documento sugere o que abrir; depois da primeira vez vale a escolha da pessoa. */
function opened(shown) {
  const where = `${state.at.name}/${state.at.view}`;
  arrived(shown);
  state.last = null;
  if (!state.picks.has(where) && shown.select) choose({...shown.select});
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || closeTop()) return;
  if (state.drag) letGo();
  else if (document.activeElement?.closest(".panel, .agent")) focusCanvas();
  else if (document.activeElement?.closest(".stage")) choose(null);
});
addEventListener("popstate", arrive);

state.locked = !await start(hears);
arrive();
