// O canvas: faixas, títulos, fios e caixas, na escala que cabe. As posições vêm prontas no documento; daqui saem só a escala e a caixa na mão da pessoa.

import {act, post, receiver, select} from "./act.js";
import {mark} from "./bits.js";
import {icon} from "./icons.js";
import {Node} from "./nodes.js";
import {choose, pick, redraw, set, state, tabFor} from "./state.js";
import {h} from "./view.js";
import {Wires} from "./wires.js";

const EDGE = {steps: [8, 6], live: [2, 2], where: [0, 1]};      // a folga em volta do desenho, medida nas imagens
const room = {w: 0, h: 0};                                      // o tamanho da área agora
const fitted = new Map();                                       // desenho → a escala dele; até 0.004 ninguém vê, e em 1 a letra fica mais nítida

function scale({kind, size: [w, h], fit: [least, most]}) {
  const best = Math.max(least, Math.min(most, room.w / (w + EDGE[kind][0]), room.h / (h + EDGE[kind][1]))), id = `${kind} ${w} ${h}`;
  if (Math.abs((fitted.get(id) ?? 1) - best) > 0.004) fitted.set(id, Math.round(best * 1000) / 1000);
  return state.zoom ?? fitted.get(id) ?? 1;
}

export function Canvas(shown, opening) {
  const kind = shown?.canvas.kind;
  return h("div.hold", null,
    h("div.stage", {class: `${kind ?? ""} ${shown?.canvas.dots ? "dots" : ""}`, role: "group",
      "aria-label": shown?.views.find((one) => one.id === shown.view)?.label, ref: measure,
      on: shown ? {wheel: zoom, keydown: walk, click: (event) => event.detail && state.raised && set({raised: false})} : {}},
    shown ? Drawing(shown) : opening),
    state.zoom && h("button.whole.quiet.square", {type: "button", "aria-label": "Fit", title: "Fit", on: {click: whole}}, icon("whole", 15)));
}

function Drawing({name, view, canvas}) {
  const k = scale(canvas), [w, height] = canvas.size, wide = canvas.kind === "where" ? Math.max(w, Math.floor(room.w / k)) : w;
  const boxes = new Map(canvas.nodes.map((node) => [node.id, {...node, ...spot(name, view, node)}])), hand = state.drag;
  const now = pick()?.node, stop = [state.stop, now, canvas.nodes[0]?.id].find((id) => boxes.has(id));
  return h("div.fit", {key: `${name}/${view}`, style: {width: `${Math.floor(wide * k)}px`, height: `${Math.floor(height * k)}px`}},
    h("div.drawing", {class: hand ? "in-hand" : "", style: {width: `${wide}px`, height: `${height}px`, transform: `scale(${k})`}, "data-scale": k},
      canvas.lanes.map((lane) => Lane(lane, hand)),
      h("svg.lines", {width: w, height, viewBox: `0 0 ${w} ${height}`, "aria-hidden": "true"}, Wires(canvas.wires, boxes, canvas.kind), h("g.pulses")),
      canvas.titles.map((title) => h("div.group-title", {key: `title ${title.text}`, style: {left: `${title.x}px`, top: `${title.y}px`}},
        mark(title.mark, 15), title.text)),
      canvas.nodes.map((node) => Node({...node, ...state.replay?.nodes[node.id]}, canvas.kind, {
        chosen: node.id === now, stop: node.id === stop, held: hand?.id === node.id, x: boxes.get(node.id).x, y: boxes.get(node.id).y,
        on: node.drag ? {...HEARS, pointerdown: grab} : HEARS}))));
}

const Lane = ({id, y, h: height, mark: logo, title, text, empty, drop}, hand) => h("div.lane",
  {key: `lane ${id}`, class: hand && hand.lane === id ? "hot" : "", style: {top: `${y}px`, height: `${height}px`}},
  h("div.lane-name", null, mark(logo, 22), h("span.words", null, h("span.name", null, title), h("span.sub", null, text))),
  empty && h("span.lane-empty", {style: {left: `${empty.x}px`}}, hand && drop ? "Drop it here" : empty.text));

// ---- o tamanho da área e o zoom

function measure(el) {
  const look = () => {
    Object.assign(room, {w: el.clientWidth, h: el.clientHeight});
    redraw();
  };
  const watch = new ResizeObserver(look);
  Object.assign(room, {w: el.clientWidth, h: el.clientHeight});
  watch.observe(el);
  return () => watch.disconnect();
}

const whole = () => set({zoom: null});

