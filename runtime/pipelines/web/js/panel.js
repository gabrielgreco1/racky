// O painel de baixo. A área e o tamanho são daqui; o miolo de cada aba entra em `bodies`.
//
//   bodies.data = (body, doc) => h("div.data", ...)      uma função por `body.kind` de PanelDoc (05-telas.md)
//
// `doc` é o PanelDoc do tópico de `panelTopic()`; null = ainda não chegou, ou nada está escolhido. `tabs`, `caption`, `actions` e `newer` vão em `div.tabs`.

import {h} from "./view.js";

export const bodies = {};

export const Panel = (doc) => h("section.panel", {key: "panel", "aria-label": doc?.title, tabindex: "-1"},
  h("div.tabs"),
  h("div.body", null, doc && (bodies[doc.body.kind]?.(doc.body, doc) ?? h("p.dim", null, Object.keys(bodies).length ? "Update Racky to see this." : ""))));
