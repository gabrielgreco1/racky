# As telas: um desenho pronto, duas janelas

O serviço (`racky/control/`) monta **documentos prontos para desenhar**. O app em Swift e a página web só desenham: não calculam posição, não formatam
número, não decidem texto. Assim as duas telas são sempre iguais e quem testa um documento testou as duas.

Referência visual, aprovada pelo dono: as imagens em `docs/pipelines/telas/*.png` (Apps, Main, Web, Cloud, Connections). **Nada nelas muda sem ele pedir.**
O que não aparece nelas (painel de ajustes, folhas, estados de erro) segue o mesmo desenho. Exemplos completos de cada documento: `runtime/pipelines/fixtures/views/`.
Os testes do Swift, da web e do serviço leem os mesmos arquivos.

## Regras dos documentos
- Texto em inglês, curto, sem travessão no meio. Número, dinheiro, data e hora já formatados (`48,214`, `R$ 249.90`, `06:41:33`).
- `rev` cresce a cada mudança; o cliente troca o documento inteiro e só repinta o que ficou diferente. Não existe remendo.
- Cliente ignora chave que não conhece; `tone` desconhecido = `neutral`; corpo de painel desconhecido mostra "Update Racky to see this."
- `null` ou ausente = não desenha. Nenhum texto de espera ("loading") fica gravado em documento.
- Dado de fora (nome de linha, corpo de evento, log) é texto puro. Nunca vira HTML, link, markdown ou cor.

```
Tone   = neutral | good | warn | bad | info | ai        info = azul, precisa da pessoa. ai = violeta, feito por agente
Mark   = {"logo": "<id em brands.json>"} | {"logo": "@<pipeline>/<conector>"} | {"icon": "clock"}      @ = logo.svg salvo na pasta do pipeline
Icon   = clock monitor shield plus play pause replay lock check cross pencil mail bolt file table folder terminal gear alert arrow eye
Action = {"id", "label", "style": "primary"|"outline"|"plain", "icon"?, "args"?: {}, "ask"?: "texto da confirmação", "off"?: "motivo"}
Path   = [["M",x,y], ["L",x,y], ["Q",cx,cy,x,y], ["C",x1,y1,x2,y2,x,y]]
```
Clicar numa `Action` = `POST /api/pipelines/<name>/actions {"id", "args"}` (tabela em `06-servico.md`). As de id `ui.*` são do próprio cliente
(`ui.select {node, tab}`, `ui.replay_build`, `ui.add`, `ui.open {url}`).

## HomeDoc, tópico `home`
```
{"rev", "status": {"text": "1 cloud computer running"} | null,
 "needs": [{"id", "pipeline": "hotel-prices", "title": "hotel-prices", "text": "Fix ready", "tone": "info", "action": Action(ui.select)}],
 "pipelines": [{"name", "text": "7 apps, live", "marks": [Mark x3], "bars": null}, {"name", "text": "Every day, 06:00", "marks": null, "bars": [{"h": 11, "tone"}, x7]}],
 "agents": [{"id", "mark", "title": "price-watcher"}], "empty": {"title", "text", "action"} | null}
```

## PipelineDoc, tópico `pipeline/<name>/<view>`
```
{"rev", "name", "client": {"name": "Acme", "letter": "A", "color": "#5b5fd6"} | null, "mode": "live"|"runs", "place": "aws"|"gcp"|"azure"|"mac",
 "badge": {"text": "7 of 10 connected", "tone": "ai"}, "views": [{"id": "steps", "label": "Steps"}, {"id": "where", "label": "Where it runs"}], "view",
 "places": [{"id", "label", "logo", "selected", "off"?}] | null,          só na vista where
 "actions": [Action], "strip": Strip, "notice": {"tone", "text", "action"?} | null, "canvas": Canvas, "select": {"node", "tab"}}
```
`select` é a sugestão de abertura (o que precisa da pessoa, senão o primeiro nó). O cliente respeita a escolha da pessoa depois disso.

**Strip**
```
{"kind": "live", "on": true, "mark", "title": "Shopify", "text": "Order of R$ 249.90", "count": "1,285 events today", "action": pause|resume}
{"kind": "runs", "label": "Last 30 runs", "bars": [{"h": 13, "tone", "run": 213, "title": "Run 213, fixed by Claude"}], "text": "28 clean, 1 fixed by Claude, 1 waiting", "action"}
{"kind": "where", "options": [{"id": "today"|"claude"|"mine", "label"}], "selected", "text": "Nothing stays on between runs. Under US$ 1 a month."}
```

