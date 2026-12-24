// A coluna do agente. A área e o tamanho são daqui (`aside.agent`); o que vai dentro sai deste `Agent`.
//
// `doc` é o AgentDoc de `agent/<name>`, ou null. O campo de escrever leva `data-agent-field` e guarda o texto em `state.drafts` ("agent/<name>"): é ali que `ui.write` põe o dele.

import {h} from "./view.js";

export const Agent = () => h("div.talk", null, h("header"));
