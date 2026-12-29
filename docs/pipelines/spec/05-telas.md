# As telas: um desenho pronto, duas janelas

O serviço (`racky/control/`) monta **documentos prontos para desenhar**. O app em Swift e a página web só desenham: não calculam posição, não formatam
número, não decidem texto. Assim as duas telas são sempre iguais e quem testa um documento testou as duas.

Referência visual, aprovada pelo dono: `docs/pipelines/telas/*.png` (Apps, Main, Web, Cloud, Connections). **Nada nelas muda sem ele pedir**, fora a tabela "O que muda de propósito".
**Medida exata:** `docs/pipelines/telas/fonte/*.dc.html` (o `style` de cada elemento e a função `renderVals`). O que não está neste arquivo está lá; se discordam, vale a fonte.
O que não aparece nas imagens (folhas, ajustes, erros) segue o mesmo desenho. Exemplo de cada documento: `runtime/pipelines/fixtures/views/`, feito por
`python3.12 -m fixtures.build_views`. Os testes do Swift, da web e do serviço leem os mesmos arquivos.

## Regras dos documentos
- Texto em inglês, curto, sem travessão no meio. Número, dinheiro, data e hora já formatados (`48,214`, `R$ 249.90`, `06:41:33`).
- `rev` cresce a cada mudança; o cliente troca o documento inteiro e só repinta o que ficou diferente. Não existe remendo.
- Cliente ignora chave que não conhece; `tone` desconhecido = `neutral`; corpo de painel desconhecido mostra "Update Racky to see this."; id `ui.*` desconhecido = o botão não aparece.
- `null` ou ausente = não desenha. Nenhum texto de espera ("loading") fica gravado em documento.
- Dado de fora (nome de linha, corpo de evento, log, fala de agente) é texto puro. Nunca vira HTML, link ou cor.
- Em nome, `fix`, `code`, `logs`, `plan` e `terminal` o serviço escreve por extenso (`\u202e`, tom bad) todo caractere de controle, de direção ou invisível, menos fim de linha e tab.

```
Tone   = neutral | good | warn | bad | info | ai        info = azul, precisa da pessoa. ai = violeta, feito por agente
Mark   = {"logo": "<id em brands.json>"} | {"logo": "@<pipeline>/<conector>"} | {"icon": "clock"} | {"letters": "AE"}      @ = logo salvo na pasta do pipeline; letters = sem logo oficial
Icon   = clock monitor shield plus play pause replay lock check cross pencil mail bolt file table folder terminal gear alert arrow eye webhook
Action = {"id", "label", "style": "primary"|"outline"|"plain"|"danger", "icon"?, "args"?: {}, "ask"?: "texto da confirmação", "off"?: "motivo"}
Path   = [["M",x,y], ["L",x,y], ["Q",cx,cy,x,y], ["C",x1,y1,x2,y2,x,y]]
```
Clicar numa `Action` manda `{"id", "args"}` para `/api/pipelines/<name>/actions` (documento de pipeline), `/api/connections/actions` (ConnectionsDoc) ou `/api/sign-ins/<id>`
(SignInDoc, com `values`). A resposta `{"ok", "say"?, "open"?}`: `say` aparece por 4 s embaixo; `open` é um tópico, e o cliente abre a tela ou folha dele.
As de id `ui.*` são do próprio cliente:

| id | args | faz |
|---|---|---|
| `ui.select` | `{pipeline?, view?, node?, tab?, run?}` | vai até ali; o que faltar fica como está |
| `ui.new` · `ui.add` | · `{kind: "source"\|"step", after: "<nó>"\|null}` | abre NewDoc · AddDoc |
| `ui.open` | `{url}` ou `{topic}` | `https:` no navegador do sistema · uma tela daqui |
| `ui.open_file` | `{path, line}` | arquivo do pipeline no editor: o app e a web pedem ao serviço, e ele ao app |
| `ui.open_web` | | app: abre esta tela no navegador |
| `ui.replay_build` | | toca o BuildDoc por cima do desenho |
| `ui.hold_view` | | para só a animação da faixa ao vivo; de novo, volta |
| `ui.build_connector` | | Library: pergunta em qual pipeline e manda `connector.build` |
| `ui.write` | `{text}` | põe o texto no campo do agente e o foco nele |

