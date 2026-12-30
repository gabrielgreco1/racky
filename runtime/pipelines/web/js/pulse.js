// Um evento que terminou: acende o app, corre pelo fio, acende o serviço e cada caixa por onde passou.
//
// Anda por fora de `mount`, com a animação do próprio navegador: 60 quadros por segundo com 35 apps, sem redesenhar nada. Só um evento de verdade chama isto.

import {state} from "./state.js";
import {line} from "./wires.js";

const still = matchMedia("(prefers-reduced-motion: reduce)");
const SVG = "http://www.w3.org/2000/svg";

const box = (id) => document.querySelector(`.drawing [data-node="${CSS.escape(id)}"]`);

export function run({source}, {canvas}) {
  const way = canvas.pulses[source], app = box(source);
  if (!way || !app || state.held || state.down || state.replay) return;
  if (!still.matches) app.querySelector(".mk")?.animate([{}, {transform: "scale(1.3)", offset: 0.35}, {}],
    {duration: 600, easing: "cubic-bezier(.2, .8, .2, 1)"});
  else light(app);
  const service = canvas.nodes.find((node) => node.shape === "service" && touches(node, way.path.at(-1).slice(-2)));
  travel([{...way, flash: service?.id}, ...(canvas.flow[service?.id] ?? [])], way.color, app.closest(".drawing"));
}

/** O fio de um app acaba encostado na caixa do serviço dele. */
const touches = (node, [x, y]) => x > node.x - 6 && x <= node.x + node.w && y >= node.y && y <= node.y + node.h;

function travel([leg, ...rest], color, drawing) {
  if (!leg || !drawing.isConnected || state.held || state.down) return;
  if (!still.matches) dash(leg, color, drawing);
  setTimeout(() => {
    const next = leg.flash && box(leg.flash);
    if (next) light(next);
    travel(rest, color, drawing);
  }, leg.ms * 0.86);
}

function dash({path, ms}, color, drawing) {
  const el = document.createElementNS(SVG, "path");
  for (const [name, value] of Object.entries({d: line(path), pathLength: 100, stroke: color, "stroke-width": 3.2, "stroke-linecap": "round",
    fill: "none"})) el.setAttribute(name, value);
  drawing.querySelector(".pulses").append(el);
  el.setAttribute("stroke-dasharray", `${(1500 / el.getTotalLength()).toFixed(1)} 300`);
  el.animate([{strokeDashoffset: 8, opacity: 0}, {opacity: 1, offset: 0.12}, {opacity: 1, offset: 0.86}, {strokeDashoffset: -100, opacity: 0}],
    {duration: ms, fill: "both"}).finished.then(() => el.remove(), () => el.remove());
}

/** Com "reduzir movimento" a caixa só acende: cor, sem andar nem crescer. */
const light = (el) => (el.querySelector(":scope > .in") ?? el).animate([{borderColor: "#a4a7ae", background: "#26282d"}, {}], {duration: 800, easing: "ease"});