**Canvas**
```
{"kind": "live"|"steps"|"where", "size": [w, h], "fit": [0.7, 1.25], "dots": true, "titles": [{"x", "y", "mark", "text"}],
 "lanes": [{"id", "y", "h", "mark", "title": "Lambda", "text": "short steps", "empty": {"x", "text": "Empty, costs nothing"} | null, "drop": "function"|null}],
 "nodes": [Node], "wires": [Wire], "pulses": {"<fonte>": {"color", "ms", "path": Path}}, "flow": {"<serviço>": [{"path": Path, "ms": 420, "flash": "<nó>"}]}}
```
O cliente escala o desenho para caber (`k = clamp(min(largura/w, altura/h))`), centraliza e deixa rolar e dar zoom. Faixas (`lanes`) se estendem pela largura toda.

**Node** (sempre `id, shape, x, y, w, h, state`; `drag`: true = a pessoa pode arrastar)
| shape | O que é | Chaves |
|---|---|---|
| `tile` | um app da tela ao vivo | `mark, title, label` (nome curto embaixo), `progress` 0..1, `by`: `claude`\|`codex` |
| `card` | caixa com título | `mark, title, text, mono` (text em fonte de código), `text_tone` ausente = neutral, `body`: [Block], `foot`: {text, tone} |
| `service` | duas peças da nuvem numa caixa | `rows`: [{mark, title, text, tone}] ligadas por um risco vertical |
| `ghost` | "Add an app", "Add a step" | `title`, `action` |
| `more` | "+12" quando não cabe | `title`, `action` |

`state`: `idle` (apagado) · `waiting` · `running` · `ok` · `failed` · `fixing` · `needs_you` · `building` · `new` · `paused`.
| state | ponto | borda | pé |
|---|---|---|---|
| waiting | anel cinza | mais escura | tom 3 |
| running | roda clara | `#8b8f98` | texto normal |
| ok | verde | normal | tom 2 |
| failed | vermelho | vermelha | vermelho claro |
| fixing, building | roda violeta (no tile: anel de progresso violeta + selo do agente) | violeta | violeta claro |
| needs_you | azul (no tile: anel azul + selo "!") | azul | azul claro |
| new | violeta | violeta tracejada na vista where | violeta claro |

**Block** (o miolo do cartão)
```
{"type": "changes", "lines": [{"mark", "before": "R$ 249,90", "after": "249.90"}]}        {"type": "join", "marks": [Mark], "to": "Ana"}
{"type": "count", "value": "48,214", "label": "customers"}                                 {"type": "checks", "lines": [{"text", "state": "ok"|"bad"|"waiting"}]}
{"type": "pairs", "lines": [["Praia Norte", "412.00"]], "dim": false}                       {"type": "marks", "marks": [Mark], "more": 3}
{"type": "page", "address": "hotels.example/floripa", "lines": [["Praia Norte", "R$ 412"]], "bar": {"text": "GET /api/v2/rates 200", "tone"}}
```

**Wire** `{"id", "from", "to", "path": Path | null, "curve": "side"|"down"|null, "style": "solid"|"dots"|"dash", "tone": "dim"|"normal"|"strong"|"live", "arrow": bool, "ports": bool, "flow": bool}`
Com `path`, o cliente desenha o caminho. Com `curve`, calcula das caixas, porque elas andam quando a pessoa arrasta:
```
side: (x1,y1) = meio da direita de from, (x2,y2) = meio da esquerda de to, m = max(26, |x2-x1|/2): M x1 y1 C x1+m y1 x2-m y2 x2 y2
down: (x1,y1) = meio de baixo de from,   (x2,y2) = meio de cima de to,     m = max(22, |y2-y1|/2): M x1 y1 C x1 y1+m x2 y2-m x2 y2
```
Cores: dim `#3a3d44`, normal `#555962`, strong `#6b6f78`, live `#ecedef`; ponta de seta `#80848d`. `ports` = bolinha de 7 px nas pontas. `flow` = tracejado andando (`5 6`, 11 px a cada 0,5 s).