## HomeDoc, tópico `home`
```
{"rev", "status": {"text": "1 cloud computer running"} | null, "here": ["orders-sync", "ads-spend"],      here = pipelines ligados neste Mac: fecham junto com o app
 "needs": [{"id", "pipeline": "hotel-prices"|null, "title": "hotel-prices", "text": "Fix ready", "tone": "info", "action": Action, "other": Action|null}],      other = segundo botão: "Go back" num conserto que entrou no ar com o Mac fechado
 "new": Action(ui.new, "New pipeline"),
 "pipelines": [{"name", "text": "7 apps, live", "marks": [Mark x3], "bars": null, "dot": Tone|null, "menu": [Action]}, {"name", "text": "Every day, 06:00", "marks": null, "bars": [{"h": 11, "tone"}, x7]}],
 "agents": [{"id", "mark", "title": "price-watcher"}], "empty": {"title", "text", "action"} | null}
```
`new` aparece em dois lugares: `+` no título "Pipelines" da lateral, visível com o mouse em cima ou com foco (a imagem parada não muda), e o botão cheio da página que abre ao clicar em Pipelines no
menu: o desenho de Connections, uma linha por item de `pipelines`, ou `empty` no centro. Clicar num agente: a página dele no app, `chat/<id>` na web.

## NewDoc (`GET /api/new`), a folha de `ui.new`
`{"title": "New pipeline", "ask": {"placeholder": "Every order from the shop, in one clean table"}, "name": {"label": "Name", "help": "Optional. Racky makes one from what you write."}, "clients": [{"name", "letter", "color"}],
"places": [{"id", "label", "logo", "text": "Signed in"|"Sign in first"|"Works while this Mac is on", "selected", "off"?}], "agents": [{"id", "label", "logo", "selected", "off"?}], "action": Action}`
Ordem: frase (já com foco), nome e cliente (opcionais), lugar em 4 cartões, agente, botão "Create". Esc fecha e guarda o rascunho. `POST /api/pipelines` responde `{"ok": true, "name"}`: o cliente abre
`pipeline/<name>/steps` e `agent/<name>`, que já existem nessa hora.

## PipelineDoc, tópico `pipeline/<name>/<view>`
```
{"rev", "name", "client": {"name": "Acme", "letter": "A", "color": "#5b5fd6"} | null, "mode": "live"|"runs", "place": "aws"|"gcp"|"azure"|"mac",
 "badge": {"text": "7 of 10 connected", "tone": "ai"}, "views": [{"id": "steps", "label": "Steps"}, {"id": "where", "label": "Where it runs"}], "view",
 "places": [{"id", "label", "logo", "selected", "off"?}] | null,          só na vista where: AWS, Google Cloud, Azure, This Mac
 "actions": [Action], "menu": [Action], "strip": Strip, "notice": {"tone", "text", "action"?} | null, "canvas": Canvas, "select": {"node", "tab"}}
```
- `select` é a sugestão de abertura: primeiro um conserto, linhas esperando ou um passo que falhou. Sem nada disso: ao vivo, o primeiro app (aba `arrives`); em `runs`, o primeiro destino (aba `data`); na
  vista `where`, a primeira caixa (aba `plan`). O cliente respeita a escolha da pessoa depois disso. Pipeline que acabou de nascer, sem caixa nenhuma: o painel fica vazio até a primeira.
- `menu`: o nome do pipeline no cabeçalho é um botão (fundo `#23252a` com o mouse em cima) e abre: Pause ou Resume · Stop this run · Versions · Settings · Open in browser · Remove. O clique
  direito na linha da lateral abre o mesmo. O que não existe em lugar nenhum tem "Remove" com `ask`: "Take new-pipeline off the list? It runs nowhere. Its folder stays on this Mac." `pause` leva `ask`: "Pause customer-360? Nothing is lost. What arrives waits until you resume."
- Pausado: `strip.on` false, selo neutral "Paused", botão cheio "Resume" no cabeçalho. Limite do dia: "Daily limit reached", botões "Allow more today" e "Settings".
- `notice` fica entre a faixa e o canvas, uma linha: "12 orders are waiting", com "See them" (painel `held`) · "No answer from AWS since 14:02. The pipeline keeps running there." · neutral "Shopify is not answering. Racky keeps trying, and nothing is lost."

