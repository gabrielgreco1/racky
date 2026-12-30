// O que espera um sim: o conserto e o plano. Tudo que entra no `hash` está aqui na tela, e nada daqui aprova sozinho.

import {act, post, select} from "./act.js";
import {fileMark, Path, Sign, spoken} from "./bodies.js";
import {icon} from "./icons.js";
import {button, mark, tone} from "./bits.js";
import {menu} from "./over.js";
import {openWith} from "./panel-doc.js";
import {h} from "./view.js";

const Warn = (text, action) => h("div.warning.t-warn", null, icon("alert", 15), h("span", null, text), button(action));

export const Fix = ({why, warnings = [], tested, files, hosts}) => h("div.review", null,
  why && h("p.why", null, why),
  h("div.tested", null, h("span.wide.caption", null, "Tested first"), tested.map((one) => h("span.tested-one", {key: one.text}, Sign(one.state),
    h("span", null, spoken(one.state), one.text)))),
  hosts?.map(({host, text}) => Warn(["New address: ", h("span.mono", null, host), ". ", text])),
  warnings.map((text) => Warn(text)),
  files.map((one) => h("div.box", {key: one.file}, h("div.box-head", null, one.mark ? mark(one.mark, 14) : fileMark(one.file),
    h("span.file-note", null, Path(one.file), h("span", null, `, ${one.note}`))),
  h("div.text.mono.diff", {tabindex: "0", role: "region", "aria-label": one.file}, h("div.wide-lines", null, one.lines.map(({op, text}) => h("span.ln",
    {class: op === "+" ? "add" : op === "-" ? "del" : ""}, `${op} ${text}`)))))));

// ---- plano

export function Plan(body, doc, to, name) {
  const {question, columns, rows, warnings, steps = [], files, keep_data: keep} = body, moving = rows.some((row) => row.state !== "todo" && row.change !== "keep");
  return h("div.sides.plan", null,
    question && h("div.question", {role: "radiogroup", "aria-label": question.title}, h("h2.strong", null, question.title),
      question.options.map((one) => h("button.quiet.lane-choice", {key: one.id, type: "button", role: "radio", "aria-checked": String(one.selected),
        on: {click: () => one.selected || post(to, "place.step", {node: doc.node, runs: one.id, why: ""})}}, h("span.radio"), mark(one.mark, 18),
          h("span.lane-words", null, h("span.lane-title", null, one.title), one.text && h("span.lane-text", null, one.text)))),
      question.text && h("p.why", {"aria-live": "polite"}, question.text)),
    h("div.planned", null, warnings.map((text) => Warn(text)), steps.map((one) => Warn(one.text, one.action)),
      keep && Switch(keep.on, keep.label, null, () => post(to, "remove", {keep_data: !keep.on})),
      h("table.grid.framed", null, h("thead", null, h("tr", null, columns.map((label) => h("th", {scope: "col"}, label)))),
        h("tbody", null, rows.map((row) => Item(row, body.does, moving)))),
      !!files.length && h("div.templates", null, files.map((one) => h("button.quiet.file", {key: one.path, type: "button", title: one.path, on: {click: () => {
        openWith(one.path);
        select({pipeline: name, tab: "code"});
      }}}, icon("file", 14), one.label)))));
}

/** O que muda numa linha, em palavras: a cor sozinha não conta para todo mundo. */
function notes({change, keeps, public: open}, does) {
  const lost = change === "delete" || change === "replace";
  return [lost && keeps ? ["bad", "has data, will be deleted"] : change === "delete" && does !== "remove" ? ["bad", "will be deleted"]
    : change === "replace" ? ["bad", "will be created again"] : change === "update" ? ["neutral", "will change"]
      : change === "keep" ? ["neutral", "stays as it is"] : null, open && ["warn", "open to the internet"]].filter(Boolean);
}

const Item = (row, does, moving) => h("tr", {key: `${row.kind} ${row.name}`, class: `to-${row.change}`},
  h("th", {scope: "row"}, h("span.with-mark", null, mark(row.mark, 16), row.kind)), h("td.mono", null, row.name),
  h("td", null, h("div.detail", null, h("span.detail-text", null, row.detail,
    notes(row, does).map(([how, text]) => h("span.note-on", {class: `ink ${tone(how)}`}, text)),
    row.error && h("span.wrong.ink.t-bad", null, row.error)), moving && row.change !== "keep" && Step(row.state))));

const STEP = {todo: "Waiting", doing: "Now", done: "Done", failed: "Failed"};
const Step = (state) => h("span.step-state", {role: "img", "aria-label": STEP[state], title: STEP[state]}, state === "done" ? Sign("ok")
  : h("span", {class: state === "doing" ? "wheel spin" : state === "failed" ? "dot t-bad" : "sign-of ring"}));

/** A conta e o preço, à esquerda do botão. Com outra conta para escolher, e nada criado ainda, é um botão que abre a lista. */
export function planCaption({caption, body, actions}, to) {
  if (!caption) return null;
  if (body.accounts.length < 2 || body.does === "remove" || !actions.some(({id}) => id === "plan.approve")) return h("span.caption.cut", null, caption);
  return h("button.quiet.from-account", {type: "button", "aria-haspopup": "menu", on: {click: (event) => menu(event, body.accounts.map((one) => ({
    id: "place.account", label: `${one.label}, ${one.text}`, style: "plain", args: {account: one.id}, off: one.off, ...(one.selected ? {icon: "check"} : {}),
  })), to, caption)}}, h("span.cut", null, caption));
}

/** Liga e desliga. `ask` = pergunta antes de ligar, ver `act`. */
export const Switch = (on, title, text, flip, more = {}) => h("button.switch", {type: "button", role: "switch", "aria-checked": String(on),
  on: {click: flip}, ...more},
  h("span.switch-words", null, h("span.switch-title", null, title), text && h("span.switch-text", null, text)),
  h("span.knob", {"aria-hidden": "true"}, h("span")));

export const flipFix = ({on, title, ask}, to) => act({id: "auto_fix", label: title, style: "primary", args: {on: !on}, ...(on ? {} : {ask})}, to);
