// As caixas do canvas. Cada função recebe um `Node` do documento e devolve o desenho dele: nenhuma decide posição, texto ou número.

import {badge, mark, piece, tone} from "./bits.js";
import {icon} from "./icons.js";
import {h} from "./view.js";

/** O miolo de um cartão, por `type`. Tipo que não conhecemos não desenha. */
const blocks = {
  page: ({address, lines, bar}) => h("span.shot", null, h("span.shot-address.cut", null, address),
    lines.map(([name, value]) => h("span.shot-line", null, h("span.thumb"), h("span.cut", null, name),
      h("span.value", {class: value === "?" ? "lost" : ""}, value))),
    bar && h("span.shot-bar.mono.cut", {class: tone(bar.tone)}, bar.text)),
  pairs: ({lines, dim}) => h("span.dark.mono", {class: dim ? "dim" : ""},
    lines.map(([name, value]) => h("span.pair", null, h("span.cut", null, name), h("span", null, value)))),
  checks: ({lines}) => h("span.checks", null, lines.map(({text, state}) => h("span.check", {class: `is-${state}`},
    icon(state === "bad" ? "cross" : "check", 13, 2.2), h("span.cut", null, text)))),
  changes: ({lines}) => h("span.dark.mono.changes", null, lines.map((line) => h("span.change", null, mark(line.mark, 12), h("span.before", null, line.before),
    ARROW(), h("span.after.cut", null, line.after)))),
  join: ({marks, to}) => h("span.dark.join", null, marks.map((it) => mark(it, 16)), ARROW(), h("span.strong", null, to)),
  count: ({value, label}) => h("span.count", null, h("span.number", null, value), h("span.small", null, label)),
  marks: ({marks, more}) => h("span.marks", null, marks.map((it) => mark(it, 14)), !!more && h("span.small", null, `+${more}`)),
};
const ARROW = () => h("svg.to", {viewBox: "0 0 12 8", width: 12, height: 8, "aria-hidden": "true"}, h("path", {d: "M1 4h10M8 1l3 3-3 3"}));

const body = (node) => node.body.map((one) => Object.hasOwn(blocks, one.type) && blocks[one.type](one));
const dot = (node) => h("span.state");
const words = (title, text, kind = "") => h("span.words", null, h("span.name.cut", null, title), text && h("span.sub.cut", {class: kind}, text));

/** Em `steps`: o ponto fica no canto, na altura do título. */
const step = (node) => [
  h("span.first", null, badge(node.mark), words(node.title, node.text, node.mono ? "mono" : ""), dot(node)),
  body(node), node.foot && h("span.foot", {class: tone(node.foot.tone)}, node.foot.text)];

/** Em `where`: uma linha só, e o ponto vem antes da segunda, só no que a pessoa pode arrastar. */
const place = (node) => [badge(node.mark), h("span.words", null, h("span.name.cut", null, node.title),
  h("span.sub", null, node.drag && dot(node), node.text && h("span.cut", null, node.text), body(node)))];

/** Ao vivo: o cartão certo não tem ponto; o estado aparece quando algo precisa ser visto. */
const live = (node) => [
  h("span.first", null, badge(node.mark), words(node.title, node.text, node.text_tone ? `ink ${tone(node.text_tone)}` : ""), node.state !== "ok" && dot(node)),
  body(node), node.foot && h("span.foot", {class: tone(node.foot.tone)}, node.foot.text)];

const service = (node) => node.rows.map((row, i) => [i > 0 && h("span.link"),
  h("span.first", null, piece(row.mark), words(row.title, row.text, row.tone === "neutral" ? "" : `ink ${tone(row.tone)}`))]);

function tile(node) {
  const by = ["building", "fixing"].includes(node.state) && node.by;
  return [h("span.in", null, mark(node.mark, Math.round(node.w * 0.56), "mk")), by && h("span.by", null, mark({logo: node.by}, 13)),
    node.state === "needs_you" && h("span.by.asks", null, "!"), node.label && h("span.nm", null, node.label)];
}

const shapes = {
  tile, service, card: (node, kind) => ({steps: step, where: place, live}[kind] ?? step)(node),
  ghost: (node) => [node.action.icon !== null && icon(node.action.icon ?? "plus", 16), node.title],
  more: (node) => h("span.in", null, node.title),
};

/** O que o leitor de tela fala: `name` do serviço, ou o que se lê na caixa. */
const spoken = (node) => node.name ?? [node.title, node.text, ...(node.rows ?? []).map((row) => `${row.title}, ${row.text}`),
  node.foot?.text].filter(Boolean).join(", ");

/** Uma caixa. `props` traz a posição de agora, o que ela escuta e se está escolhida. Forma que não conhecemos não desenha. */
export function Node(node, kind, {chosen, stop, held, x, y, on}) {
  if (!Object.hasOwn(shapes, node.shape)) return null;
  const slim = node.shape === "card" && !node.body.length && !node.foot;
  return h("button", {
    key: node.id, type: "button", "data-node": node.id, title: node.title ?? null, "aria-label": spoken(node),
      "aria-pressed": ["ghost", "more", "service"].includes(node.shape) && kind !== "where" ? null : String(chosen),
    class: `node ${node.shape} is-${node.state} ${node.drag ? "drags" : ""} ${held ? "held" : ""} ${slim ? "slim" : ""}`, tabindex: stop ? "0" : "-1", on,
    style: {left: `${x}px`, top: `${y}px`, width: `${node.w}px`, height: `${node.h}px`,
      ...(node.progress != null ? {"--turn": `${Math.round(node.progress * 360)}deg`, "--done": node.progress} : {})},
  }, shapes[node.shape](node, kind));
}
