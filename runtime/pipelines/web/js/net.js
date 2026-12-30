// A conversa com o serviço: a sessão, os pedidos e os fluxos. Aqui ninguém desenha: quem quer saber passa funções para `start`.
//
// A chave da sessão mora só em sessionStorage e viaja só no cabeçalho Authorization. Nunca em endereço, cookie ou registro.

const KEEP = "racky.session";
const TRIES = [1, 2, 4, 8, 15];     // segundos entre uma tentativa e outra
const SILENCE = 40;                 // o serviço manda um sinal a cada 15 s: tanto tempo calado quer dizer que a ligação morreu
const FELL = "Racky stopped answering. Trying again.";

/** Um não do serviço: `text` vai para a tela e `action`, se houver, vira o botão dela. */
export class Refusal extends Error {
  constructor(text, status = 0, action = null) {
    super(text);
    Object.assign(this, {text, status, action});
  }
}

let hear = {doc() {}, pulse() {}, gone() {}, refused() {}, down() {}, locked() {}};
const places = new Map();           // lugar → os tópicos que ele acompanha
let line = {topics: [], stop: new AbortController(), fell: ""}, stale = false;      // a ligação de agora

/** Tira o código do endereço antes de qualquer outra coisa e troca por uma sessão. Devolve falso quando não há sessão. */
export async function start(handlers) {
  hear = handlers;
  const code = /^#code=([\w-]+)$/.exec(location.hash)?.[1];
  if (location.hash) history.replaceState(history.state, "", location.pathname + location.search);
  if (code) {
    const opened = await send("/api/session", {code}).catch(() => null);      // código usado ou velho: vale a sessão que já houver
    if (opened) sessionStorage.setItem(KEEP, opened.key);
  }
  document.addEventListener("visibilitychange", reopen);
  return !!sessionStorage.getItem(KEEP);
}

export const get = async (path) => (await ask(path)).json();
export const send = async (path, body) => (await ask(path, {method: "POST", body: JSON.stringify(body), headers: {"content-type": "application/json"}})).json();
export const file = async (path) => (await ask(path)).blob();

async function ask(path, more = {}) {
  const key = sessionStorage.getItem(KEEP);
  let answer;
  try {
    answer = await fetch(path, {cache: "no-store", ...more, headers: {...more.headers, ...(key ? {authorization: `Bearer ${key}`} : {})}});
  } catch (error) {
    if (more.signal?.aborted) throw error;
    throw new Refusal("Racky stopped answering.");
  }
  if (answer.ok) return answer;
  const {error} = await answer.json().catch(() => ({}));
  if (answer.status === 401 && path !== "/api/session") {
    sessionStorage.removeItem(KEEP);
    places.clear();
    reopen();
    hear.locked();
  }
  throw new Refusal(error?.text ?? "Racky stopped answering.", answer.status, error?.action);
}

/** O que cada lugar da página acompanha: `home` a lateral, `page` a tela, `panel` o painel, `sheet` a folha. O que mudou agora vem primeiro. */
export function follow(place, topics) {
  if ((places.get(place) ?? []).join(" ") === topics.join(" ")) return;
  places.delete(place);
  if (topics.length) places.set(place, topics);
  if (!stale) queueMicrotask(reopen);      // trocar de tela muda vários lugares de uma vez
  stale = true;
}

/** O navegador só abre 6 ligações com o mesmo endereço, somando todas as janelas: esta página usa uma só, e nenhuma enquanto está escondida. */
function reopen() {
  stale = false;
  line.stop.abort();
  const topics = [...new Set([...places.values()].reverse().flat())];
  line = {topics, stop: new AbortController(), fell: topics.length ? line.fell : ""};
  if (topics.length && !document.hidden) keep(line);
  tell();
}

async function keep(one) {
  const {signal} = one.stop;
  for (let tries = 0; !signal.aborted; tries++) {
    try {
      await read(one, () => {
        tries = 0;
        one.fell = "";
        tell();
      });
      one.fell = FELL;
    } catch (no) {
      if (signal.aborted || no.status === 401) return;
      one.fell = no.status ? no.text : FELL;
    }
    if (signal.aborted) return;
    tell();
    await new Promise((go) => setTimeout(go, 1000 * TRIES[Math.min(tries, TRIES.length - 1)]));
  }
}

/** Lê uma ligação até ela acabar. `alive` é chamado na primeira linha: só aí o serviço voltou de verdade. */
async function read(one, alive) {
  const silent = new AbortController(), stop = () => silent.abort();
  one.stop.signal.addEventListener("abort", stop);
  let watch = setTimeout(stop, 1000 * SILENCE), rest = "", first = true;
  try {
    const answer = await ask("/api/stream?" + new URLSearchParams(one.topics.map((topic) => ["topic", topic])), {signal: silent.signal});
    const reader = answer.body.pipeThrough(new TextDecoderStream()).getReader();
    for (let step; !(step = await reader.read()).done;) {
      clearTimeout(watch);
      watch = setTimeout(stop, 1000 * SILENCE);
      const lines = (rest + step.value).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        if (one.stop.signal.aborted) return;
        if (first) alive();
        first = false;
        take(JSON.parse(line));
      }
    }
  } finally {
    clearTimeout(watch);
    one.stop.signal.removeEventListener("abort", stop);
  }
}

function take({topic, doc, pulse, gone, error}) {
  if (doc) hear.doc(topic, doc);
  else if (pulse) hear.pulse(topic.slice("pulse/".length), pulse);
  else if (gone) hear.gone(topic);
  else if (error) hear.refused(topic, error);
}

const tell = () => hear.down(line.fell);
