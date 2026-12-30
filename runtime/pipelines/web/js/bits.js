// As peças pequenas que toda tela usa: a marca de um app, o botão de uma `Action`, o tom.

import {act, known} from "./act.js";
import {icon} from "./icons.js";
import {file} from "./net.js";
import {h} from "./view.js";

const TONES = ["neutral", "good", "warn", "bad", "info", "ai"];
export const tone = (name) => `t-${TONES.includes(name) ? name : "neutral"}`;

const ROUND = ["python", "claude", "slack", "wise", "chromium"];      // desenho que enche o quadro: um pixel a menos para parecer do mesmo tamanho

/** Uma `Mark`: logo de marca, logo salvo no pipeline (`@`), ícone ou letras. */
export function mark(it, size = 20, kind = "") {
  if (!it) return null;
  if (it.icon) return icon(it.icon, size);
  if (it.letters) return h("span.letters", {style: {"--size": `${size}px`}}, it.letters);
  const own = it.logo.startsWith("@"), look = {key: it.logo, class: `logo ${kind} ${it.logo.startsWith("aws_") ? "aws" : ""}`, alt: "", width: size,
    height: size, draggable: "false"};
  return h("img", own ? {...look, ref: (img) => borrow(it.logo, img)} : {...look, src: `/api/logos/${encodeURIComponent(it.logo)}.svg?dark=1`});
}

/** A marca dentro do quadrado cinza de 30, ou de 38 com `big`. */
export const badge = (it, big) => h(big ? "span.ico.big" : "span.ico", null, mark(it, it.icon ? 16 : big ? 24 : ROUND.includes(it.logo) ? 19 : 20));

/** A peça da nuvem: o quadrado colorido da AWS já é o próprio; as outras vão no cinza. */
export const piece = (it) => (it.logo?.startsWith("aws_") ? mark(it, 30) : badge(it));

/** O logo de um `@` diz quais apps a pessoa usa: pede chave, então vem por `fetch` e vive como `blob:` enquanto alguém o mostra. */
const lent = new Map();                // id → {users, url}
function borrow(id, img) {
  const one = lent.get(id) ?? {users: 0, url: file(`/api/logos/${id.split("/").map(encodeURIComponent).join("/")}.svg?dark=1`).then(URL.createObjectURL,
    () => "")};
  lent.set(id, one);
  one.users++;
  one.url.then((url) => url && img.isConnected && (img.src = url));
  return () => {
    one.users--;
    queueMicrotask(async () => {       // no mesmo desenho outro lugar pode ter pegado o mesmo logo
      if (one.users || lent.get(id) !== one) return;
      lent.delete(id);
      URL.revokeObjectURL(await one.url);
    });
  };
}

/** Uma `Action` como botão. `to` diz a quem mandar, ver `act`; `bare` = só o ícone, com o nome falado; `before` roda no clique. Id `ui.*` que não conhecemos
 *  não vira botão. */
export function button(action, to, {bare = false, size = 14, before = () => {}, ...more} = {}) {
  if (!action || !known(action.id)) return null;
  const off = action.off || null;
  return h("button", {
    key: action.id + (action.label ?? ""), ...more, type: "button", class: `do ${bare ? "bare" : action.style} ${more.class ?? ""}`,
      title: off ?? (bare ? action.label : null), "aria-label": bare ? action.label : more["aria-label"],
    "aria-disabled": off ? "true" : null, on: {click: async ({currentTarget}) => {
      if (off) return;
      before();
      currentTarget.setAttribute("aria-busy", "true");      // fora do desenho: some sozinho, mesmo que nada mais mude na tela
      await act(action, to).finally(() => currentTarget.removeAttribute("aria-busy"));
    }},
  }, action.icon && icon(action.icon, size), !bare && action.label);
}

/** Três barrinhas, dez ou trinta: `h` já vem em pixels. */
export const bars = (list, press) => list.map((bar, i) => h(press ? "button.bar" : "span.bar", {
  key: bar.run ?? i, class: tone(bar.tone), style: {height: `${bar.h}px`},
  ...(press ? {type: "button", title: bar.title, "aria-label": bar.title, tabindex: i === list.length - 1 ? "0" : "-1",
    on: {click: () => press(bar), keydown: beside}} : {}),
}));

/** Trinta barras são uma parada só do Tab, na mais nova; as setas andam entre elas. */
function beside({key, currentTarget}) {
  ({ArrowLeft: currentTarget.previousElementSibling, ArrowRight: currentTarget.nextElementSibling})[key]?.focus();
}
