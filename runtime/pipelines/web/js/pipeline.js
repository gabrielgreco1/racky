// A tela de um pipeline: cabeçalho, faixa, aviso, canvas, painel e agente.

import {post, receiver, select} from "./act.js";
import {Agent} from "./agent.js";
import {bars, button, mark, tone} from "./bits.js";
import {Canvas} from "./canvas.js";
import {menu} from "./over.js";
import {Opening} from "./pages.js";
import {Panel} from "./panel.js";
import {doc, go, pick, state} from "./state.js";
import {h, part} from "./view.js";

export function Pipeline(at) {
  const shown = doc(`pipeline/${at.name}/${at.view}`) ?? null, live = shown?.strip.kind === "live";
  return [
    h("div.middle", {key: "middle", class: shown ? `is-${shown.canvas.kind}` : ""},
      part(Header, shown, at.name, state.replay?.badge), part(Strip, shown, live ? state.last : null, state.held),
        part(Notice, shown?.notice ?? null, state.down, at.name),
      Canvas(shown, state.slow && Opening(at.name)),
      Panel(at, shown?.canvas.nodes.find((node) => node.id === pick()?.node))),
    h("aside.agent", {key: "agent", "aria-label": "Agent"}, part(Agent, doc(`agent/${at.name}`) ?? null, at.name,
      state.replay?.messages, state.turn))];
}

/** Um grupo de escolhas em que uma está marcada: vistas, lugares e a escolha de onde cada passo roda. */
const Choices = (label, list, chosen, press) => h("div.choices", {role: "group", "aria-label": label}, list.map((one) => h("button", {
  key: one.id, type: "button", "aria-pressed": String(chosen(one)), "aria-disabled": one.off ? "true" : null, title: one.off,
    on: {click: () => !one.off && !chosen(one) && press(one)},
}, one.logo && mark({logo: one.logo}, 17), one.label)));

function Header(shown, name, built) {
  if (!shown) return h("header.head", null, h("h1", null, name));
  const {client, views, view, places} = shown, badge = built ?? shown.badge, to = receiver(name);
  return h("header.head", null,
    h("h1", null, client && h("span.client", {style: {"--color": client.color}, "aria-hidden": "true"}, client.letter),
      client && h("span.client-name", null, client.name),
      h("button.title", {type: "button", "aria-haspopup": "menu", title: name, on: {click: (event) => menu(event, shown.menu, to, name)}}, name)),
    Choices("View", views, (one) => one.id === view, (one) => go({page: "pipeline", name, view: one.id})),
    h("span.badge", {class: tone(badge.tone), "aria-live": "polite"}, badge.text),
    h("span.gap"),
    places && Choices("Place", places, (one) => one.selected, (one) => post(to, "place.choose", {place: one.id})),
    shown.actions.map((action) => button(action, to)));
}

function Strip(shown, last, held) {
  if (!shown) return h("div.strip");
  const {strip, name} = shown, to = receiver(name);
  if (strip.kind === "runs") {
    return h("div.strip.runs", null, h("span.wide", null, strip.label),
      h("div.bars", {role: "group", "aria-label": strip.text}, bars(strip.bars,
        (bar) => select({node: pick()?.node ?? shown.canvas.nodes[0]?.id, tab: "logs", run: bar.run}))),
      h("span", null, strip.text), h("span.gap"), button(strip.action, to));
  }
  if (strip.kind === "where") {
    return h("div.strip.where", null, Choices("Where it runs", strip.options, (one) => one.id === strip.selected,
      (one) => post(to, "place.use", {choice: one.id})), h("span", {"aria-live": "polite"}, strip.text));
  }
  const from = shown.canvas.nodes.find((node) => node.id === last?.source), now = last ? {...strip, ...last, mark: from?.mark, title: from?.title} : strip;
  return h("div.strip.live", null, h("span.dot", {class: held || !strip.on ? "off" : last && last.tone !== "good" ? tone(last.tone) : "t-good"}),
    now.title && h("span.source", null, mark(now.mark, 17), now.title), h("span.cut.text", null, now.text), h("span.gap"), h("span.wide", null, now.count),
    button(strip.action && {...strip.action, ...(held ? {label: "Resume", icon: "play"} : {})}, to, {bare: true, size: 15}));
}

const Notice = (notice, down, name) => (down || notice) && h("div.notice", {class: tone(down ? "warn" : notice.tone), role: "status"},
  h("span", null, down || notice.text), !down && button(notice.action, receiver(name)));
