// Connections (docs/pipelines/telas/Connections.png): as contas de IA, a nuvem, os bancos com senha e as outras contas.

import {receiver} from "./act.js";
import {button, mark, tone} from "./bits.js";
import {icon} from "./icons.js";
import {menu} from "./over.js";
import {Page} from "./pages.js";
import {h} from "./view.js";

export const Connections = (shown) => Page(shown, shown && [
  Group("AI accounts", null,
    h("div.assistants", null, shown.ai.map(Assistant)), Promised(shown.ai_note)),
  Group("Your cloud", shown.clouds_text,
    h("div.accounts", null, shown.clouds.map((card) => Account(card, 25))), shown.found && Found(shown.found), shown.found_note && Promised(shown.found_note)),
  !!shown.databases.length && Group("Databases with a host and password", null,
    h("div.accounts", null, shown.databases.map((card) => Account(card, 23))), h("div.row", null, button(shown.databases_add, receiver()))),
  Group("Other accounts, one click", null,
    h("div.accounts", null, shown.others.map((card) => Account(card, 23))),
    !shown.databases.length && h("div.row", null, button(shown.databases_add, receiver()))),
  shown.pages && h("p.promise", {key: "pages"}, icon("monitor", 15), h("span", null, shown.pages.text), button(shown.pages.action, receiver())),
]);

const Group = (title, text, ...children) => h("section.group", {key: title, "aria-label": title},
  h("div", null, h("h2", null, title), text && h("p", null, text)), children);

/** O que o Racky promete sobre um login: uma linha com cadeado. */
const Promised = (text) => h("p.promise", null, icon("lock", 15), h("span", null, text));

/** Estado, menu, aviso curto e botão de uma conta, nesta ordem. Aviso ao lado de um botão não cabe: vai para a linha de baixo, ver `below`. */
const Ends = (card) => [
  card.note && !below(card) && h("span.small.note", null, card.note),
  card.state && (card.menu.length
    ? h("button.status", {class: tone(card.state.tone), type: "button", "aria-haspopup": "menu", "aria-label": `${card.title}: ${card.state.text}`,
      on: {click: (event) => menu(event, card.menu, receiver(), card.title)}}, card.state.text)
    : h("span.status", {class: tone(card.state.tone)}, card.state.text)),
  !card.state && !!card.menu.length && h("button.quiet.square", {type: "button", "aria-haspopup": "menu", "aria-label": `${card.title}: More`,
    on: {click: (event) => menu(event, card.menu, receiver(), card.title)}}, icon("more", 16)),
  button(card.action, receiver(), {"aria-label": card.action && `${card.title}: ${card.action.label}`}),
];
const below = (card) => !!(card.note && (card.action || card.state));

const Words = (card) => h("div.words", null, h("h3.cut", null, card.title), h("div.small.cut", {class: card.mono ? "mono" : ""}, card.text));

const Account = (card, size) => h("section.account", {key: card.id, class: card.selected ? "chosen" : ""},
  h("div.line-up", null, h("span.ico.big", null, mark(card.mark, size)), Words(card), Ends(card)),
  below(card) && h("p.small", null, card.note));

const Assistant = (card) => h("section.assistant", {key: card.id},
  h("div.line-up", null, h("span.ico.big", null, mark(card.mark, 24)), h("div.words", null, h("h3", null, card.title), h("div", null, card.text)), Ends(card)),
  !!card.places?.length && h("div.places", null, card.places.map((place) => h("span", {key: place}, icon("check", 14, 2.2), place))),
  below(card) && h("p", null, card.note));

/** O que já existe na nuvem em que a pessoa entrou. */
const Found = ({mark: logo, title, text, items}) => h("section.found.pop", {key: "found"},
  h("header", null, h("h3", null, mark(logo, 17), title.map((word) => h("span", null, word))), h("span.small", null, text)),
  h("div.things", null, items.map((card) => h("div.thing", {key: card.id},
    h("div.line-up", null, h("span.ico", null, mark(card.mark, 20)), Words(card), Ends(card)), below(card) && h("p.small", null, card.note)))));
