// Começa aqui: a sessão, o endereço, os fluxos e o desenho.

import {arrived, focusCanvas, letGo} from "./canvas.js";
import {App, Rail} from "./frame.js";
import {start, follow} from "./net.js";
import {Over, closeTop} from "./over.js";
import {pages} from "./pages.js";
import * as panel from "./panel-doc.js";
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

const pageTopics = () => (pages[state.at.page] ?? pages.other).topics(state.at);

/** Cada lugar da página acompanha o que está mostrando agora. Chamar de novo com os mesmos tópicos não faz nada. */
function listen() {
  const below = panelTopic(), topic = state.sheet && sheets[state.sheet.kind].topic?.(state.sheet);
  follow("home", ["home"]);
  follow("page", pageTopics());
  panel.watch();
  follow("panel", below ? [below] : []);
  follow("sheet", topic ? [topic] : []);
}

const hears = {
  doc(topic, doc) {
    if (topic === "home" && lists(state.docs.get(topic)) && !lists(doc)) go({page: "pipelines"}, {replace: true});
    if (topic === pageTopics()[0]) (pages[state.at.page] ?? pages.other).heard?.(doc, state.docs.get(topic));
    state.docs.delete(topic);
    state.docs.set(topic, doc);
    for (const old of [...state.docs.keys()].slice(0, -KEPT)) if (old !== "home") state.docs.delete(old);
    panel.heard(topic, doc);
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
    if (topic === pageTopics()[0]) go({page: state.at.page === "chat" ? "sessions" : "pipelines"}, {replace: true});
    if (topic === panelTopic()) {             // a caixa saiu do desenho: fica a que o documento sugere
      panel.gone(topic);
      choose(doc(`pipeline/${state.at.name}/${state.at.view}`)?.select ?? null);
    }
    if (state.sheet && topic === sheets[state.sheet.kind].topic?.(state.sheet)) set({sheet: null});
    redraw();
  },
  refused: panel.refused,
  down(why) {
    if (why === state.down) return;
    letGo();
    set({down: why});
  },
  locked: () => set({locked: true}),
};

/** O pipeline aberto está na lista? Quem o removeu pode ter sido o app, com esta página aberta. */
const lists = (home) => home?.pipelines.some((one) => one.name === state.at.name);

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

/** Texto cortado mostra o inteiro quando o mouse para nele. */
document.addEventListener("mouseover", ({target}) => {
  const cut = target.closest?.(".cut");
  if (cut) cut.scrollWidth > cut.clientWidth ? cut.setAttribute("title", cut.textContent) : cut.removeAttribute("title");
});

state.locked = !await start(hears);
arrive();
