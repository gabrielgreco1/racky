// Os fios. Com `path`, o caminho já vem pronto. Com `curve`, sai das caixas, porque elas andam na mão da pessoa (as contas são de 05-telas.md).

import {h} from "./view.js";

export const line = (path) => path.map(([letter, ...numbers]) => `${letter}${numbers.join(" ")}`).join(" ");

function curve(kind, from, to) {
  if (kind === "side") {
    const [x1, y1, x2, y2] = [from.x + from.w, from.y + from.h / 2, to.x, to.y + to.h / 2], m = Math.max(26, Math.abs(x2 - x1) / 2);
    return [["M", x1, y1], ["C", x1 + m, y1, x2 - m, y2, x2, y2]];
  }
  const [x1, y1, x2, y2] = [from.x + from.w / 2, from.y + from.h, to.x + to.w / 2, to.y], m = Math.max(22, Math.abs(y2 - y1) / 2);
  return [["M", x1, y1], ["C", x1, y1 + m, x2, y2 - m, x2, y2]];
}

/** Caixa que saiu do lugar leva os fios junto: o `path` do documento é o do lugar antigo. */
function route(wire, from, to) {
  if (wire.path && !from?.away && !to?.away) return wire.path;
  if (!from || !to) return wire.path ?? [];
  return curve(wire.curve ?? (Math.abs(from.y - to.y) < 24 ? "side" : "down"), from, to);
}

const COLORS = {dim: "#3a3d44", normal: "#555962", strong: "#6b6f78", live: "#ecedef"};
const DASH = {dots: "1.6 2.4", dash: "3 5"};

export function Wires(wires, boxes, kind) {
  const width = kind === "live" ? 1.6 : 1.8, heads = [];
  const drawn = wires.map((wire) => {
    const path = route(wire, boxes.get(wire.from), boxes.get(wire.to));
    if (wire.arrow && path.length > 1) heads.push(Head(wire.id, path));
    return h("path", {key: wire.id, d: line(path), class: wire.flow ? "flow" : "", stroke: COLORS[wire.tone] ?? COLORS.normal, "stroke-width": width,
      "stroke-dasharray": wire.flow ? null : DASH[wire.style], ...(wire.ports ? PORTS : {})});
  });
  return [h("defs", null, h("marker", {id: "port", markerWidth: 8, markerHeight: 8, refX: 4, refY: 4, markerUnits: "userSpaceOnUse", overflow: "visible"},
    h("circle", {cx: 4, cy: 4, r: kind === "where" ? 3 : 3.5, fill: "#0e0f11", stroke: "#6b6f78", "stroke-width": 1.5}))), h("g.wires", null, drawn),
      h("g.heads", null, heads)];
}
const PORTS = {"marker-start": "url(#port)", "marker-end": "url(#port)"};

/** A ponta de seta olha para onde o caminho termina. */
function Head(id, path) {
  const [x, y] = path.at(-1).slice(-2), before = path.at(-1).length > 3 ? path.at(-1).slice(-4, -2) : path.at(-2).slice(-2);
  const turn = Math.round(Math.atan2(y - before[1], x - before[0]) * 180 / Math.PI);
  return h("path", {key: id, d: "M-5 -4L0 0L-5 4", transform: `translate(${x} ${y}) rotate(${turn})`});
}
