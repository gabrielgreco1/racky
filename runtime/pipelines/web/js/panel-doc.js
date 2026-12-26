// Qual documento está no painel. O fluxo manda sempre o de agora; daqui sai o que a pessoa vê: a linha, o arquivo e a corrida que ela escolheu, as páginas
// que ela já abriu, e o conserto ou o plano que ela está lendo, que só sai da tela quando ela pede.
//
// `now.doc` é o que está na tela. `now.was` é o de antes, parado, enquanto o novo não chega.

import {get} from "./net.js";
import {reading} from "./steady.js";
import {doc, panelTopic, pick, redraw} from "./state.js";

export const now = {topic: "", doc: null, was: null, row: null, late: false, no: null, paging: false, turn: 0};

const LIST = {__proto__: null, live: "rows", data: "rows", held: "rows", logs: "lines"};   // onde está a lista de cada corpo que cresce
const MOST = 200;                                                            // avisos guardados enquanto a pessoa lê os de baixo
const FREE = 60000;                                                          // quanto vale o pedido de quem mandou trocar

let query = {}, id = "", older = false, free = 0, next = "", asking = {}, timer = 0;

const stays = (one) => ["fix", "plan"].includes(one?.body.kind);
const named = (one) => one.actions.map(({args}) => args?.fix ?? args?.plan).find(Boolean) ?? "";
const changed = (name) => {
  now.turn++;
  if (name) now.no = null;
  redraw();
};

/** Chamado antes de cada desenho: a pessoa pode ter mudado de caixa, de aba ou de corrida. */
export function watch() {
  const topic = panelTopic(), run = pick()?.run;
  if (topic !== now.topic) return open(topic, run);
  if (!topic || run === query.run) return;
  Object.assign(query, {run, row: undefined});
  older = false;
  ask();
}

function open(topic, run) {
  const kept = doc(topic), near = topic.split("/").slice(0, 3).join("/") === now.topic.split("/").slice(0, 3).join("/");
  clearTimeout(timer);
  query = {run, file: next || undefined};
  id = next = "";
  older = false;
  asking = {};
  // Um conserto guardado de antes pode já ser outro: esse espera o serviço. O resto abre na hora com o que já se sabe.
  Object.assign(now, {topic, was: near ? now.doc ?? now.was : null, doc: null, row: null, late: false, no: null, paging: false, turn: now.turn + 1});
  if (kept && !stays(kept) && !wants()) put(kept);
  if (!topic) return;
  timer = setTimeout(() => {
    now.late = !now.doc;
    changed();
  }, 500);
  if (wants()) ask();
}

const wants = () => Object.values(query).some(Boolean);

/** O serviço mandou o documento de agora. */
export function heard(topic, fresh) {
  if (topic !== now.topic) return;
  const other = stays(now.doc) && now.doc.body.hash !== fresh.body.hash;
  delete query.shown;
  if (other && Date.now() < free) free = 0;
  else if (other && id) query.shown = id;          // o serviço diz se o que está na tela ainda vale, e com que palavras avisar do novo
  if (wants()) ask();
  else put(fresh);
}

/** O que está na tela foi trocado pela própria pessoa: o próximo entra sem perguntar. */
export const expect = (yes = true) => (free = yes ? Date.now() + FREE : 0);

/** "Show it": troca pelo de agora. */
export function renew() {
  const fresh = doc(now.topic);
  delete query.shown;
  if (fresh && stays(now.doc) && now.doc.body.hash !== fresh.body.hash) put(fresh);
}

/** O tópico não abriu: o serviço disse por quê. */
export function refused(topic, no) {
  if (topic !== now.topic || now.doc) return;
  now.no = no;
  changed();
}

export function gone(topic) {
  if (topic === now.topic) Object.assign(now, {doc: null, was: null});
}

export function chooseRow(key) {
  now.row = query.row = key;
  changed();
  ask();
}

export function chooseFile(path) {
  query.file = path;
  ask();
}

/** Abre a aba Code já neste arquivo. */
export const openWith = (path) => (next = path);

const from = (topic, asked) => get(`/api/${topic.split("/").map(encodeURIComponent).join("/")}?`
  + new URLSearchParams(Object.entries(asked).filter(([, value]) => value)));

/** Um pedido por vez. O que muda no meio pede de novo quando ele acaba, e resposta de outra tela não entra. */
async function ask() {
  const mine = asking;
  if (mine.busy) return void (mine.again = true);
  mine.busy = true;
  do {
    mine.again = false;
    try {
      const fresh = await from(now.topic, query);
      if (mine === asking && !mine.again) put(fresh);
    } catch (no) {
      if (mine === asking) refused(now.topic, no);
    }
  } while (mine.again && mine === asking);
  mine.busy = false;
}

/** Mais para trás: linhas mais velhas, sem mexer nas que já estão aqui. */
export async function more() {
  const mine = asking, {body} = now.doc, name = LIST[body.kind];
  if (now.paging) return;
  now.paging = true;
  changed();
  try {
    const page = labelled(await from(now.topic, {...query, after: body.more}));
    if (mine !== asking || now.doc?.body.kind !== body.kind) return;
    older = true;
    const {[name]: here} = now.doc.body;
    now.doc = {...now.doc, body: {...now.doc.body, more: page.body.more ?? null, [name]: join(here, page.body[name] ?? [], body.kind === "logs")}};
  } catch (no) {
    if (mine === asking) now.no = no;
  } finally {
    if (mine === asking) now.paging = false;
    changed();
  }
}

/** `first` fica como está; de `rest` entra só o que ainda não está ali, embaixo ou (log) em cima. */
function join(first, rest, above) {
  const known = new Set(first.map((one) => one.id)), others = rest.filter((one) => !known.has(one.id));
  return above ? [...others, ...first] : [...first, ...others];
}

/** Linha de log e de tabela também precisam de um nome que não muda quando chegam outras. */
function labelled(fresh) {
  const {kind} = fresh.body, name = LIST[kind], seen = new Map();
  if (!name) return fresh;
  return {...fresh, body: {...fresh.body, [name]: fresh.body[name].map((one) => {
    if (one.id) return one;
    const text = one.key ?? `${one.at} ${one.text}`, times = (seen.get(text) ?? 0) + 1;
    seen.set(text, times);
    return {...one, id: `${times} ${text}`};
  })}};
}

function put(given) {
  const before = now.doc, fresh = labelled(given), {kind, hash} = fresh.body, name = LIST[kind];
  id = named(fresh) || (before && hash && before.body.hash === hash ? id : "");
  let {body} = fresh;
  if (name && before?.body.kind === kind) {
    const [was, is] = [before.body[name], body[name]], same = is.every((one, i) => one.id === was[i]?.id);
    if (older && kind === "held" && !same) older = false;      // algum já foi mandado: os de baixo podem não estar mais lá
    if (older || (["live", "logs"].includes(kind) && reading(document.querySelector(".panel > .body"), kind === "logs"))) {
      const rows = join(is, was, kind === "logs");
      body = {...body, [name]: kind === "live" && !older ? rows.slice(0, MOST) : rows, more: older ? before.body.more : body.more};
    }
  } else older = false;
  clearTimeout(timer);
  Object.assign(now, {doc: {...fresh, body}, was: null, late: false, no: null, row: body.selected ?? null});
  changed();
}
