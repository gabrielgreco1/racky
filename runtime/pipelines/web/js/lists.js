// Sessions, Computers, Data e Library: as páginas que no app já existem, no desenho de Connections.

import {mark, tone} from "./bits.js";
import {link} from "./frame.js";
import {icon} from "./icons.js";
import {file, get} from "./net.js";
import {say} from "./over.js";
import {Page} from "./pages.js";
import {redraw, set, state} from "./state.js";
import {Table} from "./table.js";
import {h, part} from "./view.js";

const Badge = ({text, tone: name}) => h("span.badge", {class: tone(name)}, text);
const Words = ({title, text}) => h("span.words", null, h("span.strong.cut", null, title), h("span.small.cut", null, text));

export const Sessions = (shown) => Page(shown, h("div.list", null, shown?.rows.map((one) => link({page: "chat", id: one.id}, {key: one.id, class: "item"},
  mark(one.mark, 24), Words(one), Badge(one.state)))));

// ---- computadores

export const Computers = (shown) => Page(shown, h("div.computers", null, shown?.items.map((one) => {
  const inside = [h("span.picture", null, picture(one)), h("span.about", null, Words(one), Badge(one.state)),
    h("span.place", null, icon("monitor", 14), h("span.cut", null, one.where))];
  return one.session ? link({page: "chat", id: one.session}, {key: one.id, class: "computer"}, inside) : h("div.computer", {key: one.id}, inside);
})));

/** A foto pede a chave, então vem por `fetch`. A de antes fica até a nova chegar, e enquanto uma vem ninguém pede outra: a tela anda na velocidade que dá. */
const taken = new Map();             // computador → {version, url, coming}

function picture({id, title, picture: version}) {
  const one = taken.get(id) ?? {version: null, url: "", coming: false};
  if (version && version !== one.version && !one.coming) take(id, version, one);
  return version && one.url ? h("img", {src: one.url, alt: `The screen of ${title}`, draggable: "false", ref: () => () => drop(id)}) : icon("monitor", 30, 1.2);
}

async function take(id, version, one) {
  taken.set(id, Object.assign(one, {version, coming: true}));
  const blob = await file(`/api/computers/${encodeURIComponent(id)}/picture?` + new URLSearchParams({v: version})).catch(() => null), old = one.url;
  one.coming = false;
  if (state.at.page !== "computers") return drop(id);              // saiu da tela enquanto ela vinha
  if (blob && taken.get(id) === one) one.url = URL.createObjectURL(blob);
  redraw();                                                        // mostra esta, e pede a próxima se já houver
  if (blob && old) setTimeout(() => URL.revokeObjectURL(old), 1000);      // o navegador ainda mostra a antiga enquanto abre a nova
}

function drop(id) {
  URL.revokeObjectURL(taken.get(id)?.url);
  taken.delete(id);
}

// ---- dados

export function Data(shown) {
  const {id, table} = state.table ?? {id: shown?.selected, table: shown?.table}, chosen = shown?.items.find((one) => one.id === id);
  return Page(shown, h("div.tables", null,
    h("div.names", {role: "group", "aria-label": shown?.title}, shown?.items.map((one) => h("button.one-table", {
      key: one.id, type: "button", "aria-pressed": String(one.id === id), on: {click: () => (one.id === shown.selected ? set({table: null}) : read(one.id))},
    }, mark(one.mark, 20), Words(one)))),
    table ? h("section.rows", {key: id}, h("p.dim", {role: "status"}, table.caption), part(Table, table, table.caption),
      table.more && h("div.row", null, h("button.do.outline", {type: "button", on: {click: () => read(id, table)}}, "More")))
      : chosen && h("p.dim.late", {key: "opening", role: "status"}, `Opening ${chosen.title}`)));
}

/** O fluxo só traz uma tabela: outra, ou mais linhas depois das de `from`, é um pedido. */
async function read(id, from = null) {
  if (from && state.table?.coming) return;
  const now = {id, table: from ?? (state.table?.id === id ? state.table.table : null), long: !!from, coming: true};
  set({table: now});
  try {
    const {table} = await get("/api/data?" + new URLSearchParams({id, ...(from ? {after: from.more} : {})}));
    if (state.table === now) set({table: table && {...now, coming: false, table: from ? {...table, rows: [...from.rows, ...table.rows]} : table}});
  } catch (no) {
    if (state.table === now) set({table: from ? {...now, coming: false} : null});
    say({text: no.text, action: no.action, bad: true});
  }
}

/** Chegou dado novo. A tabela escolhida se atualiza junto; a que a pessoa já rolou para baixo fica quieta até ela abrir de novo. */
export function heardData() {
  if (state.table && !state.table.long && !state.table.coming) read(state.table.id);
}

// ---- biblioteca

export function Library(shown) {
  const asked = (state.drafts.get("library") ?? "").trim().toLowerCase();
  const fits = (list) => list.filter((one) => `${one.title} ${one.text} ${one.kind}`.toLowerCase().includes(asked));
  const cards = (list) => h("div.accounts", null, fits(list).map((one) => h("section.account", {key: one.id},
    h("div.line-up", null, h("span.ico.big", null, mark(one.mark, 23)), h("div.words", null, h("h3.cut", null, one.title), h("div.small", null, one.text)),
      h("span.small.note", null, one.kind)))));
  return Page(shown, shown && [
    Search("library", redraw),
    !!fits(shown.yours).length && h("section.group", {key: "yours", "aria-label": "Yours"}, h("h2", null, "Yours"), cards(shown.yours)),
    !!fits(shown.items).length && h("section.group", {key: "all", "aria-label": "All connectors"}, h("h2", null, "All connectors"), cards(shown.items)),
    asked && !fits([...shown.yours, ...shown.items]).length && h("p.dim", {role: "status"}, `Nothing here called "${asked}".`),
  ]);
}

/** O campo de busca, igual na Library e nas folhas de Add. O texto mora em `state.drafts`, sob `key`. */
export const Search = (key, heard, more = {}) => h("label.search", {key: "search"}, icon("search", 15), h("input", {
  type: "search", placeholder: "Search", "aria-label": "Search", autocomplete: "off", spellcheck: "false", value: state.drafts.get(key) ?? "", ...more,
  on: {input: ({target}) => {
    state.drafts.set(key, target.value);
    heard(target.value);
  }},
}));
