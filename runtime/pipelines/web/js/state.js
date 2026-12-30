// O que a página sabe agora e onde ela está. Só isto muda; a tela inteira é feita daqui em cada `redraw`.

export const state = {
  at: {page: "pipelines"},          // o endereço aberto, ver `read`
  docs: new Map(),                  // tópico → o último documento
  down: "",                         // por que o serviço não responde; "" = responde
  locked: false,                    // sem sessão: só o app abre a página
  slow: false,                      // o documento da tela demora mais de meio segundo
  picks: new Map(),                 // "<pipeline>/<vista>" → {node, tab, run} escolhido, ou null: a pessoa tirou a seleção
  left: new Map(),                  // "<pipeline>/<vista>/<caixa>" → {tab, waited}: a aba em que a pessoa deixou cada caixa
  moved: new Map(),                 // "<pipeline>/<vista>/<nó>" → {x, y, was}: caixa solta que o serviço ainda não confirmou
  drag: null,                       // a caixa na mão da pessoa, ver canvas.js
  zoom: null,                       // null = cabe na tela
  stop: null,                       // a caixa em que o Tab para
  last: null,                       // o último pulso, mais novo que o documento
  raised: false,                    // em janela baixa o painel é só as abas: true = aberto por cima do canvas
  held: false,                      // a pessoa parou a animação ao vivo
  replay: null,                     // o BuildDoc tocando por cima do desenho, ver replay.js
  past: new Map(),                  // conversa → {messages, older}: o que já se leu e o ChatDoc de agora não traz mais, ver chat.js
  table: null,                      // Data: a tabela que a pessoa escolheu, ou a do documento com mais linhas, ver lists.js
  drafts: new Map(),                // onde se escreve → o que já foi digitado
  turn: 0,                          // muda quando muda algo que só a coluna do agente mostra: um rascunho, uma lista aberta
  opened: new Set(),                // listas que a pessoa abriu inteiras, ver agent.js
  menu: null, sheet: null, ask: null, says: [], rail: false,   // o que está por cima, ver over.js
};

let draw = () => {}, asked = 0;
export const drawWith = (how) => (draw = how);
export const redraw = () => (asked ||= requestAnimationFrame(() => {
  asked = 0;
  draw();
}));

/** Muda e redesenha. */
export function set(change) {
  Object.assign(state, change);
  redraw();
}

// ---- endereços: `/`, `/<pipeline>`, `/<pipeline>/where`, `/sessions/<id>` e uma palavra por página do menu

const PAGES = ["connections", "sessions", "computers", "data", "library"];

export function read(path) {
  const [first, second] = path.split("/").filter(Boolean).map(decodeURIComponent);
  if (!first) return {page: "pipelines"};
  if (first === "sessions" && second) return {page: "chat", id: second};
  if (PAGES.includes(first)) return {page: first};
  return {page: "pipeline", name: first, view: second === "where" ? "where" : "steps"};
}

export function address({page, name, view, id}) {
  if (page === "pipelines") return "/";
  if (page === "chat") return `/sessions/${encodeURIComponent(id)}`;
  return page === "pipeline" ? `/${encodeURIComponent(name)}${view === "where" ? "/where" : ""}` : `/${page}`;
}

/** Abre um endereço daqui. O mesmo endereço não entra duas vezes no histórico. */
export function go(at, {replace = false} = {}) {
  const path = address(at);
  if (path !== location.pathname) history[replace ? "replaceState" : "pushState"](null, "", path);
  arrive();
}

/** O endereço mudou, por um clique ou pelas setas do navegador. */
export function arrive() {
  clearTimeout(waiting);
  waiting = setTimeout(() => set({slow: true}), 500);
  set({at: read(location.pathname), slow: false, zoom: null, drag: null, last: null, replay: null, menu: null, rail: false, raised: false, table: null});
}
let waiting = 0;

/** Um tópico de documento → onde ele se abre: página ou folha. */
export function openTopic(topic) {
  const [first, ...rest] = topic.split("/");
  if (first === "sign-in") set({sheet: {kind: "sign-in", id: rest[0]}});
  else if (first === "pipeline") go({page: "pipeline", name: rest[0], view: rest[1]});
  else if (first === "agent") go({page: "pipeline", name: rest[0], view: "steps"});
  else if (first === "panel") {
    const at = {page: "pipeline", name: rest[0], view: rest[1]};
    if (address(at) !== location.pathname) go(at);
    set({raised: true});
    choose({node: rest[2], tab: rest[3], run: undefined}, `${rest[0]}/${rest[1]}`);
  } else if (first === "chat") go({page: "chat", id: rest[0]});
  else go({page: first === "home" ? "pipelines" : first});
}

// ---- a caixa escolhida

const here = () => `${state.at.name}/${state.at.view}`;
export const pick = () => state.picks.get(here()) ?? null;

/** Escolhe por cima do que já estava: o que faltar em `change` fica como está. null tira a seleção. */
export function choose(change, where = here()) {
  const now = state.picks.get(where);
  if (now?.tab && now.tab !== "build" && change?.node !== now.node) state.left.set(`${where}/${now.node}`, {tab: now.tab, waited: waits(now.node, where)});
  state.picks.set(where, change && {...now, ...change});
  redraw();
}

/** O tópico do painel da caixa escolhida, ou "". */
export function panelTopic() {
  const {at} = state, now = pick();
  return at.page === "pipeline" && now?.node && now.tab ? `panel/${at.name}/${at.view}/${now.node}/${now.tab}` : "";
}

const box = (id, where) => doc(`pipeline/${where}`)?.canvas.nodes.find((one) => one.id === id);
const waits = (id, where) => box(id, where)?.state === "needs_you";

/** A aba que abre com uma caixa, como no app: a que a pessoa deixou nela, ou a primeira dela. As que existem quem diz é o documento do painel. */
export function tabFor(id, where = here()) {
  const node = box(id, where), steps = !where.endsWith("/where"), waiting = waits(id, where), left = state.left.get(`${where}/${id}`);
  if (steps && node?.state === "building") return "build";
  if (left && (left.waited || !waiting)) return left.tab;      // o que chegou depois vem primeiro
  if (id === "pipeline" || id === "start" && steps) return "settings";
  if (!steps) return "plan";
  if (node?.shape === "tile") return "arrives";
  return waiting ? "fix" : "data";
}

export const doc = (topic) => state.docs.get(topic);
