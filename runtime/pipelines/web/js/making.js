// As folhas que criam: New pipeline, Add an app, Add a step e Build a connector.

import {act, post, receiver} from "./act.js";
import {button, mark} from "./bits.js";
import {icon} from "./icons.js";
import {Search} from "./lists.js";
import {send} from "./net.js";
import {calm, say, sheet} from "./over.js";
import {go, redraw, set, state} from "./state.js";
import {h} from "./view.js";

/** Um campo com nome em cima e ajuda embaixo. */
export const Field = (id, label, help, input) => h("div.field", {key: id}, h("label", {for: `field-${id}`}, label), input, help && h("p.small",
  {id: `help-${id}`}, help));

/** Uma escolha entre cartões. É um grupo de botões de rádio de verdade: uma parada do Tab, e as setas trocam. */
const Cards = (name, label, list, chosen, pick) => h("fieldset", {key: name}, h("legend", null, label), h("div.options", null,
  list.map((one) => h("label.option", {key: one.id, class: one.off ? "off" : ""},
    h("input", {type: "radio", name, value: one.id, checked: one.id === chosen, disabled: !!one.off, on: {change: () => pick(one.id)}}),
    mark({logo: one.logo}, 24), h("span.words", null, h("span.strong", null, one.label),
      (one.off || one.text) && h("span.small", null, one.off || one.text))))));

/** ⌘⏎ num campo de várias linhas faz o que o botão cheio da folha faz. */
export const quick = (event) => {
  if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.isComposing) return;
  event.preventDefault();
  event.currentTarget.form.requestSubmit();
};

// ---- New pipeline

/** O rascunho sobrevive a fechar a folha: mora em `state.drafts`, sob "new". */
export function New(shown) {
  const now = {ask: "", name: "", client: "", place: shown.places.find((one) => one.selected)?.id,
    agent: shown.agents.find((one) => one.selected && !one.off)?.id ?? shown.agents.find((one) => !one.off)?.id, ...state.drafts.get("new")};
  const keep = (change) => {
    state.drafts.set("new", {...state.drafts.get("new"), ...change});
    redraw();
  };
  const typed = (name) => ({id: `field-${name}`, name, value: now[name], autocomplete: "off", on: {input: ({target}) => keep({[name]: target.value})}});
  return h("form.making", {on: {submit: (event) => create(event, now)}},
    h("div.inside", null,
      h("textarea.ask", {"data-first": true, rows: 3, maxlength: 20000, "aria-label": shown.title, placeholder: shown.ask.placeholder, value: now.ask,
        on: {input: ({target}) => keep({ask: target.value}), keydown: quick}}),
      h("div.pair-of", null,
        Field("name", shown.name.label, shown.name.help, h("input", {...typed("name"), maxlength: 60, "aria-describedby": "help-name"})),
        Field("client", "Client", null, [h("input", {...typed("client"), maxlength: 60}),
          !!shown.clients.length && h("div.clients", null, shown.clients.map((one) => h("button.client-of", {key: one.name, type: "button",
            "aria-pressed": String(now.client === one.name), on: {click: () => keep({client: now.client === one.name ? "" : one.name})}},
          h("span.client", {style: {"--color": one.color}, "aria-hidden": "true"}, one.letter), one.name)))])),
      Cards("place", "Where it runs", shown.places, now.place, (place) => keep({place})),
      Cards("agent", "Agent", shown.agents, now.agent, (agent) => keep({agent}))),
    h("footer", null, h("button.do.primary", {type: "submit", "aria-disabled": now.ask.trim() ? null : "true"}, shown.action.label)));
}

let creating = false;
async function create(event, {ask, name, client, place, agent}) {
  event.preventDefault();
  if (creating || !ask.trim()) return;
  const press = event.currentTarget.querySelector("footer .do");
  creating = true;
  calm();
  press.setAttribute("aria-busy", "true");
  try {
    const made = await send("/api/pipelines", {ask: ask.trim(), name: name.trim(), client: client.trim(), place, agent});
    state.drafts.delete("new");
    set({sheet: null});
    go({page: "pipeline", name: made.name, view: "steps"});
  } catch (no) {
    say({text: no.text, action: no.action, bad: true});
  } finally {
    creating = false;
    press.removeAttribute("aria-busy");
  }
}

// ---- Add an app, Add a step

/** Cada linha é um botão que faz a `action` dela. A busca é do serviço: é ele que sabe oferecer um conector que ainda não existe. */
export function Add(shown, open) {
  const {items, more, ask} = shown, to = receiver(open.name);
  const Row = (key, logo, title, text, action) => h("button.offer", {key, type: "button", "aria-label": [title, text].filter(Boolean).join(", "),
    on: {click: () => choose(action, to)}}, h("span.ico", null, logo), h("span.words", null, h("span.strong.cut", null, title),
      text && h("span.small.cut", null, text)), h("span.do.outline", {"aria-hidden": "true"}, action.label));
  return h("div.adding", {ref: () => () => state.drafts.delete("add")}, h("div.inside", null, Search("add", find, {"data-first": true})),
    h("div.offers", null,
      items.map((one) => Row(one.id, mark(one.mark, one.mark.icon ? 16 : 20), one.title, one.text, one.action)),
      ask && Row("ask", icon("plus", 16), ask.text, null, ask.action), more && Row("more", icon("library", 16), more.text, null, more.action),
      !items.length && !ask && !more && h("p.dim", {role: "status"}, `Nothing here called "${open.q}".`)));
}

let typing = 0;
function find(q) {
  clearTimeout(typing);
  typing = setTimeout(() => state.sheet?.kind === "add" && sheet({...state.sheet, q}), 200);
}

/** Uma `ui.*` leva a outro lugar, então a folha sai antes; o resto espera o sim do serviço, e um não deixa a folha aberta. */
async function choose(action, to) {
  const mine = state.sheet;
  if (action.id.startsWith("ui.")) set({sheet: null});
  if (await act(action, to) && state.sheet === mine) set({sheet: null});
}

// ---- Build a connector, da Library: em qual pipeline?

export function Build(home) {
  const now = {app: "", pipeline: home.pipelines[0]?.name, ...state.drafts.get("build")};
  const keep = (change) => {
    state.drafts.set("build", {...state.drafts.get("build"), ...change});
    redraw();
  };
  if (!home.pipelines.length) return h("div.inside", null, h("p", null, home.empty?.text), h("div.row.end", null, button(home.new)));
  return h("form.making", {on: {submit: (event) => build(event, now)}},
    h("div.inside", null,
      Field("app", "App", null, h("input", {id: "field-app", "data-first": true, maxlength: 80, autocomplete: "off", value: now.app,
        on: {input: ({target}) => keep({app: target.value})}})),
      Field("pipeline", "Pipeline", null, h("select", {id: "field-pipeline", value: now.pipeline, on: {change: ({target}) => keep({pipeline: target.value})}},
        home.pipelines.map((one) => h("option", {key: one.name, value: one.name}, one.name))))),
    h("footer", null, h("button.do.primary", {type: "submit", "aria-disabled": now.app.trim() ? null : "true"}, "Build")));
}

/** O pedido vai para o agente daquele pipeline: a página vai junto, para a conversa ficar à vista. */
async function build(event, {app, pipeline}) {
  event.preventDefault();
  if (!app.trim() || !await post(receiver(pipeline), "connector.build", {name: app.trim()})) return;
  state.drafts.delete("build");
  set({sheet: null});
  go({page: "pipeline", name: pipeline, view: "steps"});
}
