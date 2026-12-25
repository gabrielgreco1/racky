// Os ajustes de uma caixa. O que a pessoa digita fica em `state.drafts` até ela salvar, e um documento novo não apaga.

import {post} from "./act.js";
import {icon} from "./icons.js";
import {mark} from "./bits.js";
import {now} from "./panel-doc.js";
import {Switch} from "./review.js";
import {redraw, state} from "./state.js";
import {h} from "./view.js";

const place = (name, node) => `settings/${name}/${node}`;
const typed = (name, node) => state.drafts.get(place(name, node)) ?? {};
const alike = (a, b) => JSON.stringify(a ?? "") === JSON.stringify(b ?? "");

function keep(name, node, change) {
  state.drafts.set(place(name, node), {...typed(name, node), ...change});
  now.turn++;
  redraw();
}

/** Só o que mudou, com número em forma de número. */
function changes(doc, name) {
  const mine = typed(name, doc.node), all = doc.body.groups.flatMap((group) => group.fields);
  return Object.fromEntries(all.filter((one) => Object.hasOwn(mine, one.id) && !alike(mine[one.id], one.value)).map((one) => [one.id, mine[one.id]]));
}

/** O botão Save do documento, com os valores de agora. */
export function saving(action, doc, name) {
  if (action.id !== "settings.save") return action;
  const values = changes(doc, name);
  return Object.keys(values).length ? {...action, args: {...action.args, values}, done: () => saved(doc, name, values)} : {...action, off: "Nothing changed"};
}

/** Salvo: o rascunho destes valores acaba, menos o que a pessoa já mudou de novo. Até o documento novo chegar, ele segura o valor na tela. */
function saved(doc, name, values) {
  setTimeout(() => {
    const left = Object.entries(typed(name, doc.node)).filter(([id, value]) => !alike(values[id], value));
    left.length ? state.drafts.set(place(name, doc.node), Object.fromEntries(left)) : state.drafts.delete(place(name, doc.node));
    now.turn++;
    redraw();
  }, 1000);
}

export const Settings = ({groups}, doc, to, name) => h("form.settings", {on: {submit: (event) => event.preventDefault()}}, groups.map((group) => h("fieldset", {
  key: group.title}, h("legend", null, group.title), group.fields.map((one) => Entry(one, doc, to, name)))));

function Entry(one, doc, to, name) {
  const mine = typed(name, doc.node), value = Object.hasOwn(mine, one.id) ? mine[one.id] : one.value, set = (is) => keep(name, doc.node, {[one.id]: is});
  const id = `set-${doc.node}-${one.id}`, about = one.error || one.help ? `${id}-about` : null;
  const said = about && h("p.set-help", {id: about, class: one.error ? "ink t-bad" : ""}, one.error || one.help);
  if (one.type === "switch") return h("div.set", {key: one.id}, Switch(!!value, one.label, null, () => set(!value), {"aria-describedby": about}), said);
  const draw = Object.hasOwn(inputs, one.type) ? inputs[one.type] : inputs.text;
  return h("div.set", {key: one.id}, h(one.type === "list" || one.type === "sign_in" ? "span.set-label" : "label.set-label", {id: `${id}-label`,
    for: one.type === "list" || one.type === "sign_in" ? null : id}, one.label),
  draw({id, value, set, one, doc, to, more: {"aria-describedby": about, "aria-invalid": one.error ? "true" : null}}), said);
}

const typing = ({id, value, set, more}, props) => h("input.entry", {id, type: "text", autocomplete: "off", spellcheck: "false",
  value: value ?? "", ...more, ...props,
  on: {input: ({target}) => set(props?.read ? props.read(target.value) : target.value)}, read: null});

const inputs = {
  text: (field) => typing(field),
  time: (field) => typing(field, {type: "time"}),
  number: (field) => typing(field, {inputmode: "decimal", read: (text) => (/^-?\d+(\.\d+)?$/.test(text.trim()) ? Number(text) : text)}),
  choice: ({id, value, set, one, more}) => h("span.entry.choose", null, h("select", {id, value, ...more, on: {change: ({target}) => set(target.value)}},
    one.options.map((option) => h("option", {key: option.id, value: option.id}, option.label))), icon("down", 14)),
  list: ({id, value, set, one}) => h("span.several", {role: "group", "aria-labelledby": `${id}-label`}, one.options?.map((option) => {
    const on = value.includes(option.id);
    return h("button.quiet.one-of", {key: option.id, type: "button", "aria-pressed": String(on), on: {click: () => set(one.options.map((other) => other.id)
      .filter((other) => (other === option.id ? !on : value.includes(other))))}}, option.label);
  }) ?? value.join(", ")),
  /** A conta: clicar entra de novo ou troca. Nenhum segredo passa por aqui. */
  sign_in: ({id, value, doc, to}) => h("button.quiet.entry.signed", {type: "button", "aria-labelledby": `${id}-label ${id}-account`,
    on: {click: () => post(to, "sign_in", {node: doc.node})}}, mark(doc.mark, 16), h("span.cut", {id: `${id}-account`}, value || "Sign in")),
};
