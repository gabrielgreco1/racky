// As folhas que abrem por cima da página, uma linha para cada.
//
//   path(open)     de onde vem o documento, pedido uma vez ao abrir
//   topic(open)    ou o tópico que a folha acompanha enquanto está aberta
//   label          o nome falado antes de o documento chegar
//   draw(doc, open)   o miolo; o título e o Close já estão na moldura (over.js). Sem `draw`, a folha diz "Update Racky to see this."
//
// `open` é o que foi passado para `sheet({kind, ...})`.

export const sheets = {
  new: {label: "New pipeline", path: () => "/api/new"},
  add: {label: "Add", path: ({name, what, after, q}) => `/api/pipelines/${name}/add?` + new URLSearchParams({kind: what, ...(after ? {after} : {}), ...(q ? {q} : {})})},
  "sign-in": {label: "Sign in", topic: ({id}) => `sign-in/${id}`},
};