**Strip**
```
{"kind": "live", "on": true, "mark", "title": "Shopify", "text": "Order of R$ 249.90", "count": "1,285 events today", "action": Action(ui.hold_view)}
{"kind": "runs", "label": "Last 30 runs", "bars": [{"h": 13, "tone", "run": 213, "title": "Run 213, fixed by Claude"}], "text": "28 clean, 1 fixed by Claude, 1 waiting", "action"}
{"kind": "where", "options": [{"id": "today"|"claude"|"mine", "label"}], "selected", "text": "Nothing stays on between runs. Under US$ 1 a month."}
```

**Canvas**
```
{"kind": "live"|"steps"|"where", "size": [w, h], "fit": [0.7, 1.25], "dots": true, "titles": [{"x", "y", "mark", "text"}],
 "lanes": [{"id", "y", "h", "mark", "title": "Lambda", "text": "short steps", "empty": {"x", "text": "Empty, costs nothing"} | null, "drop": "function"|"job"|"browser"|null}],
 "nodes": [Node], "wires": [Wire], "pulses": {"<fonte>": {"color", "ms", "path": Path}}, "flow": {"<serviço>": [{"path": Path, "ms": 420, "flash": "<nó>"}]}}
```
O cliente escala o desenho para caber (`k = clamp(min(largura/w, altura/h))`), centraliza e deixa rolar e dar zoom. Faixas (`lanes`) se estendem pela largura toda.
**`where` ao vivo:** uma caixa por JEITO DE CHEGAR ("Webhooks", "APIs and databases", "No API"), não por app, com até 4 logos de 14 px e "+10" na segunda linha; depois os passos. No Mac, `where` tem uma
faixa só, "This Mac", e é por `places` que se muda para uma nuvem. As duas vistas existem sempre, nos quatro lugares.

**Node** (sempre `id, shape, x, y, w, h, state, name`; `name` = o que o leitor de tela fala; `drag`: true = a pessoa pode arrastar)
| shape | O que é | Chaves |
|---|---|---|
| `tile` | um app da tela ao vivo; todos aparecem, em mais filas quando são muitos | `mark, title, label` (nome curto embaixo), `progress` 0..1, `by`: `claude`\|`codex` |
| `card` | caixa com título | `mark, title, text, mono` (text em fonte de código), `text_tone` ausente = neutral, `body`: [Block], `foot`: {text, tone} |
| `service` | duas peças da nuvem numa caixa | `rows`: [{mark, title, text, tone}] ligadas por um risco vertical |
| `ghost` | "Add an app", "Add a step" | `title`, `action` |

`state`: `idle` (a 45 %, na cor dele) · `waiting` · `running` · `ok` · `failed` · `fixing` · `needs_you` · `building` · `new` · `paused`.
| state | ponto | borda | pé |
|---|---|---|---|
| waiting | anel cinza | mais escura | tom 3 |
| running | roda clara | `#8b8f98` | texto normal |
| ok | verde | normal | tom 2 |
| failed | vermelho | vermelha | vermelho claro |
| fixing, building | roda violeta (no tile: anel de progresso violeta + selo do agente) | violeta | violeta claro |
| needs_you | azul (no tile: anel azul + selo "!") | azul | azul claro |
| new | violeta | violeta tracejada na vista where | violeta claro |

Onde o ponto fica: em `steps`, no canto direito do cartão, na altura do título. Em `where`, 8 px, antes da segunda linha, e só em nó com `drag`. Em `live`, nenhum em cartão e serviço com `ok`: o estado
aparece no tile (anel e selo) e, em cartão, só quando não é `ok`.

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
Cores: dim `#3a3d44`, normal `#555962`, strong `#6b6f78`, live `#ecedef`; ponta de seta `#80848d`. Espessura 1,6 em `live`, 1,8 em `steps` e `where`, pulso 3,2. `dots` = `1.6 2.4`, `dash` = `3 5`.
`ports` = bolinha de 7 px nas pontas. `flow` = tracejado andando (`5 6`, 11 px a cada 0,5 s).

**Pulso** (só ao vivo): o tópico `pulse/<name>` manda `{"source", "at", "text", "count", "tone"}` a cada evento que terminou (no máximo 6 por segundo, o resto só conta).
O cliente acende o tile, corre um traço de 15 px pelo `pulses[source].path` em `ms`, acende o serviço, corre os trechos de `flow` e acende cada nó. Atualiza a faixa.
Com "reduzir movimento": só acende. Sem evento, nada se mexe: a tela nunca inventa movimento.