**Pulso** (só ao vivo): o tópico `pulse/<name>` manda `{"source", "at", "text", "count", "tone"}` a cada evento que terminou (no máximo 6 por segundo, o resto só conta).
O cliente acende o tile, corre um traço de 15 px pelo `pulses[source].path` em `ms`, acende o serviço, corre os trechos de `flow` e acende cada nó. Atualiza a faixa.
Com "reduzir movimento": só acende. Sem evento, nada se mexe: a tela nunca inventa movimento.

## PanelDoc, tópico `panel/<name>/<view>/<node>/<tab>`
```
{"rev", "node", "mark", "title", "tabs": [{"id", "label"}], "tab", "caption": "hotel_prices, 5 of 1,291 rows" | null, "actions": [Action], "body": Body}
```
| kind | Conteúdo |
|---|---|
| `arrives` | `way`: [{mark, title, text}] · `request`: {method, address, lines: [{text, used}]} · `fields`: {columns: ["Field","Column","Value"], rows: [[t, t, t]]} · `proof`: {icon, text, tone} |
| `live` | `rows`: [{id, mark, title, event, text, at, took, tone, mark_text}] últimos 50, novos em cima · `more` |
| `data` | `columns`: [{id, label, align, mono}] · `rows`: [{key, cells}] · `selected` · `source`: {title: "Where this row came from", items: [{label, marks, text, mono}]} · `more` |
| `code` | `files`: [{path, label}] · `file` · `lines`: [{n, text, op}] · `editable`: false |
| `logs` | `lines`: [{at, text, tone}] · `more` |
| `fix` | `tested`: [{text, state}] · `mark, file, note: "3 lines changed"` · `lines`: [{op: " "\|"-"\|"+", text}] · `held`: "3 orders are waiting" |
| `plan` | `question`: {title: "Where hotels.example runs", options: [{id, mark, title, text, selected}], text} · `columns: ["Will create","Name","Detail"]` · `rows`: [{mark, kind, name, detail, state: new\|change\|same\|remove\|doing\|done}] · `cost` · `account` · `hash` |
| `terminal` | `lines`: [{who, mark, text, tone}] comandos de verdade, sem segredo |
| `settings` | `groups`: [{title, fields: [{id, label, help, type: text\|number\|choice\|list\|time\|switch\|sign_in, value, options, error}]}] · salvar = `settings.save {node, values}` |
| `empty` | {title, text, action} |

Abas por nó: fonte ao vivo = What arrives, Live, *(tabela)*, Code, Settings · passo = Data, Code, Logs · conferência = Data, Code, Logs · destino = Data, Settings, Logs ·
com conserto pendente, Fix vem primeiro · vista where = Plan, Code, Terminal.

## AgentDoc, tópico `agent/<name>`
```
{"rev", "agent": {"id": "claude", "title": "Claude Code", "text": "On your Claude plan", "session": "<id>"|null}, "state": {"text": "Building 2 apps", "tone": "ai"},
 "building": [{"node", "mark", "title": "PostgreSQL", "stage": "sign-in", "progress": 0.5, "by": "claude"}],
 "messages": [{"id", "kind": "user"|"step"|"say", "title", "text", "tone", "mark"}], "needs": {"mark", "text": "LinkedIn Ads needs you", "action"} | null,
 "auto_fix": {"on": false, "title": "Apply fixes without asking", "text": "Only when every check passes"} | null, "suggestion": {"mark", "text"} | null,
 "ask": {"placeholder": "Ask for a change", "off": null}}
```
`user` e `say` vêm da conversa de verdade com o agente; `step` são os avisos do serviço e os `racky pipeline note` dos agentes. Etapas de um conector:
`docs` 0.15 · `sign-in` 0.5 · `code` 0.65 · `sample test` 0.75 · `real test` 0.85 · pronto 1.

## BuildDoc (`GET /api/pipelines/<name>/build`), para "Watch it being built"
`{"seconds": 14, "frames": [{"t": 1.3, "nodes": {"stripe": {"state", "progress", "by"}}, "message": Message | null, "badge": {...} | null}]}` montado do registro real da
construção, comprimido para 10 a 20 segundos. O cliente toca por cima do desenho atual e volta para ele.

