// O que acontece quando a pessoa clica numa `Action` (05-telas.md). As `ui.*` são daqui; as outras vão para o serviço.

import {calm, confirm, say, sheet} from "./over.js";
import {Refusal, get, send} from "./net.js";
import {expect, renew} from "./panel-doc.js";
import {replay} from "./replay.js";
import {address, choose, doc, go, openTopic, set, state, tabFor} from "./state.js";

/** id → função(args). Id `ui.*` fora daqui não vira botão. `ui.open_web` é só do app: esta já é a página. */
export const UI = {
  "ui.select": select,
  "ui.new": () => sheet({kind: "new"}),
  "ui.add": ({kind, after}) => sheet({kind: "add", name: state.at.name, what: kind ?? (page()?.mode === "live" ? "source" : "step"), after: after ?? null}),
  "ui.build_connector": () => sheet({kind: "build"}),
  "ui.apps": () => sheet({kind: "add", name: state.at.name, what: "source", after: null}),
  "ui.open": ({url, topic}) => (topic ? openTopic(topic) : /^https:\/\//.test(url) && window.open(url, "_blank", "noopener,noreferrer")),
  "ui.open_file": ({path, line}) => post(here(), "ui.open_file", {path, line}),
  "ui.replay_build": async () => replay(await get(`/api/pipelines/${state.at.name}/build`)),
  "ui.hold_view": () => set({held: !state.held}),
  "ui.write": ({text}) => {
    state.drafts.set(`agent/${state.at.name}`, text);
    set({turn: state.turn + 1});
    requestAnimationFrame(() => document.querySelector("[data-agent-field]")?.focus());
  },
};
export const known = (id) => !id.startsWith("ui.") || Object.hasOwn(UI, id);

const page = () => doc(`pipeline/${state.at.name}/${state.at.view}`);
/** Quem recebe: um pipeline, ou Connections para o que é da casa inteira. */
export const receiver = (name) => (name ? `/api/pipelines/${encodeURIComponent(name)}/actions` : "/api/connections/actions");
const here = () => receiver(state.at.page === "pipeline" && state.at.name);

/** De qual pipeline é o botão: o menu e o aviso da lateral podem ser de outro, não do que está aberto. */
const about = (to) => {
  const name = /^\/api\/pipelines\/([^/]+)\/actions$/.exec(to)?.[1];
  return name ? {pipeline: decodeURIComponent(name)} : {};
};

const going = new Set();               // o que já foi pedido e ainda não respondeu: dois cliques são um pedido

/** `to` é o caminho de quem recebe; sem ele, o da tela aberta. Devolve a resposta, ou null quando não foi. */
export async function act(action, to = here()) {
  if (action.off) return null;
  const args = action.args ?? {}, own = UI[action.id];
  if (action.ask && !await confirm(action)) return null;
  if (!own) {
    const answer = await post(to, action.id, args, action.values);
    if (answer) action.done?.();
    return answer;
  }
  try {
    return await own({...about(to), ...args});
  } catch (no) {
    return refused(no);
  }
}

/** O que troca o plano ou o conserto que a própria pessoa tem na tela: o novo entra sem perguntar. */
const SWAPS = /^(place\..+|plan\.(make|discard)|remove|fix\.(discard|keep))$/;
/** O que só vale com um sim no app: o serviço segura a resposta até a pessoa confirmar lá. */
const CONFIRMED = /^((plan|fix)\.approve|rollback|discard|connection\.remove)$/;
const created = () => !!page()?.menu?.some(({id}) => id === "pause" || id === "unpause");
/** Um ajuste só espera o sim no que já roda; `remove`, no que não existe em lugar nenhum e sai da lista na hora. */
const asks = (id, args, to) => CONFIRMED.test(id) || (id === "auto_fix" && args.on) || (id === "settings.save" && created())
  || (id === "remove" && !args.place && !created() && about(to).pipeline === state.at.name);

/** Manda uma ação. Não repete sozinho: a pessoa decide se clica de novo. */
export async function post(to, id, args = {}, values) {
  const body = {id, args, ...(values ? {values} : {})}, same = to + JSON.stringify(body);
  if (going.has(same)) return null;
  going.add(same);
  calm();
  let hush = () => {};
  const there = setTimeout(() => {
    if (asks(id, args, to)) hush = say({text: "Confirm on this Mac.", stay: true});
  }, 300);
  if (SWAPS.test(id)) expect();
  try {
    const answer = await send(to, body);
    hush();
    if (answer.say) say({text: answer.say});
    if (answer.open) openTopic(answer.open);
    return answer;
  } catch (no) {
    if (SWAPS.test(id)) expect(false);
    hush();
    return refused(no);
  } finally {
    clearTimeout(there);
    going.delete(same);
  }
}

function refused(no) {
  if (!(no instanceof Refusal)) throw no;
  if (no.status !== 401) say({text: no.text, action: no.action, bad: true});
  return null;
}

/** Vai até ali; o que faltar fica como está. A aba que falta é a que faz sentido para a caixa. */
export function select({pipeline = state.at.name, view = pipeline === state.at.name ? state.at.view : "steps", node, tab, run}) {
  const at = {page: "pipeline", name: pipeline, view}, where = `${pipeline}/${view}`, now = state.picks.get(where);
  if (address(at) !== location.pathname) go(at);
  if (tab) {                            // pediu uma aba: quer ver o que há nela, e o de agora
    state.raised = true;
    renew();
  }
  if (node || tab) choose({...(node ? {node, run: undefined} : {}), ...(run ? {run} : {}), tab: tab ?? tabFor(node, doc(`pipeline/${where}`), now?.tab)},
    where);
}
