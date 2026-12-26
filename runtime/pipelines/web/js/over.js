// O que aparece por cima da página: avisos embaixo, confirmação, menus e folhas. Um de cada, e o fundo fica parado (`inert`) enquanto isso.

import {button, mark} from "./bits.js";
import {icon} from "./icons.js";
import {get} from "./net.js";
import {sheets} from "./sheets.js";
import {doc, redraw, set, state} from "./state.js";
import {h} from "./view.js";

export const covered = () => !!(state.ask || state.sheet || state.menu || state.rail);

/** Fecha o que está mais por cima. Falso quando não havia nada. */
export function closeTop() {
  if (state.ask) state.ask.answer(false);
  else if (state.menu) set({menu: null});
  else if (state.sheet) set({sheet: null});
  else if (state.rail) set({rail: false});
  else return false;
  return true;
}

/** `ref` da raiz do que abre: leva o foco para dentro e, ao fechar, devolve a quem abriu. */
const openers = new WeakMap();
export function enter(el, focused) {
  let back = focused;
  while (back && !back.isConnected) back = openers.get(back.closest(".pop"));      // quem abriu estava em outra coisa que acabou de fechar
  openers.set(el, back);
  (el.querySelector("[data-first]") ?? el.querySelector("input, textarea, select")
    ?? el.querySelector("button:not([aria-disabled])") ?? el).focus({preventScroll: true});
  return () => queueMicrotask(() => document.activeElement === document.body && back?.isConnected && back.focus({preventScroll: true}));
}

// ---- avisos

let count = 0;
/** Um aviso embaixo por 4 s. Um não (`bad`) espera a pessoa fechar: pode ter um botão. `stay` fica até quem chamou fechar, com a função devolvida. */
export function say({text, action = null, bad = false, stay = false}) {
  const one = {id: ++count, text, action, bad};
  set({says: [...state.says.filter((said) => said.text !== text), one].slice(-3)});
  if (!bad && !stay) setTimeout(() => hush(one.id), 4000);
  return () => hush(one.id);
}
/** A pessoa fez outra coisa: o não de antes já foi lido, e não pode ficar por cima do que ela faz agora. */
export const calm = () => state.says.some((one) => one.bad) && set({says: state.says.filter((one) => !one.bad)});
const hush = (id) => set({says: state.says.filter((one) => one.id !== id)});

const Says = () => h("div.says", {key: "says"}, state.says.map((one) => h("div.say.pop", {key: one.id, role: one.bad ? "alert" : "status"},
  h("span", null, one.text), button(one.action), one.bad && h("button.quiet.square", {type: "button", "aria-label": "Close", on: {click: () => hush(one.id)}},
    icon("cross", 15)))));

// ---- confirmação

/** Pergunta antes de fazer. O foco nasce em Cancel, e nenhuma tecla confirma sozinha. */
export const confirm = (action) => new Promise((answer) => set({menu: null, ask: {action, answer: (yes) => {
  set({ask: null});
  answer(yes);
}}}));

const Ask = ({action, answer}) => h("div.veil", {key: "ask"}, h("div.dialog.pop",
  {role: "alertdialog", "aria-modal": "true", "aria-label": action.label, "aria-describedby": "ask", tabindex: "-1", ref: enter},
  h("p", {id: "ask"}, action.ask),
  h("div.row.end", null,
    h("button.do.outline", {type: "button", "data-first": true, on: {click: () => answer(false)}}, "Cancel"),
    h("button.do", {type: "button", class: action.style === "danger" ? "danger" : "primary", on: {click: () => answer(true)}}, action.label))));

// ---- menus

/** Abre `items` (lista de `Action`) embaixo do elemento, ou no ponto do mouse. `to` é quem recebe, ver `act`. */
export function menu(event, items, to, label) {
  event.preventDefault();
  const from = event.currentTarget.getBoundingClientRect(), mouse = event.type === "contextmenu" && (event.clientX || event.clientY);
  set({menu: {items, to, label, x: mouse ? event.clientX : from.left, y: mouse ? event.clientY : from.bottom + 6}});
}

const Menu = ({items, to, label, x, y}) => h("div.catch", {key: "menu",
  on: {pointerdown: (event) => event.target === event.currentTarget && set({menu: null}), contextmenu: (event) => event.preventDefault()}},
  h("div.menu-pop.pop", {role: "menu", "aria-label": label, style: {left: `${x}px`, top: `${y}px`}, tabindex: "-1", ref: fit, on: {keydown: walk}},
    items.map((item) => button(item.off ? {...item, label: h("span", null, item.label, h("small", null, item.off))} : item, to,
      {role: "menuitem", tabindex: "-1", key: item.id + item.label, before: () => set({menu: null})}))));

/** Perto da borda, o menu anda para dentro da janela. */
function fit(el, focused) {
  const size = el.getBoundingClientRect();
  el.style.setProperty("left", `${Math.max(8, Math.min(size.left, innerWidth - el.offsetWidth - 8))}px`);
  el.style.setProperty("top", `${Math.max(8, Math.min(size.top, innerHeight - el.offsetHeight - 8))}px`);
  return enter(el, focused);
}

function walk(event) {
  const items = [...event.currentTarget.querySelectorAll("button")], at = items.indexOf(document.activeElement);
  const next = {ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1}[event.key];
  if (event.key === "Tab") set({menu: null});
  if (next == null && event.key !== "Tab") return;
  event.preventDefault();
  items.at(next % items.length)?.focus();
}

// ---- folhas

/** Abre a folha `kind` de sheets.js com o que ela precisa. De novo com outro valor (`{...state.sheet, q}`), busca de novo e deixa a antiga até a nova chegar.
 *  */
export async function sheet(wanted) {
  const {path} = sheets[wanted.kind];
  set({sheet: {...wanted, doc: wanted.doc ?? null}, menu: null});
  if (!path) return;
  const asked = state.sheet;
  try {
    asked.doc = await get(path(wanted));
  } catch (no) {
    if (state.sheet === asked) set({sheet: null});
    return say({text: no.text, action: no.action, bad: true});
  }
  redraw();
}

/** `ref` do miolo que acabou de chegar: o foco que estava no Close, ou que sumiu com o miolo antigo, vai para onde a pessoa começa. */
export function land(el) {
  const now = document.activeElement;
  if (now === document.body || now?.matches(".sheet, .sheet > header button"))
    (el.querySelector("[data-first]") ?? el.querySelector("input, textarea, button:not([aria-disabled])"))?.focus({preventScroll: true});
}

function Sheet(open) {
  const {topic, draw, label, large} = sheets[open.kind], shown = topic ? doc(topic(open)) : open.doc;
  return h("div.veil", {key: "sheet", on: {pointerdown: (event) => event.target === event.currentTarget && set({sheet: null})}},
    h("section.sheet.pop", {class: `${large ? "large" : ""} ${shown ? "" : "waiting"}`, role: "dialog", "aria-modal": "true",
      "aria-label": shown?.title ?? label, tabindex: "-1", ref: enter},
      h("header", null, shown?.mark && mark(shown.mark, 22), h("h2", null, shown?.title ?? label),
        h("button.quiet.square", {type: "button", "aria-label": "Close", on: {click: () => set({sheet: null})}},
        icon("cross", 15))),
      shown && h("div.leaf", {key: "leaf", ref: land}, draw ? draw(shown, open) : h("p.dim", null, "Update Racky to see this."))));
}

export const Over = () => [state.menu && Menu(state.menu), state.sheet && Sheet(state.sheet), state.ask && Ask(state.ask), Says()];