/** ⌘ ou Ctrl com a roda, que é também a pinça do trackpad. O ponto embaixo do mouse fica no lugar. */
function zoom(event) {
  if (!event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  const stage = event.currentTarget, was = Number(stage.querySelector(".drawing").dataset.scale),
    now = Math.max(0.3, Math.min(3, was * Math.exp(-event.deltaY / 200)));
  const area = stage.querySelector(".drawing").getBoundingClientRect(), x = (event.clientX - area.left) / was, y = (event.clientY - area.top) / was;
  set({zoom: now});
  requestAnimationFrame(() => {
    const moved = stage.querySelector(".drawing").getBoundingClientRect();
    stage.scrollBy(moved.left + x * now - event.clientX, moved.top + y * now - event.clientY);
  });
}

// ---- escolher, com o mouse e com o teclado

const shownNode = (event) => shownNow().canvas.nodes.find((node) => node.id === event.currentTarget.dataset.node);
const shownNow = () => state.docs.get(`pipeline/${state.at.name}/${state.at.view}`);

const HEARS = {
  click(event) {
    const node = shownNode(event);
    if (!node || dropped) return void (dropped = false);
    set({stop: node.id});
    if (node.action) return act(node.action);
    if (node.shape === "service") return select({view: "where", node: node.id});
    select({node: node.id});
    if (event.detail) return;            // o mouse fica onde está; Enter leva ao painel
    set({raised: true});
    requestAnimationFrame(() => document.querySelector(".panel")?.focus());
  },
};

/** As setas vão para a caixa mais próxima naquela direção: perto conta, e fora do caminho conta três vezes. */
function walk(event) {
  const way = {ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1]}[event.key], from = event.target.closest?.("[data-node]");
  if (event.key === "0") return whole();
  if (!way || !from) return;
  event.preventDefault();
  const middle = (el) => [el.offsetLeft + el.offsetWidth / 2, el.offsetTop + el.offsetHeight / 2], [x, y] = middle(from);
  const near = [...from.parentElement.querySelectorAll("[data-node]")].map((el) => {
    const [dx, dy] = [middle(el)[0] - x, middle(el)[1] - y], along = dx * way[0] + dy * way[1], across = Math.abs(dx * way[1]) + Math.abs(dy * way[0]);
    return {el, along, far: along + 3 * across};
  }).filter((one) => one.along > 1).sort((a, b) => a.far - b.far)[0];
  if (!near) return;
  set({stop: near.el.dataset.node});
  near.el.focus();
}

/** O foco volta para a caixa em que a pessoa estava. */
export function focusCanvas() {
  set({raised: false});
  document.querySelector(".stage [data-node][tabindex='0']")?.focus();
}

// ---- arrastar

let dropped = false;       // o navegador ainda manda um clique depois de soltar
let release = null;        // larga a caixa que está na mão, sem mudar nada
export const letGo = () => release?.();
const key = (name, view, id) => `${name}/${view}/${id}`;

/** Onde a caixa está: na mão, onde a pessoa soltou, ou no lugar do documento. */
function spot(name, view, node) {
  const hand = state.drag, let_go = state.moved.get(key(name, view, node.id));
  if (hand?.id === node.id) return {x: hand.x, y: hand.y, away: true};
  return let_go ? {x: let_go.x, y: let_go.y, away: true} : {x: node.x, y: node.y};
}

function grab(event) {
  dropped = false;
  if (event.button || state.down) return;
  const el = event.currentTarget, node = shownNode(event), {name, view} = state.at, {canvas} = shownNow(), from = spot(name, view, node);
  const k = Number(el.closest(".drawing").dataset.scale), start = {x: event.clientX, y: event.clientY}, lanes = canvas.kind === "where";
  const inside = lanes ? {left: 142, right: el.offsetParent.offsetWidth - node.w - 6, top: 4, bottom: canvas.size[1] - node.h - 4}
    : {left: 0, right: canvas.size[0] - node.w, top: 0, bottom: canvas.size[1] - node.h};
  el.setPointerCapture(event.pointerId);
  const move = (at) => {
    const dx = (at.clientX - start.x) / k, dy = (at.clientY - start.y) / k;
    if (!state.drag && Math.abs(dx) + Math.abs(dy) < 5) return;
    const x = Math.round(Math.max(inside.left, Math.min(inside.right, from.x + dx))),
      y = Math.round(Math.max(inside.top, Math.min(inside.bottom, from.y + dy))), middle = y + node.h / 2;
    set({drag: {id: node.id, x, y, lane: canvas.lanes.find((lane) => lane.drop && middle >= lane.y && middle < lane.y + lane.h)?.id ?? null}});
  };
  const drop = () => {
    const hand = state.drag;
    release();
    if (!hand) return;
    dropped = true;
    set({stop: node.id});
    if (lanes) intoLane(name, node, canvas.lanes.find((lane) => lane.id === hand.lane));
    else settle(name, view, node, hand, "move", {node: node.id, x: hand.x, y: hand.y});
  };
  const heard = {pointermove: move, pointerup: drop, pointercancel: letGo};
  release = () => {
    for (const [type, hears] of Object.entries(heard)) el.removeEventListener(type, hears);
    dropped = !!state.drag;
    release = null;
    set({drag: null});
  };
  for (const [type, hears] of Object.entries(heard)) el.addEventListener(type, hears);
}

/** Fora de uma faixa que aceita, ou na mesma, a caixa volta para o lugar. */
function intoLane(name, node, lane) {
  const middle = node.y + node.h / 2;
  if (!lane || (middle >= lane.y && middle < lane.y + lane.h)) return;
  choose({node: node.id, tab: tabFor(node.id)});
  settle(name, "where", node, {x: node.x, y: lane.y + (lane.h - node.h) / 2}, "place.step", {node: node.id, runs: lane.drop, why: ""});
}

/** Fica onde a pessoa soltou até o documento dizer onde é. Recusado, volta. */
async function settle(name, view, node, {x, y}, id, args) {
  const where = key(name, view, node.id), mine = {x, y, was: {x: node.x, y: node.y}, sure: false};
  state.moved.set(where, mine);
  redraw();
  const answer = await post(receiver(name), id, args);
  if (answer) mine.sure = true;
  else if (state.moved.get(where) === mine) state.moved.delete(where);
  redraw();
}

/** Chegou um documento novo: ele já sabe das caixas que o serviço confirmou, e das que saíram do lugar por outro motivo. */
export function arrived({name, view, canvas}) {
  for (const node of canvas.nodes) {
    const mine = state.moved.get(key(name, view, node.id));
    if (mine && (mine.sure || mine.was.x !== node.x || mine.was.y !== node.y)) state.moved.delete(key(name, view, node.id));
  }
}
