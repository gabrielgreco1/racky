// A moldura: a barra de cima, a lateral e a página do meio.

import {receiver} from "./act.js";
import {bars, button, mark, tone} from "./bits.js";
import {icon} from "./icons.js";
import {enter, menu} from "./over.js";
import {pages} from "./pages.js";
import {address, go, set, state} from "./state.js";
import {h, part} from "./view.js";

const MENU = [["pipelines", "Pipelines"], ["sessions", "Sessions"], ["computers", "Computers"], ["data", "Data"], ["connections", "Connections"],
  ["library", "Library"]];
const narrow = matchMedia("(max-width: 1240px)");

export function App() {
  const home = state.docs.get("home") ?? null, {at} = state;
  return h("div.app", {class: state.down ? "down" : "", inert: !!(state.ask || state.sheet || state.menu || state.rail)},
    part(Top, home, address(at)),
    h("div.work", null, part(Side, home, at), h("main", {class: `on-${at.page}`, tabindex: "-1"}, (pages[at.page] ?? pages.other).draw(at))));
}

/** O endereço aparece como o navegador o mostra: a porta é a do dia. */
const Top = (home, path) => h("div.top", null,
  h("span.name", null, h("img", {src: "/assets/racky.png", alt: "", width: 22, height: 22}), "Racky"),
  h("span.address.mono", null, location.host + path),
  home?.status && h("span.running", null, icon("monitor", 15), home.status.text));

/** Um link que abre aqui dentro. Com ⌘ ou o botão do meio, o navegador faz o de sempre. */
export const link = (at, props, ...children) => h("a", {...props, href: address(at), on: {...props.on, click: (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
  event.preventDefault();
  if (!props.instead?.()) go(at);
}}, instead: null}, ...children);

function Side(home, at) {
  const inside = at.page === "pipeline" ? "pipelines" : at.page === "chat" ? "sessions" : at.page;
  return h("nav.side", {"aria-label": "Racky"},
    h("div.menu", null, MENU.map(([page, label]) => link({page}, {
      key: page, class: "nav", title: label, "aria-current": page === inside ? "page" : null,
        "aria-label": page === "pipelines" && home?.needs.length ? `${label}, ${home.needs.length} waiting for you` : label,
      instead: () => page === "pipelines" && narrow.matches && (set({rail: true}), true),
    }, icon(page === "sessions" ? "terminal" : page === "computers" ? "monitor" : page, 17), h("span.lbl", null, label),
      page === "pipelines" && !!home?.needs.length && h("span.waiting-dot")))),
    home && Lists(home, at));
}

const Lists = (home, at) => [
  !!home.needs.length && h("section.needs", {key: "needs", "aria-label": "Needs You"}, h("h2", null, "Needs You"),
    home.needs.map((need) => h("div.need", {key: need.id, class: need.other && "two"},
    h("div.words", null, h("div.strong", null, need.title), h("div.small.ink", {class: tone(need.tone)}, need.text)),
      need.other && button(need.other, receiver(need.pipeline)), button(need.action, receiver(need.pipeline))))),
  h("section.pipes", {key: "pipelines", "aria-label": "Pipelines"},
    h("h2", null, "Pipelines", button({...home.new, icon: "plus"}, undefined, {bare: true, size: 15, class: "add"})),
    home.pipelines.map((one) => Pipe(one, one.name === at.name))),
  !!home.agents.length && h("section.agents", {key: "agents", "aria-label": "Agents"}, h("h2", null, "Agents"),
    home.agents.map((one) => link({page: "chat", id: one.id}, {key: one.id, class: "nav", "aria-current": at.id === one.id ? "page" : null},
      mark(one.mark, 16), h("span.cut", null, one.title)))),
];

/** Uma linha de pipeline: na lateral e na página que lista todos. O clique direito abre o menu dela. */
const Pipe = (one, chosen) => link({page: "pipeline", name: one.name, view: "steps"}, {
  key: one.name, class: "nav pipe", "aria-current": chosen ? "page" : null, on: {contextmenu: (event) => menu(event, one.menu, receiver(one.name), one.name)},
}, h("span.words", null, h("span.strong.cut", null, one.name), h("span.small.cut", null, one.text)), one.dot && h("span.dot", {class: tone(one.dot)}),
one.marks && h("span.marks", {"aria-hidden": "true"}, one.marks.map((it) => mark(it, 14))),
  one.bars && h("span.bars.little", {"aria-hidden": "true"}, bars(one.bars)));

/** Com a lateral em ícones, Pipelines abre a lista inteira por cima. */
export const Rail = () => state.rail && state.docs.has("home") && h("div.catch",
  {key: "rail", on: {pointerdown: (event) => event.target === event.currentTarget && set({rail: false})}},
  h("div.rail.pop", {role: "dialog", "aria-label": "Pipelines", tabindex: "-1", ref: enter}, Lists(state.docs.get("home"), state.at)));
