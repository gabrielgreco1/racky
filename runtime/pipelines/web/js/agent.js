// A coluna do agente: o que ele está fazendo, a conversa, o que ele pergunta e o campo de pedir. `doc` é o AgentDoc de `agent/<name>`, ou null.
//
// O campo guarda o texto em `state.drafts` ("agent/<name>"): é ali que `ui.write` põe o dele. `replayed` são as mensagens de "Watch it being built".

import {post, receiver, select} from "./act.js";
import {button, mark, tone} from "./bits.js";
import {icon} from "./icons.js";
import {Markdown} from "./markdown.js";
import {flipFix, Switch} from "./review.js";
import {redraw, state} from "./state.js";
import {steady} from "./steady.js";
import {h, part} from "./view.js";

export function Agent(doc, name, replayed) {
  if (!doc) return h("div.talk", null, h("header"));
  const {agent, building, questions, needs, auto_fix: auto, suggestion} = doc, to = receiver(name);
  return h("div.talk", null,
    h("header", null, mark({logo: agent.id}, 22), h("div.words", null, h("h2.strong", null, agent.title), h("div.plan-of", null, agent.text)),
      h("span.doing", {class: `ink ${tone(doc.state.tone)}`, role: "status"}, doc.state.text)),
    !replayed && !!building.length && h("section.building", {"aria-label": "Being built now"}, h("h3", null, "Being built now"),
      Some(building, 6, `building/${name}`, (one) => Job(one, name))),
    h("div.messages", {"aria-live": "polite", key: replayed ? "replay" : name, ref: steady(true)},
      (replayed ?? doc.messages).map((one) => ({...part(Message, one.kind, one.title, one.text, one.tone, one.mark && JSON.stringify(one.mark)), key: one.id})),
      !replayed && [questions.map((one) => Question(one, agent, name, to)), Some(needs, 3, `needs/${name}`, (one) => h("div.asks-you.row-of", {key: one.id},
        mark(one.mark, 22), h("span", null, one.text), button(one.action, to)))]),
    h("div.asking", null,
      auto && Switch(auto.on, auto.title, auto.text, () => flipFix(auto, to)),
      suggestion && h("button.quiet.idea", {type: "button", on: {click: () => post(to, "ask", {text: suggestion.text})}},
        mark(suggestion.mark, 16), suggestion.text),
      Field(doc.ask, name, to)));
}

/** Os primeiros, e um botão que conta e mostra o resto. */
function Some(list, most, key, draw) {
  const all = state.opened.has(key) || list.length <= most;
  return [(all ? list : list.slice(0, most)).map(draw), !all && h("button.quiet.others", {key: "others", type: "button", on: {click: () => {
    state.opened.add(key);
    again();
  }}}, `${list.length - most} more`)];
}

function again() {
  state.turn++;
  redraw();
}

const Job = (one, name) => h("button.quiet.job", {key: one.node, type: "button", on: {click: () => select({pipeline: name, node: one.node})}},
  mark(one.mark, 22),
  h("span.job-words", null, h("span.job-line", null, h("span.job-name", null, one.title), h("span.job-stage", null, one.stage)),
    h("span.track", {role: "progressbar", "aria-label": one.title, "aria-valuenow": Math.round(one.progress * 100)},
      h("span", {style: {width: `${one.progress * 100}%`}}))), one.by && mark({logo: one.by}, 16));

function Message(kind, title, text, how, logo) {
  if (kind === "user") return h("div.from-you.row-of", null, text);
  if (kind === "say") return h("div.says-it.row-of", null, Markdown(text));
  return h("div.fact.row-of", null, logo ? h("span.fact-mark", null, mark(JSON.parse(logo), 16)) : h("span.dot", {class: tone(how)}),
    h("div", null, title && h("div.fact-title", null, title), text && h("div.fact-text", null, text)));
}

// ---- perguntas

/** A primeira opção é a do agente. Respondida, a pergunta vira uma linha. */
function Question(one, agent, name, to) {
  if (one.answer != null) return h("div.answered.row-of", {key: one.id}, mark(one.mark, 16), h("span", null, h("span.dim", null, one.text), " ", one.answer));
  const key = `answer/${name}/${one.id}`, draft = state.drafts.get(key) ?? "";
  const answer = async (text) => {
    if (!text.trim() || !await post(to, "answer", {question: one.id, text: text.trim()})) return;
    if (state.drafts.get(key) === text) state.drafts.delete(key);
    again();
  };
  return h("div.asked-one.row-of", {key: one.id, role: "group", "aria-label": one.text},
    h("div.asks-text", null, mark(one.mark, 16), h("span", null, one.text)),
    one.options.map((text, i) => h("button.quiet.answer", {key: text, type: "button", on: {click: () => answer(text)}}, h("span", null, text),
      i === 0 && h("span.choice-of", null, `${agent.title.split(" ")[0]}'s choice`))),
    Writing({key, draft, label: one.text, placeholder: "Your answer", send: answer}));
}

// ---- o campo

function Field(ask, name, to) {
  const key = `agent/${name}`, draft = state.drafts.get(key) ?? "";
  if (ask.off) return h("p.dim", null, ask.off);
  return Writing({key, draft, label: ask.placeholder, placeholder: ask.placeholder, main: true, send: async (text) => {
    if (!text.trim() || !await post(to, "ask", {text: text.trim()})) return;
    if (state.drafts.get(key) === text) state.drafts.set(key, "");
    again();
  }});
}

/** Cresce com o texto. ⌘⏎ ou Ctrl+Enter manda o que está no campo naquela hora, desenhado ou não; Enter sozinho é outra linha. */
const Writing = ({key, draft, label, placeholder, main, send}) => h("form.writing", {on: {submit: (event) => {
  event.preventDefault();
  send(event.currentTarget.querySelector("textarea").value);
}}}, h("div.grows", {"data-text": `${draft} `}, h("textarea", {rows: "1", placeholder, "aria-label": label, value: draft,
  "data-agent-field": main ? "" : null, on: {
  input: ({target}) => {
    state.drafts.set(key, target.value);
    again();
  },
  keydown: (event) => {
    if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.isComposing) return;
    event.preventDefault();
    send(event.target.value);
  }}})), h("button.send", {type: "submit", "aria-label": "Send"}, icon("send", 16, 2)));