## PanelDoc, tópico `panel/<name>/<view>/<node>/<tab>`
```
{"rev", "node", "mark", "title", "tabs": [{"id", "label"}], "tab", "caption": "hotel_prices, 5 of 1,291 rows" | null, "actions": [Action],
 "newer": {"text": "The plan changed", "action"} | null, "body": Body}
```
| kind | Conteúdo |
|---|---|
| `arrives` | `way`: [{mark, title, text}] · `request`: {method, address, lines: [{text, used}]} · `fields`: {columns: ["Field","Column","Value"], rows: [[t, t, t]]} · `proof`: {icon, text, tone} |
| `live` | `rows`: [{id, mark, title, event, text, at, took, tone, mark_text}] últimos 50, novos em cima · `more` |
| `data` | `columns`: [{id, label, align, mono}] · `rows`: [{key, cells}] · `selected` · `source`: {title: "Where this row came from", items: [{label, marks, text, mono}]} · `more` |
| `code` | `files`: [{path, label}] · `file` · `lines`: [{n, text, op}] · `editable`: false. Com um plano aberto, o que o plano leva: `op` contra o que roda, e `n` de uma linha que sai é o do arquivo de antes |
| `logs` | `lines`: [{at, text, tone}] · `more` |
| `fix` | `why`: o que mudou lá fora e o que foi feito, nas palavras de quem consertou \| null · `warnings`: ["It asks at another address: …"], o que a pessoa precisa ler antes do sim · `tested`: [{text, state}] · `files`: [{mark, file, note: "3 lines changed", lines: [{op: " "\|"-"\|"+", text}]}], TODOS os arquivos diferentes do que está rodando, o principal primeiro · `hosts`: [{host, text}] \| null · `held`: "3 orders are waiting" · `hash` |
| `plan` | `question`: {title: "Where hotels.example runs", options: [{id, mark, title, text, selected}], text} \| null · `does`: create\|code\|remove · `columns: ["Will create","Name","Detail"]` · `rows`: [{mark, kind, name, detail, change: create\|update\|replace\|delete\|keep, state: todo\|doing\|done\|failed, public, keeps, error}] · `warnings`: [texto] · `steps`: [{text, action: `ui.open` com `url` \| null}], o que só a pessoa pode fazer · `accounts`: [{id, label, text, selected, off?}] · `files`: [{path, label}] · `keep_data`: {on, label: "Keep my tables and files"} \| null (só ao apagar) · `cost` · `hash` |
| `terminal` | `lines`: [{who, mark, text, tone}] comandos de verdade, sem segredo |
| `settings` | `groups`: [{title, fields: [{id, label, help, type: text\|number\|choice\|list\|time\|switch\|sign_in, value, options, error}]}] · salvar = `settings.save {node, values}` |
| `held` | `rows`: [{id, mark, title: "Order 5821", text: "total_price is missing", at}] · `more` · ações `release` ("Send them again") e `discard` (com `ask`) |
| `versions` | `rows`: [{version, at, by, why, current, text: "Undoes the fix of Dec 23 to Shopify" \| null, action: rollback \| null}] |
| `build` | `checks`: [{text, state}] · `progress` · `text`: "It goes live when all pass." |
| `empty` | {title, text, action} |

- **Tudo que entra em `hash` está na tela.** Um teste compara os campos do hash com o documento. `fix` e `plan` abertos nunca trocam sozinhos: chega `newer`, e o antigo fica até a pessoa clicar.
- `plan`: create como na imagem; update em tom 2, "will change"; replace e delete com fundo bad e, com `keeps`, "has data, will be deleted"; public = "open to the internet"; keep em tom 3; failed = ponto
  vermelho e a frase do erro. `warnings`: uma linha warn cada, acima da tabela. `steps`: iguais, logo abaixo, com um botão pequeno que abre a página no navegador. Conta e preço ficam em `caption`, à esquerda do botão ("acme-data, us-east-1. Under US$ 1 a month"); clicar na conta abre
  `accounts` (`place.account`). Depois de criado a coluna vira "Created" e o botão vira contorno "Remove from AWS". Remover: coluna "Will delete", botão `danger`, e o que some para sempre. No Mac:
  coluna "Will turn on", botão "Turn on", custo "Free".
- `held`: "Fix with Claude" (`fix.start`) entra entre Discard e "Send them again" quando código resolve e ninguém está consertando.
- Uma caixa pode ter mais de um incidente: a aba aberta por um aviso leva o id dele no nome, `held:<incidente>` ou `fix:<incidente>`. Para o app e a web, `tab` é um texto qualquer que volta
  igual em `tabs[].id`; quando aquele incidente fecha, a aba volta a ser `held` ou `fix` e mostra o próximo. Sem id, mostra o que segura mais.
