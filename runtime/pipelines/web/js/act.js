// O que acontece quando a pessoa clica numa `Action` (05-telas.md). As `ui.*` são daqui; as outras vão para o serviço.

import {confirm, say, sheet} from "./over.js";
import {Refusal, get, send} from "./net.js";
import {replay} from "./replay.js";
import {address, choose, doc, go, openTopic, redraw, set, state, tabFor} from "./state.js";

/** id → função(args). Id `ui.*` fora daqui não vira botão. `ui.open_web` é só do app: esta já é a página. */
export const UI = {
  "ui.select": select,
  "ui.new": () => sheet({kind: "new"}),
  "ui.add": ({kind, after}) => sheet({kind: "add", name: state.at.name, what: kind ?? (page()?.mode === "live" ? "source" : "step"), after: after ?? null}),
  "ui.apps": () => sheet({kind: "add", name: state.at.name, what: "source", after: null}),
  "ui.open": ({url, topic}) => (topic ? openTopic(topic) : /^https:\/\//.test(url) && window.open(url, "_blank", "noopener,noreferrer")),
  "ui.open_file": (args) => post(here(), "ui.open_file", args),
  "ui.replay_build": async () => replay(await get(`/api/pipelines/${state.at.name}/build`)),
  "ui.hold_view": () => set({held: !state.held}),
  "ui.write": ({text}) => {
    state.drafts.set(`agent/${state.at.name}`, text);
    redraw();
    requestAnimationFrame(() => document.querySelector("[data-agent-field]")?.focus());
  },
};
export const known = (id) => !id.startsWith("ui.") || Object.hasOwn(UI, id);

const page = () => doc(`pipeline/${state.at.name}/${state.at.view}`);
/** Quem recebe: um pipeline, ou Connections para o que é da casa inteira. */
export const receiver = (name) => (name ? `/api/pipelines/${name}/actions` : "/api/connections/actions");
const here = () => receiver(state.at.page === "pipeline" && state.at.name);

const going = new Set();               // o que já foi pedido e ainda não respondeu: dois cliques são um pedido

/** `to` é o caminho de quem recebe; sem ele, o da tela aberta. Devolve a resposta, ou null quando não foi. */
export async function act(action, to = here()) {
  if (action.off) return null;
  const args = action.args ?? {}, own = UI[action.id];
  if (action.ask && !await confirm(action)) return null;
  if (!own) return post(to, action.id, args, action.values);
  try {
    return await own(args);
  } catch (no) {
    return refused(no);
  }
}

/** Manda uma ação. Não repete sozinho: a pessoa decide se clica de novo. */
export async function post(to, id, args = {}, values) {
  const body = {id, args, ...(values ? {values} : {})}, same = to + JSON.stringify(body);
  if (going.has(same)) return null;
  going.add(same);
  try {
    const answer = await send(to, body);
    if (answer.say) say({text: answer.say});
    if (answer.open) openTopic(answer.open);
    return answer;
  } catch (no) {
    return refused(no);
  } finally {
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
  if (node || tab) choose({...(node ? {node, run: undefined} : {}), ...(run ? {run} : {}), tab: tab ?? tabFor(node, doc(`pipeline/${where}`), now?.tab)}, where);
}
