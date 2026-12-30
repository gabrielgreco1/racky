// As telas do meio, uma linha para cada endereço (ver `read`, em state.js).
//
//   topics(at)        os tópicos que a tela acompanha enquanto está aberta
//   draw(at)          o que ela desenha; o documento está em `doc(<tópico>)`
//   heard(doc, was)   opcional: chegou outro documento do primeiro tópico, e `was` ainda é o de antes
//
// Tela sem linha própria usa `other`: título, texto e o aviso de vazio que todo documento de página tem.

import {bars, button, mark, tone} from "./bits.js";
import {Chat, heardChat} from "./chat.js";
import {Connections} from "./connections.js";
import {link} from "./frame.js";
import {icon} from "./icons.js";
import {Computers, Data, Library, Sessions, heardData} from "./lists.js";
import {Pipeline} from "./pipeline.js";
import {doc, state} from "./state.js";
import {h} from "./view.js";

export const pages = {
  pipelines: {topics: () => [], draw: () => Pipelines(doc("home"))},
  pipeline: {topics: ({name, view}) => [`pipeline/${name}/${view}`, `agent/${name}`, `pulse/${name}`], draw: Pipeline},
  connections: {topics: () => ["connections"], draw: () => Connections(doc("connections"))},
  sessions: {topics: () => ["sessions"], draw: () => Sessions(doc("sessions"))},
  chat: {topics: ({id}) => [`chat/${id}`], draw: ({id}) => Chat(doc(`chat/${id}`)), heard: heardChat},
  computers: {topics: () => ["computers"], draw: () => Computers(doc("computers"))},
  data: {topics: () => ["data"], draw: () => Data(doc("data")), heard: heardData},
  library: {topics: () => ["library"], draw: () => Library(doc("library"))},
  other: {topics: ({page}) => [page], draw: ({page}) => Page(doc(page))},
};

/** A folha de Connections: uma coluna de até 1080, com título, frase e o que vier. `off` e `empty` são de todo documento de página. Com `off`, o que já se
 *  sabia continua embaixo do aviso. */
export const Page = (shown, ...children) => h("div.page", {key: state.at.page}, !shown ? state.slow && Opening() : shown.empty ? Empty(shown.empty) : [
  h("header", {key: "title"}, h("div.words", null, h("h1", null, shown.title), shown.text && h("p", null, shown.text)), shown.action && button(shown.action)),
  shown.off && h("p.promise", {key: "off", role: "status"}, icon("monitor", 15), h("span", null, shown.off)), children]);

export const Empty = ({title, text, action}, to) => h("div.empty", null, h("h2", null, title), text && h("p", null, text), button(action, to));

/** Meio segundo sem documento: diz o que está abrindo. Antes disso, só o fundo. */
export const Opening = (name = "") => h("div.opening", {role: "status"},
  `Opening ${name || {pipelines: "Pipelines", chat: "session"}[state.at.page] || state.at.page}`);

const Pipelines = (home) => Page(home && {title: "Pipelines", action: home.new, empty: home.pipelines.length ? null : home.empty},
  h("div.list", null, home?.pipelines.map((one) => link({page: "pipeline", name: one.name, view: "steps"}, {key: one.name, class: "item"},
  h("span.words", null, h("span.strong.cut", null, one.name), h("span.small.cut", null, one.text)), one.dot && h("span.dot", {class: tone(one.dot)}),
  one.marks && h("span.marks", {"aria-hidden": "true"}, one.marks.map((it) => mark(it, 18))),
    one.bars && h("span.bars.little", {"aria-hidden": "true"}, bars(one.bars))))));
