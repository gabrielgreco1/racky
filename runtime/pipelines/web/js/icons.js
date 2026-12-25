// Os desenhos, cada um uma vez: 24 por 24, só linha, na cor do texto. Os nomes são os de `Icon` (05-telas.md) mais os do menu.

import {h} from "./view.js";

const box = (x, y, width, height, rx) => ["rect", {x, y, width, height, rx}];
const ring = (cx, cy, r) => ["circle", {cx, cy, r}];
const line = (d) => ["path", {d}];

const SHAPES = {
  alert: [line("M12 4.5 3.5 19h17z"), line("M12 10v4M12 16.500v.1")],
  arrow: [line("M7 17 17 7M9 7h8v8")],
  bolt: [line("M13 3 5.5 13.500H11L10 21l7.5-10.500H12z")],
  check: [line("m5 12.5 4.5 4.500L19 7.5")],
  chevron: [line("m9 6 6 6-6 6")],
  clock: [ring(12, 12, 8.5), line("M12 7.500V12l3 2")],
  connections: [line("M9 3v5M15 3v5"), line("M6 8h12v3a6 6 0 0 1-12 0z"), line("M12 17v4")],
  cross: [line("m7 7 10 10M17 7 7 17")],
  data: [["ellipse", {cx: 12, cy: 5.5, rx: 7.5, ry: 2.8}], line("M4.5 5.500v13c0 1.5 3.4 2.8 7.5 2.800s7.5-1.3 7.5-2.800v-13"),
    line("M4.5 12c0 1.5 3.4 2.8 7.5 2.800s7.5-1.3 7.5-2.8")],
  down: [line("m6 9 6 6 6-6")],
  eye: [line("M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"), ring(12, 12, 3)],
  file: [line("M13.5 3.500H7a1.5 1.5 0 0 0-1.5 1.500v14A1.5 1.5 0 0 0 7 20.500h10a1.5 1.5 0 0 0 1.5-1.500V8.500z"), line("M13.5 3.500v5h5")],
  folder: [line("M3.5 7A1.5 1.5 0 0 1 5 5.500h4.500L11.5 8H19a1.5 1.5 0 0 1 1.5 1.500V17a1.5 1.5 0 0 1-1.5 1.500H5A1.5 1.5 0 0 1 3.5 17z")],
  gear: [ring(12, 12, 3), line("M12 3.500v3M12 17.500v3M3.5 12h3M17.5 12h3M6 6l2.1 2.100M15.9 15.9 18 18M18 6l-2.1 2.100M8.1 15.9 6 18")],
  library: [line("M4 4h5v16H4zM9 4h5v16H9z"), line("m15.5 5 3.5-1 2.5 15-3.5 1z")],
  lock: [box(5, 11, 14, 9, 2.5), line("M8.5 11V8a3.5 3.5 0 0 1 7 0v3")],
  mail: [box(3.5, 5.5, 17, 13, 2), line("m4 7.5 8 6 8-6")],
  more: [ring(5.5, 12, 1), ring(12, 12, 1), ring(18.5, 12, 1)],
  monitor: [box(3, 4, 18, 12, 2), line("M9 20h6M12 16v4")],
  pause: [box(6, 5, 4, 14, 1.5), box(14, 5, 4, 14, 1.5)],
  pencil: [line("M4.5 19.5 5.5 15 16 4.5 19.5 8 9 18.500z"), line("M13.5 7 17 10.5")],
  pipelines: [box(3, 3, 7, 7, 2), box(14, 14, 7, 7, 2), line("M6.5 10v4a3 3 0 0 0 3 3H14")],
  play: [line("M8 5.500v13l10.5-6.500z")],
  plus: [line("M12 5v14M5 12h14")],
  replay: [line("M4 12a8 8 0 1 0 2.6-5.9"), line("M4 4.500V9h4.5")],
  search: [ring(11, 11, 6.5), line("m16 16 4.5 4.5")],
  send: [line("M12 19V6M6.5 11.5 12 6l5.5 5.5")],
  shield: [line("M12 3 5 6v5.500c0 4.3 2.9 7.7 7 9.5 4.1-1.8 7-5.2 7-9.500V6z"), line("m9 12 2.2 2.200L15.2 10")],
  stop: [box(6, 6, 12, 12, 2.5)],
  table: [box(3.5, 5, 17, 14, 2), line("M3.5 10h17M10 10v9")],
  terminal: [box(3, 4, 18, 16, 3), line("m7 9 3 3-3 3"), line("M13 15h4")],
  whole: [line("M4 9V5.500A1.5 1.5 0 0 1 5.5 4H9M15 4h3.500A1.5 1.5 0 0 1 20 5.500V9"),
    line("M20 15v3.500a1.5 1.5 0 0 1-1.5 1.500H15M9 20H5.500A1.5 1.5 0 0 1 4 18.500V15")],
  webhook: [ring(12, 7, 3.2), ring(6, 17, 3.2), ring(18, 17, 3.2), line("M10.5 9.8 7.5 14.200M13.5 9.800l3 4.400M9.2 17h5.6")],
};

/** Ícone que não conhecemos não desenha: melhor vazio do que errado. */
export function icon(name, size = 16, weight = 1.6) {
  const shapes = Object.hasOwn(SHAPES, name) ? SHAPES[name] : [], filled = name === "pause" || name === "stop";
  return h("svg.icon", {viewBox: "0 0 24 24", width: size, height: size, "aria-hidden": "true", fill: filled ? "currentColor" : "none",
    stroke: filled ? null : "currentColor", "stroke-width": filled ? null : weight},
    shapes.map(([tag, props]) => h(tag, props)));
}
