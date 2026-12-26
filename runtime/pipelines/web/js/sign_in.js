// A folha de entrar numa conta: um desenho para cada `state` de SignInDoc (05-telas.md). Quem anda é o serviço; aqui só se mostra e se manda o clique.
//
// O que a pessoa digita não passa por `state`: sai do campo direto para o pedido, e o segredo some do campo no mesmo instante.

import {act} from "./act.js";
import {button} from "./bits.js";
import {icon} from "./icons.js";
import {Field} from "./making.js";
import {send} from "./net.js";
import {calm, land, say} from "./over.js";
import {set, state} from "./state.js";
import {h} from "./view.js";

const LEAVE = ["sign_in.cancel", "sign_in.close"];
const SAFE = ["sign_in.allow", "sign_in.account"];      // um sim: o foco nunca nasce nele
const SHOWN = 6000;                                     // "This closes by itself": tempo para ler em que conta entrou
const box = (id) => `/api/sign-ins/${encodeURIComponent(id)}`;

export function SignIn(shown) {
  const {state: now, fields, steps, text, code, url, account, goes_to: goes} = shown, done = now === "done";
  // Outro estado, outros campos ou outra lista: outro miolo, e o foco vai para o começo dele.
  return h(fields.length ? "form.signing" : "div.signing", {key: [now, ...fields.map((one) => one.id), steps.length].join(" "), class: `is-${now}`,
    ref: (el) => arrive(el, shown), on: fields.length ? {submit: (event) => next(event, shown)} : {}},
    h("div.inside", null,
      text && h("p.says-so", {role: now === "failed" ? "alert" : "status"}, SIGN[now]?.(), h("span", null, text)),
      done && account && h("p.whose", null, account),
      code && Code(code, url),
      !!steps.length && h(done ? "ul.to-do" : "ol.to-do", null, steps.map((one, i) =>
        h("li", {key: i}, h("span", null, one.text), one.url && Address(one.url)))),
      fields.map((one) => Field(one.id, one.label, one.help, h("input", {id: `field-${one.id}`, name: one.id, type: one.secret ? "password" : "text",
        autocomplete: "off", autocapitalize: "off", spellcheck: "false", "aria-describedby": one.help && `help-${one.id}`,
        on: {dragover: (event) => event.preventDefault(), drop: dropped}})))),
    h("footer", null, goes && h("p.promise", null, icon("lock", 15), h("span", null, goes.text, goes.by && h("span.author", null, goes.by))),
      h("div.row.end", null, shown.actions.map((action, i) => Press(action, shown, i === start(shown.actions))))));
}

const wheel = () => h("span.wheel.spin");
/** O sinal ao lado da frase. Enquanto alguém faz algo fora daqui, a roda diz que esta folha está esperando. */
const SIGN = {browser: wheel, window: wheel, checking: wheel, code: wheel, confirm: () => icon("shield", 18), done: () => icon("check", 18, 2.2),
  failed: () => icon("alert", 18)};

/** Em que botão o foco nasce quando não há campo: no último, que é o que continua, menos quando ele é um sim. */
const start = (actions) => (actions.some((one) => SAFE.includes(one.id)) ? 0 : actions.length - 1);

function Press(action, shown, first) {
  const at = {"data-first": first && !shown.fields.length};
  if (LEAVE.includes(action.id)) return Plain(action, at, () => leave(shown.id, action));
  if (action.id === "sign_in.next" && shown.fields.length) return Plain(action, {type: "submit"});
  if (action.id === "sign_in.refuse") return Plain(action, at, async () => await act(action, box(shown.id)) && set({sheet: null}));
  return button(action, box(shown.id), at);
}
const Plain = (action, more, click) => h("button.do", {key: action.id, class: action.style, type: "button", ...more, on: click ? {click} : {}}, action.label);

/** Sai da folha na hora; se o serviço já esqueceu este login, tanto faz. */
function leave(id, action) {
  calm();
  set({sheet: null});
  send(box(id), {id: action.id, args: action.args}).catch(() => null);
}

async function next(event, shown) {
  event.preventDefault();
  const form = event.currentTarget, values = Object.fromEntries(new FormData(form)), press = form.querySelector("[type=submit]");
  if (press.hasAttribute("aria-busy")) return;
  for (const input of form.querySelectorAll("[type=password]")) input.value = "";
  press.setAttribute("aria-busy", "true");
  calm();
  try {
    await send(box(shown.id), {id: "sign_in.next", args: {id: shown.id}, values});
  } catch (no) {
    say({text: no.text, action: no.action, bad: true});
    form.querySelector("input")?.focus();
  } finally {
    press.removeAttribute("aria-busy");
  }
}

/** "Drop the JSON file here": o arquivo solto num campo vira o texto dele. */
async function dropped(event) {
  const input = event.currentTarget, [file] = event.dataTransfer.files;
  if (!file) return;
  event.preventDefault();
  input.value = await file.text();
  input.focus();
}

function arrive(el, {id, state: now, steps, actions}) {
  land(el);
  if (now !== "done" || steps.length) return null;
  const timer = setTimeout(() => state.sheet?.id === id && leave(id, actions[0]), SHOWN);
  return () => clearTimeout(timer);
}

const Code = (code, url) => h("div.code-to-type", null, h("output.mono", null, code),
  h("button.do.outline", {type: "button", on: {click: async () => {
    await navigator.clipboard.writeText(code);
    say({text: "Copied"});
  }}}, "Copy"), url && Address(url));

/** Um link de verdade: abre no próprio clique, e para onde vai está à vista antes dele. O nome do site aparece sempre inteiro; o resto corta no meio. */
export function Address(url) {
  const bare = url.replace(/^https:\/\//, ""), site = bare.split(/[/?#]/)[0].length;
  const shown = bare.length > site + 40 ? `${bare.slice(0, site + 22)}…${bare.slice(-14)}` : bare;
  return h("a.address-of", {href: url, title: url, target: "_blank", rel: "noopener noreferrer"}, h("span", null, shown), icon("arrow", 13));
}
