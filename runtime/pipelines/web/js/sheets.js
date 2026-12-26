// As folhas que abrem por cima da página, uma linha para cada.
//
//   path(open)     de onde vem o documento, pedido uma vez ao abrir
//   topic(open)    ou o tópico que a folha acompanha enquanto está aberta
//   label          o título antes de o documento chegar, ou quando ele não traz um
//   large          a folha mais larga
//   draw(doc, open)   o miolo; o logo, o título e o Close já estão na moldura (over.js). Sem `draw`, a folha diz "Update Racky to see this."
//
// `open` é o que foi passado para `sheet({kind, ...})`.

import {Add, Build, New} from "./making.js";
import {SignIn} from "./sign_in.js";

export const sheets = {
  new: {label: "New pipeline", large: true, path: () => "/api/new", draw: New},
  add: {label: "Add", draw: Add, path: ({name, what, after, q}) => `/api/pipelines/${encodeURIComponent(name)}/add?` + new URLSearchParams({kind: what,
    ...(after ? {after} : {}), ...(q ? {q} : {})})},
  build: {label: "Build a connector", topic: () => "home", draw: Build},
  "sign-in": {label: "Sign in", topic: ({id}) => `sign-in/${id}`, draw: SignIn},
};