- Campo que o app parou de mandar (`shape`): nada parou, e a frase diz isso: "Shopify stopped sending total_price. 12 orders were saved without it." Uma linha por app ("3 fields from Shopify
  changed"). Os botões são "It can be empty" (`discard`, com `ask`; `all: true` responde por todos os campos daquela caixa) e "Fix with Claude"; não há "Send them again", porque o conserto
  já manda. Sem nada esperando, a mesma escolha está na aba Fix. Se o campo voltou sozinho, só "Leave them as they are".
- `fix`: `why` vem primeiro, em tom 2, e cada `warnings` é uma linha warn sob "Tested first". Um arquivo = igual à imagem. Mais de um = uma caixa por arquivo, o painel rola. `hosts` = linha warn sob "Tested first": "New address: api.hotels.example"; o botão vira "Approve with new address".
- Corpo do painel: 229 no `live`, 246 em `steps` e `where`; rola por dentro. `mark` e `title` aparecem antes das abas só no `live` (logo 20, nome 600); nos outros são o nome falado do painel.

Abas por nó: fonte ao vivo = What arrives, Live, *(tabela)*, Code, Settings · `runs` = Fix, Data, Code, Logs em toda caixa, e Settings em fonte e destino. Sem conserto pendente, Fix mostra `empty`:
"Nothing to fix. When a run breaks, the change shows up here for you to approve." · passo e conferência ao vivo = Data, Code, Logs · destino ao vivo = Data, Settings, Logs · com conserto pendente, Fix vem
primeiro · conserto que entrou no ar sozinho = Fix por último, com "Live since …" e "Go back", enquanto é ele que roda e por 7 dias · consertando na nuvem, Fix mostra "Being fixed in the cloud" · vista where = Plan, Code, Terminal.

## O que cada clique abre
| Clique | Abre |
|---|---|
| Daily (início) | painel com a aba Settings: hora, dias, fuso, "Next: tomorrow, 06:00" (`settings.save {node: "start"}`) |
| app em construção | painel `build` |
| app que precisa de você | painel `empty`: "LinkedIn Ads needs you once", botão "Sign in to LinkedIn Ads" |
| caixa de serviço | vista where, com aquela peça marcada |
| barra de uma corrida | Logs daquela corrida |
| sugestão do agente | manda o texto como mensagem da pessoa |
| Settings do menu | painel `settings` do pipeline (nó `pipeline`): fuso, eventos por dia, quem conserta e, numa nuvem, "Fix with this Mac closed", o teto em dólares por dia (`08`), inteiro de 0 a 100; 0 espera o Mac |

## AgentDoc, tópico `agent/<name>`
```
{"rev", "agent": {"id": "claude", "title": "Claude Code", "text": "On your Claude plan", "session": "<id>"|null}, "state": {"text": "Building 2 apps", "tone": "ai"},
 "building": [{"node", "mark", "title": "PostgreSQL", "stage": "sign-in", "progress": 0.5, "by": "claude"}],
 "messages": [{"id", "kind": "user"|"step"|"say", "title", "text", "tone", "mark"}],      // o `text` de "say" é o Markdown pequeno do ChatDoc
 "questions": [{"id", "mark", "text": "When is an order late?", "options": ["Not delivered by the promised date", "Not shipped after 2 days"], "answer": null}],
 "needs": [{"id", "mark", "text": "LinkedIn Ads needs you", "action"}],
 "auto_fix": {"on": false, "title": "Apply fixes without asking", "text": "Only when every check passes", "ask": "Claude's code will go live before you see it."} | null,
 "suggestion": {"mark", "text"} | null, "ask": {"placeholder": "Ask for a change", "off": null}}
```
- `user` e `say` vêm da conversa de verdade com o agente (só o pedido da pessoa, nunca o cabeçalho que o serviço pôs); `step` são fatos do serviço e os `racky pipeline note` dos agentes.
- `needs`: até 3 cartões e "2 more". Serve para login, nuvem e agente parado: "Claude is asking something", botão "Answer", que abre a sessão.
- `questions`: texto, opções em botões (a primeira é a do agente, marcada "Claude's choice") e um campo. Responder = `answer {question, text}`. Respondida, vira uma linha.
- Etapas, que são fatos do SERVIÇO: `docs` 0.15 · `sign-in` 0.5 · `code` 0.65 · `sample test` 0.75 · `real test` 1, e a parte está pronta. As prontas ficam na lista, com a barra cheia, até a última terminar. Parada: "Stopped. Ask Claude to continue."

## BuildDoc (`GET /api/pipelines/<name>/build`), para "Watch it being built"
`{"seconds": 14, "frames": [{"t": 1.3, "nodes": {"stripe": {"state", "progress", "by"}}, "message": Message | null, "badge": {...} | null}]}` montado do registro real da
construção, comprimido para 10 a 20 segundos. O cliente toca por cima do desenho atual e volta para ele.

## ConnectionsDoc, tópico `connections`
```
{"rev", "title", "text", "ai": [Card + {"places": ["This Mac", "Your cloud machine"]}], "ai_note", "clouds": [Card], "clouds_text",
 "found": {"mark", "title": ["Found in your", "AWS", "account"], "text", "items": [Card]} | null, "found_note", "databases": [Card], "databases_add": Action, "others": [Card],
 "pages": {"text": "1 page is open in your browser", "action": Action(pages.close)} | null}
Card = {"id", "mark", "title", "text", "mono": bool, "state": {"text": "Signed in", "tone": "good"} | null, "action": Action | null, "note": "Never copied" | null, "selected": bool, "menu": [Action]}
```
Títulos: "AI accounts" · "Your cloud" · "Databases with a host and password" (só quando há) · "Other accounts, one click". Clicar em "Connected" abre `menu`: a conta ("Shopify, as Ana"), com
"Used by customer-360 and hotel-prices" ou "No pipeline uses it yet" na segunda linha; "Add another account" (só num app do Racky: nunca num banco nem no que foi achado na nuvem); "Check again"
numa nuvem ainda não instalada; e "Sign out", com `ask` que lista os pipelines que param. O `off` de um item de menu é a segunda linha dele, em tom 3. Sem nenhum banco, `databases_add` vai para o fim de "Other accounts".

## SignInDoc, tópico `sign-in/<id>`
`{"rev", "id", "mark", "title": "Sign in to Slack", "state": "install"|"app"|"browser"|"code"|"key"|"window"|"checking"|"confirm"|"done"|"failed", "text", "steps": [{"text", "url"}], "url", "code",
"fields": [{"id", "label", "secret", "help"}], "account", "goes_to": {"text": "Goes only to api.stripe.com.", "by": "Connector written by Claude."}, "actions": [Action]}`
- `goes_to` vem do serviço, dos endereços já resolvidos, e aparece sempre antes do botão. Logo de marca só quando os `hosts` são da marca.
- Segredo digitado vai direto para o serviço e dele para o cofre; o campo nunca volta com valor.
- Num servidor MCP que não é o oficial de um app, a folha volta ao estado `app`, sem campos, com o endereço do servidor e o da página de login em `goes_to`, e só abre o navegador depois de Continue.
- `install`: "The AWS tool is not on this Mac yet.", com o link oficial e "Check again". `window`: a pessoa entra no site numa janela do app. `confirm`: "Confirm on this Mac."

## AddDoc (`GET /api/pipelines/<name>/add?kind=&after=&q=`)
`{"title": "Add a step", "items": [{"id", "mark", "title", "text", "action"}], "more": {"text": "All connectors", "action"} | null, "ask": {"text": "Build a connector for \"Acme ERP\"", "action"} | null}`
`source`: os apps, com "webhook", "API", "database", "mailbox" ou "site" embaixo. `step`: primeiro as ideias do agente para aquele ponto ("Price drop alert"), depois destinos já conectados ("BigQuery table",
"Signed in with Google"), depois "Describe it" (`ui.write`), por fim "All connectors". Clicar num item dispara a `action` dele.

## Só na web (no app essas páginas já existem)
Todas: `{"rev", "title", "text", "off": "Open Racky to use this." | null, "empty": {"title", "text", "action"} | null, ...}`.
```
sessions    "rows": [{"id", "mark", "title", "text", "state": {text, tone}}]                                  clicar abre chat/<id>
chat/<id>   ChatDoc, em 06-servico.md
computers   "items": [{"id", "title", "text", "where": "This Mac", "state", "session": id|null, "picture": "<versão>"|null}]      foto em /api/computers/<id>/picture?v=
data        "items": [{"id", "mark", "title", "text"}], "selected", "table": {"caption", "columns", "rows", "more"}               ?id=&after=
library     "items": [{"id", "mark", "title", "text", "kind"}], "yours": [igual], "action"
```
Endereços da página: `/`, `/<pipeline>`, `/<pipeline>/where`, `/connections`, `/sessions`, `/sessions/<id>`, `/computers`, `/data`, `/library`. Todos devolvem o mesmo arquivo, sem chave.

## O que o cliente diz sozinho (igual nos dois)
| Situação | Tela |
|---|---|
| documento ainda não chegou | divisórias e fundo, sem caixas; depois de 0,5 s, "Opening hotel-prices" no centro, tom 3 |
| primeira vez (app) | "Getting pipelines ready, 23 MB" com barra; sem internet, sem espaço, download estragado: "Pipelines did not start", uma frase que diz o que houve e o que fazer ("Racky couldn't reach github.com to get Python. Check the internet connection and try again."), botão "Try again" |
| serviço ligando (app) | "Starting pipelines" |
| serviço não ligou (app) | "Pipelines did not start", a frase do erro, botões "Try again" e, se já há registro, "Open log" |
| serviço caiu | último desenho a 50%, nada se mexe, `notice` warn "Pipelines stopped. Starting again." (web: "Racky stopped answering. Trying again."); tenta em 1, 2, 4, 8 e 15 s |
| web sem sessão ou vencida | página inteira: "Open this page from Racky" e onde fica o botão |

Palavras fixas do cliente, iguais nos dois:
- Navegação: Pipelines, Sessions, Computers, Data, Connections, Library, Needs You, Agents, Being built now, Where it runs, Client, App, Agent, Pipeline, Build, Yours, All connectors.
- Botões: More, "N more", Cancel, Close, Copy, Copied, Search, Send, Stop, Sign in, "Confirm on this Mac.".
- Painel: Live now, Tested first, "New address:", Your answer, "<Agente>'s choice", Nothing changed. Na lista do plano: "will change", "will be created again", "will be deleted", "has data, will be deleted",
  "stays as it is", "open to the internet".
- Busca sem resultado: `Nothing here called "x".`
- Só no leitor de tela: Passed, Failed, Waiting, Now, Done.
Campo `sign_in` de `settings`: o cliente manda `sign_in {node}` com o nó daquele painel.

## Teclado e leitor de tela
Tudo se usa só com teclado; cada caixa é um botão com nome falado ("Shopify, webhook, connected"). No app o VoiceOver fala o nome, o estado e tudo que está escrito nela; os fios não são lidos. Ordem do Tab: lateral, cabeçalho, faixa, canvas (uma parada só), painel, agente. No canvas, as setas vão
para a caixa mais próxima naquela direção, Enter abre o painel, Esc volta ao canvas e depois tira a seleção. Folha prende o foco e Esc fecha. `⌘⏎` (web também `Ctrl+Enter`) manda a mensagem ao agente. Aprovar
nunca tem atalho.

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
| neutral: barra · selo | `#565a64` · `#ecedef` sobre `#2c2e33` | |
| good · texto · fundo | `#3ecf8e` · `#8fe3b4` · `#17301f` | dataValid |
| info · texto · fundo | `#8ab4ff` · `#a9c8ff` · `#1d2a40` | locate |
| ai · texto · fundo | `#a685ff` · `#c9b6ff` · `#2b2342` | aiAccent |
| warn · texto · fundo | `#eab308` · `#f2d38a` · `#332a14` | |
| bad · texto · fundo | `#ff6568` · `#ffb0b1` · `#3d1e20` | |
| diff tirou · pôs | `#3a1f1d`/`#f6b9ae` · `#1c2f24`/`#b6e3c0` | diffRemovedBg · diffAddedBg |

Selecionado: halo de 3 px `#ffffff1f`. Foco: 2 px `#8ab4ff`, 2 px para fora. Mouse em cima: item e botão sem fundo `#23252a`, tile `#26282d`, botão cheio `#ffffff`.
Letra Geist 13/18 (títulos 600, nomes 500), Geist Mono para código e dados. Cabeçalho 17/24. Raio: caixa 12, tile 13, botão 8, selo 99. Ícone de serviço 30 (raio 7) ou logo 20 num
quadrado 30 `#23252a` (raio 9). Pontos do canvas a cada 20 px. Contraste AA em todo texto.
Texto que não cabe: uma linha, corta no fim com "…", nome inteiro ao parar o mouse e no nome falado. Arquivo e endereço cortam no meio. Só fala do agente, aviso e ajuda quebram linha.
Logo: `GET /api/logos/<id>.svg` (público), `/api/logos/@<pipeline>/<conector>.svg` (com chave: diz quais apps o cliente usa). No app, `DSAppLogo`. Id desconhecido desenha o neutro `app`. `tile` (o quadrado
colorido da AWS) só nos 17 ícones da AWS.

## Larguras
- **App** (mínimo 760x480): a lateral é a do Racky (220 a 500, ou escondida) e nunca vira ícones. Abaixo de 1100 de largura a coluna do agente fecha e vira um botão com o logo dele no cabeçalho, com ponto azul se
  ele espera a pessoa; abre por cima do canvas, com 340. O cabeçalho que não cabe numa linha deixa só o logo dos lugares que não estão marcados, depois só a letra do cliente, e só então desce para a segunda linha.
- **Web**: lateral 228, agente 340. Até 1240, inclusive, a lateral vira ícones (58) e a coluna do agente vai a 310; o ícone Pipelines ganha ponto azul quando há `needs`, e clicar abre por cima a lista inteira, com 228.
  Abaixo de 820 empilha: Needs You, cabeçalho, canvas (360 de altura), painel, agente.
- **Os dois**: abaixo de 700 de altura o painel começa fechado, só com as abas, e clicar numa aba o abre por cima do canvas.

## O que muda de propósito nas imagens
Fora desta tabela, exemplo diferente da imagem é erro do exemplo. O dono é avisado dela com fotos na entrega.
| Imagem | Era | Fica | Por quê |
|---|---|---|---|
| Apps | sem Steps / Where it runs | com | é onde se aprova a lista da nuvem |
| Apps | sem Settings | última aba | conta, horário e campos |
| Apps | Computer, Claude Code | Fargate, Browser | no dia a dia roda Python puro, sem gastar IA |
| Apps | Needs You sem o LinkedIn | com ele | a caixa dele pede login, e a lista mostra tudo que espera a pessoa |
| Main, Web | sem Settings | última aba, em fonte e destino | igual à tela Apps: conta, horário e campos |
| Cloud | três nuvens | mais This Mac | é o quarto lugar |
| Cloud | EC2 computer | Fargate browser | não fica máquina ligada |
| Cloud | uma Lambda por passo | o que a conta cria de verdade | a lista tem que ser exata |
| Connections | sem bancos com senha | "Databases with a host and password", quando há | banco fora da nuvem precisa disso |
| Web | localhost:4747 | a porta do dia | porta fixa pode estar ocupada por outro programa |
| todas, no app | moldura da web | a barra e a lateral do Racky de hoje, com Pipelines e Connections no menu | o resto do app continua onde a pessoa conhece |

## No app em Swift
- Letra: a Geist pelo nome, como na imagem aprovada, só nestas telas (o resto do app é SF Pro). `bootstrap.sh --fonts` copia também `GeistMono[wght].ttf`.
- Lateral: Pipelines primeiro no menu, Connections depois de Data; seções na ordem Needs You, Pipelines, Agents, Projects, Sessions. `HomeDoc.status` na barra de status.
- Todo botão de documento passa por uma ação só, `pipelines.do`, com o id e os `args`. Ação e id novos entram em `docs/rebuild/spec/03-screens.md` e saem de `scripts/gen-automation-ids.py`.
- Cor que vem num documento (`client.color`): `DS.Color.fromDocument("#rrggbb")`, em RackyDesignSystem/Tokens. Fora do formato = neutro.
- Um build de Swift por vez na máquina: `mkdir /tmp/racky-swift-build.lock` antes, `rmdir` depois.
- Desenho do canvas: um `Canvas` para fios e pontos, uma vista por caixa, cada caixa com o próprio modelo. Documento novo só repinta a caixa que mudou. 60 quadros por segundo com 35 apps.

## Onde cada coisa fica
`racky/control/views/layout.py` (posições e fios, contas puras) · `views/*.py` (um arquivo por documento) · `racky/control/words.py` (todo texto que chega na tela) · `web/` (página) ·
`Packages/RackyKit/Sources/RackyUI/Pipelines/` (telas) · `RackyCore/Pipelines/` (tipos, cliente, fluxo, serviço)
