// A conversa com um agente: o terminal dele, espelhado (ChatDoc, em 06-servico.md).

import {mark, tone} from "./bits.js";
import {icon} from "./icons.js";
import {Code, Markdown} from "./markdown.js";
import {get, send} from "./net.js";
import {calm, say} from "./over.js";
import {Opening} from "./pages.js";
import {doc, set, state} from "./state.js";
import {h, part} from "./view.js";

const post = (id, body, more = "") => send(`/api/chat/${encodeURIComponent(id)}${more}`, body);

export function Chat(shown) {
  if (!shown) return h("div.chat", {key: "chat"}, state.slow && Opening());
  const {id, title, asks, ask} = shown, {messages: past = [], older = shown.older} = state.past.get(id) ?? {}, last = shown.messages.at(-1)?.id;
  return h("section.chat", {key: id, "aria-label": title},
    h("header", null, mark(shown.mark, 22), h("h1.cut", null, title), h("span.badge", {class: tone(shown.state.tone), role: "status"}, shown.state.text)),
    h("div.scroll", {tabindex: "-1", ref: stay}, h("div.talked", {role: "log", "aria-label": title},
      older && h("button.do.outline.earlier", {key: "older", type: "button", on: {click: () => earlier(id, older)}}, "More"),
      [...past, ...shown.messages].map((one) => keyedMessage(one, one.id === last)),
      asks && h("section.asks", {key: "asks", role: "status"}, h("p", null, asks.text),
        !!asks.options.length && h("ul", null, asks.options.map((one) => h("li", {key: one.id}, one.label))), h("p.small", null, asks.where)))),
    Writer(id, ask, shown.state.tone === "ai"));
}

const keyedMessage = (one, last) => ({...part(Message, one.role, one.text, one.at, one.tool && JSON.stringify(one.tool), last), key: one.id});

/** Só textos nos argumentos: o documento chega inteiro a cada mudança, e a fala que não mudou não é lida de novo. */
function Message(role, text, at, tool, last) {
  if (role === "tool") return Tool(JSON.parse(tool), last);
  if (role === "user") return h("div.mine", null, h("p", null, text), h("time", null, at));
  if (role === "note") return h("p.noted", null, h("span.dot.t-neutral"), h("span", null, text));
  return Markdown(text ?? "");
}

const SIGN = {running: () => h("span.wheel.spin"), ok: () => icon("check", 15, 2.2), bad: () => icon("alert", 15)};

/** O que o agente fez, numa linha. Abrir mostra o pedido inteiro e a resposta. A tela de um terminal já nasce aberta. */
function Tool({name, title, text, state: how, out}, last) {
  const line = [h("span.sign", {class: how, title: how === "bad" ? "Did not work" : null}, SIGN[how]()), h("span.strong", null, title),
    h("span.said.mono.cut", null, text ?? "")];
  return out || text ? h("details.tool", {open: name === "Terminal" && last}, h("summary", {on: {click: hold}}, line, icon("chevron", 14)),
    text && Code(text), out && Code(out)) : h("div.tool", null, h("div.summary", null, line));
}

// ---- a rolagem

/** No fim da conversa, a tela acompanha o que chega. Quem subiu para ler fica onde está. */
function stay(el) {
  el.follows = true;
  const down = () => el.follows && el.scrollTo(0, el.scrollHeight), watch = new ResizeObserver(down);
  el.addEventListener("scroll", () => (el.follows = el.scrollHeight - el.scrollTop - el.clientHeight < 40), {passive: true});
  watch.observe(el.firstChild);
  watch.observe(el);
  down();
  return () => watch.disconnect();
}

/** Abrir uma linha não pode empurrar para cima a própria linha. */
const hold = ({currentTarget}) => (currentTarget.closest(".scroll").follows = false);

let bringing = false;
/** Falas mais antigas entram em cima sem que a que a pessoa lê saia do lugar. */
async function earlier(id, before) {
  if (bringing) return;
  bringing = true;
  try {
    const found = await get(`/api/chat/${encodeURIComponent(id)}?` + new URLSearchParams({before})), now = doc(`chat/${id}`);
    const here = document.querySelector(".chat .scroll"), have = state.past.get(id)?.messages ?? [], left = here && here.scrollHeight - here.scrollTop;
    const known = new Set([...have, ...(now?.messages ?? [])].map((one) => one.id));
    if (here) here.follows = false;
    state.past.set(id, {messages: [...found.messages.filter((one) => !known.has(one.id)), ...have], older: found.older});
    set({});
    if (here) requestAnimationFrame(() => here.scrollTo(0, here.scrollHeight - left));      // no mesmo quadro do desenho, antes de aparecer
  } catch (no) {
    say({text: no.text, action: no.action, bad: true});
  } finally {
    bringing = false;
  }
}

/** O documento traz só as últimas falas. As que saem dele por cima continuam na tela; se não há emenda com o que se tinha, começa de novo. */
export function heardChat(now, was) {
  const {id} = now, had = state.past.get(id), first = now.messages[0]?.id, at = was?.messages.findIndex((one) => one.id === first) ?? -1;
  if (at > 0) state.past.set(id, {messages: [...(had?.messages ?? []), ...was.messages.slice(0, at)], older: had ? had.older : was.older});
  else if (at < 0) state.past.delete(id);
}

// ---- escrever

function Writer(id, {placeholder, off}, works) {
  const key = `chat/${id}`, text = state.drafts.get(key) ?? "";
  return h("form.writer", {on: {submit: (event) => tell(event, id, key)}},
    off && h("p.small", {id: "off", role: "status"}, off),
    h("div.write", {class: off ? "off" : ""},
      h("textarea", {rows: 1, "aria-label": placeholder, placeholder, value: text, readonly: !!off, "aria-describedby": off && "off",
        on: {input: ({target}) => {
          state.drafts.set(key, target.value);
          set({});
        }, keydown: enter}}),
      works && h("button.stop", {type: "button", "aria-label": "Stop", title: "Stop",
        on: {click: () => post(id, {}, "/stop").catch(refused)}}, icon("stop", 16)),
      h("button.send", {type: "submit", "aria-label": "Send", "aria-disabled": off || !text.trim() ? "true" : null}, icon("send", 16, 2))));
}

/** Enter manda e Shift+Enter pula linha; ⌘⏎ também manda, como no app. */
function enter(event) {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  event.currentTarget.form.requestSubmit();
}

const refused = (no) => say({text: no.text, action: no.action, bad: true});

/** O texto só sai do campo quando o agente recebeu. */
async function tell(event, id, key) {
  event.preventDefault();
  const form = event.currentTarget, text = state.drafts.get(key) ?? "";
  if (!text.trim() || form.querySelector("[readonly]") || form.hasAttribute("aria-busy")) return;
  form.setAttribute("aria-busy", "true");
  calm();
  try {
    await post(id, {text});
    if (state.drafts.get(key) === text) {
      state.drafts.delete(key);
      form.querySelector("textarea").value = "";      // a resposta pode chegar antes do quadro que desenharia o texto
    }
    const list = document.querySelector(".chat .scroll");
    if (list) list.follows = true;
    set({});
  } catch (no) {
    refused(no);
  } finally {
    form.removeAttribute("aria-busy");
  }
}
