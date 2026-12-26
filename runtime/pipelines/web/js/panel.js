// O painel de baixo: abas, legenda, botões e o miolo. Que documento está nele é com panel-doc.js; cada miolo, com bodies.js, review.js e settings.js.

import {receiver, select} from "./act.js";
import * as plain from "./bodies.js";
import {button, mark} from "./bits.js";
import {Opening} from "./pages.js";
import {now, renew} from "./panel-doc.js";
import {Fix, Plan, planCaption} from "./review.js";
import {Settings, saving} from "./settings.js";
import {set, state} from "./state.js";
import {steady} from "./steady.js";
import {h, part} from "./view.js";

/** Um miolo por `body.kind` de PanelDoc (05-telas.md). */
const bodies = {arrives: plain.Arrives, live: plain.Live, data: plain.Data, code: plain.Code, logs: plain.Logs, terminal: plain.Terminal, held: plain.Held,
  versions: plain.Versions, build: plain.Build, empty: plain.Empty, fix: Fix, plan: Plan, settings: Settings};
const GROWS = {__proto__: null, logs: true, terminal: true, live: false};       // onde as linhas novas entram: embaixo ou em cima

export function Panel({name}, node) {
  const wait = now.late || now.no, doc = now.doc ?? (wait ? null : now.was);
  // As abas da mesma caixa ficam: quem se cansou de esperar uma clica em outra.
  const above = doc ?? (now.was?.node === now.topic.split("/")[3] ? now.was : null);
  return h("section.panel", {key: "panel", class: state.raised ? "raised" : "", "aria-label": doc?.title ?? node?.title, tabindex: "-1"},
    part(Tabs, above, name, now.turn),
    now.no && !now.doc ? h("div.body", {key: "no"}, plain.Empty({title: now.no.text, action: now.no.action}, doc, receiver(name)))
      : !doc ? h("div.body", {key: "none"}, now.late && Opening(node?.title))
        : part(Body, doc, name, now.turn));
}

function Tabs(doc, name) {
  if (!doc) return h("div.tabs");
  const {tabs, tab, mark: logo, title} = doc, [node, asked] = now.topic.split("/").slice(3), still = doc !== now.doc;
  const wanted = still ? asked : tab;      // clicou agora: a aba já é a nova, o miolo ainda não
  return h("div.tabs", null,
    h("span.subject", null, mark(logo, 20), h("span.cut", null, title)),
    tabs.map((one) => h("button.quiet.tab", {key: one.id, type: "button", inert: still && doc.node !== node, "aria-pressed": String(one.id === wanted),
      on: {click: () => (one.id === wanted ? set({raised: true}) : select({tab: one.id}))}}, one.label)),
    h("span.gap"),
    h("div.right-of", {inert: still}, !(still && now.late) && Right(doc, receiver(name), name)));
}

function Right(doc, to, name) {
  const {body, caption, newer, actions} = doc;
  return [newer ? [h("span.caption.ink.t-warn", {role: "status"}, newer.text), button(newer.action, to, {before: renew, class: "outline"})]
    : [body.kind === "plan" ? planCaption(doc, to) : caption && h("span.caption.cut", null, caption),
      body.kind === "fix" && body.held && h("span.caption.cut", null, body.held)],
  actions.map((action) => button(body.kind === "settings" ? saving(action, doc, name) : exact(action, body), to))];
}

/** O sim leva o `hash` do que está na tela, nunca outro. */
const exact = (action, {hash}) => (hash && action.args?.hash ? {...action, args: {...action.args, hash}} : action);

function Body(doc, name) {
  const {body} = doc, draw = Object.hasOwn(bodies, body.kind) && bodies[body.kind], grows = GROWS[body.kind];
  return h("div.body", {key: `${doc.node}/${doc.tab} ${body.kind} ${body.hash ?? body.file ?? ""}`, class: `of-${draw ? body.kind : "later"}`,
    inert: doc !== now.doc, ref: grows == null ? null : steady(grows)},
    draw ? draw(body, doc, receiver(name), name) : h("p.dim", null, "Update Racky to see this."));
}