## ConnectionsDoc, tópico `connections`
```
{"rev", "title", "text", "ai": [Card + {"places": ["This Mac", "Your cloud machine"]}], "ai_note", "clouds": [Card], "clouds_text",
 "found": {"mark", "title": ["Found in your", "AWS", "account"], "text", "items": [Card]} | null, "found_note", "others": [Card]}
Card = {"id", "mark", "title", "text", "mono": bool, "state": {"text": "Signed in", "tone": "good"} | null, "action": Action | null, "note": "Never copied" | null, "selected": bool}
```
## SignInDoc, tópico `sign-in/<id>`
`{"rev", "id", "mark", "title": "Sign in to Slack", "state": "app"|"browser"|"code"|"key"|"checking"|"done"|"failed", "text", "steps": [{"text", "url"}], "url", "code",
"fields": [{"id", "label", "secret", "help"}], "account", "actions": [Action]}`. Segredo digitado vai direto para o serviço e dele para o cofre; o campo nunca volta com valor.

## AddDoc (`GET /api/pipelines/<name>/add?q=`)
`{"items": [{"id", "mark", "title", "text": "webhook"|"API"|"database"|"mailbox"|"site"}], "ask": {"text": "Build a connector for \"Acme ERP\"", "action"} | null}`

## Só na web (no app essas páginas já existem)
Todas: `{"rev", "title", "text", "off": "Open Racky to use this." | null, "empty": {"title", "text", "action"} | null, ...}`.
```
sessions    "rows": [{"id", "mark", "title", "text", "state": {text, tone}}]                                  clicar abre chat/<id>
chat/<id>   ChatDoc, em 06-servico.md
computers   "items": [{"id", "title", "text", "where": "This Mac", "state", "session": id|null, "picture": "<versão>"|null}]      foto em /api/computers/<id>/picture?v=
data        "items": [{"id", "mark", "title", "text"}], "selected", "table": {"caption", "columns", "rows", "more"}               ?id=&after=
library     "items": [{"id", "mark", "title", "text", "kind"}], "yours": [igual], "action"
```

## Desenho (cores e medidas tiradas das imagens)
| Papel | Cor | Token no app |
|---|---|---|
| barra, lateral, painel de baixo, coluna do agente | `#141518` | chrome / sidebar / panel |
| canvas, cabeçalho, faixa, caixas de código | `#0e0f11` | canvas |
| cartão · borda · tile | `#16171a` · `#2c2e33` · `#17181b` | |
| linha selecionada · item do menu · aba ativa · segmento ativo | `#1c1d21` · `#23252a` · `#2c2e33` · `#3a3c42` | secondary · sidebarSelected · accent · |
| divisória · botão com contorno | `#222429` · `#44474e` | |
| texto 1 · 2 · 3 | `#ecedef` · `#b4b7be`/`#a4a7ae` · `#9a9da5`/`#8b8f98` | textPrimary · textSecondary · textTertiary |
| botão cheio | `#e6e8ec` com texto `#141518` | primary |
| good · texto · fundo | `#3ecf8e` · `#8fe3b4` · `#17301f` | dataValid |
| info · texto · fundo | `#8ab4ff` · `#a9c8ff` · `#1d2a40` | locate |
| ai · texto · fundo | `#a685ff` · `#c9b6ff` · `#2b2342` | aiAccent |
| warn · bad · texto bad · fundo bad | `#eab308` · `#ff6568` · `#ffb0b1` · `#3d1e20` | |
| diff tirou · pôs | `#3a1f1d`/`#f6b9ae` · `#1c2f24`/`#b6e3c0` | diffRemovedBg · diffAddedBg |

Letra Geist 13/18 (títulos 600, nomes 500), Geist Mono para código e dados. Cabeçalho 17/24. Raio: caixa 12, tile 13, botão 8, selo 99. Ícone de serviço 30 (raio 7) ou logo 20 num
quadrado 30 `#23252a` (raio 9). Pontos do canvas a cada 20 px. Contraste AA em todo texto. Tudo se usa só com teclado; cada caixa é um botão com nome falado
("Shopify, webhook, connected"). Larguras: lateral 228, agente 340, painel de baixo 229 de corpo. Abaixo de 1240 a lateral vira só ícones; abaixo de 820 (web no celular) as colunas empilham.

## Onde cada coisa fica
`racky/control/views/layout.py` (posições e fios, contas puras) · `views/*.py` (um arquivo por documento) · `racky/control/words.py` (todo texto que chega na tela)
