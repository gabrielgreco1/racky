# O serviço local (`racky/control/`)

Um processo Python, filho do app: `python -I -m racky.control --home <RACKY_HOME>`. O app em Swift, a página web e o comando `racky pipeline` só conversam
com ele. Ele lê a pasta do pipeline, monta os documentos das telas, conversa com a nuvem com o login da pessoa, roda os pipelines do Mac e guarda o que foi criado.
App fechado = serviço fechado: pipeline na nuvem segue sozinho, pipeline do Mac recupera o horário perdido quando o app abre.

## Partida
- O app escreve UMA linha na entrada padrão: `{"app_key": "<32 bytes>", "port": 4747, "version": "0.4.0"}`. Segredo nunca vai em argumento nem em variável de ambiente.
- O serviço abre `127.0.0.1` e `::1` na 4747 (ocupada: a próxima livre até 4756), grava `$RACKY_HOME/pipelines/service.json` (0600) com `{"pid", "port", "agent_token",
  "version"}` e responde uma linha: `{"ready": true, "port": 4747}`. Erro vira `{"ready": false, "error": "..."}`.
- Uma trava de arquivo impede dois serviços na mesma casa. Fechou a entrada padrão = o app morreu: termina em até 5 segundos, sem perder nada.
- Registro em `$RACKY_HOME/pipelines/service.log` (5 MB, dois arquivos), sem corpo de pedido e sem segredo.

## Quem é quem
| Chave | Quem tem | Pode |
|---|---|---|
| `app_key` | só o app, pela entrada padrão | tudo, em nome da pessoa |
| sessão da web | a página aberta pelo app, em `sessionStorage` | tudo que a pessoa pode, inclusive aprovar |
| `agent_token` | qualquer programa da pessoa, em `service.json` | ler, testar, montar plano, propor conserto, rodar o que já foi aprovado. **Nunca** aprovar, criar, apagar, ligar conserto automático, ver segredo |

Isso evita que um agente aprove a si mesmo por engano. Não é muro contra programa malicioso rodando como a própria pessoa: esse já pode tudo na conta dela.
`Approval` só nasce em `control/approvals.py`, de um pedido com `app_key` ou sessão da web, com o `hash` do que a pessoa viu, e vale 30 minutos.

## A porta (`control/gate.py`), conferida em TODO pedido
- `Host` exatamente `localhost:<porta>`, `127.0.0.1:<porta>` ou `[::1]:<porta>`. Outro = 421. É o que barra site que aponta o nome dele para 127.0.0.1.
- `Origin`, quando vem, igual à nossa. `Sec-Fetch-Site` diferente de `same-origin`/`none` = 403. Sem CORS, nunca.
- **Sem cookie.** Chave só em `Authorization: Bearer`. `POST` só com `application/json` e até 2 MB.
- Abertura: o app pede `POST /api/session/code` e abre `http://localhost:4747/#code=<uma vez, 60 s>`. A página troca por sessão em `POST /api/session {"code"}` e tira o código
  do endereço. Sessão vale 12 horas ou até o app fechar; o app lista e encerra.
- Página: `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; font-src 'self'; base-uri 'none';
  form-action 'none'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`.
- Nome de pipeline, nó, arquivo e id só com o formato certo; arquivo só dentro da pasta dele. Erro inesperado = 500 com um código que está no registro, sem detalhe na resposta.

## Pedidos
| Caminho | O que devolve |
|---|---|
| `GET /` e `/assets/...` | a página (`runtime/pipelines/web/`) |
| `GET /api/health` | `{"ok", "version"}` sem chave |
| `GET /api/stream?topic=home&topic=pipeline/x/steps` | linhas JSON: `{"topic", "doc"}` já na entrada e a cada mudança (no máximo 4 por segundo por tópico), `{"topic": "pulse/x", "pulse"}`, `{"ping"}` a cada 15 s |
| `GET /api/<tópico>` | o mesmo documento, uma vez. Painel aceita `?row=&file=&after=` |
| `GET /api/pipelines/<name>/build`, `/add?q=` | BuildDoc, AddDoc |
| `GET /api/logos/<id>.svg?dark=1`, `/api/logos/@<pipeline>/<conector>.svg` | o logo, com `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; sandbox` |
| `POST /api/pipelines` | `{"ask": "texto", "place", "client", "folder"}` → cria a pasta e abre a sessão do agente que constrói |
| `POST /api/pipelines/<name>/actions` | `{"id", "args"}` → `{"ok": true, "say"?, "open"?}` ou `{"error": {"text", "action"?}}` com 4xx |
| `POST /api/connections/actions`, `POST /api/sign-ins/<id>` | entrar, sair, passo do login `{"values"}` |
| `GET /api/sessions`, `/api/chat/<id>?before=`, `POST /api/chat/<id> {"text"}`, `/stop` | a conversa com o agente (abaixo) |
| `GET /api/computers`, `/<id>/picture` · `GET /api/data`, `/<id>` · `GET /api/library` | as outras páginas da web |
| `POST /api/cli` | `{"args", "cwd", "terminal"}` → `{"out", "err", "code"}` |
| `GET /api/bridge`, `POST /api/bridge/<id>`, `POST /api/bridge/push` | só com `app_key` (abaixo) |

## Ações (`control/actions.py`)
| id | args | quem | faz |
|---|---|---|---|
| `run`, `replay {run}`, `resume {run}`, `stop {run}` | | agente, pessoa | corrida nova, com os mesmos arquivos, do nó que falhou, parar |
| `pause`, `unpause` | | agente, pessoa | pausar não perde evento |
| `test_event {node}` | | agente, pessoa | amostra do conector pelo caminho inteiro, marcada `test`, nunca grava na tabela real |
| `release {incident}` | | agente, pessoa | devolve os segurados à fila |
| `place.choose {place}`, `place.step {node, runs}` | | agente (vira "Claude's choice"), pessoa ("Yours") | muda o rascunho, não a nuvem |
| `plan.make` | | agente, pessoa | consulta a conta (só leitura) e guarda o plano com `hash` |
| `plan.approve {plan, hash}`, `plan.discard` | | **pessoa** | cria, atualiza ou apaga exatamente o que estava na tela |
| `remove` | | agente, pessoa | faz o PLANO de apagar; apagar é `plan.approve` |
| `fix.approve {fix, hash}`, `fix.discard`, `auto_fix {on}` | | **pessoa** | troca o código e retoma |
| `rollback {version}` | | **pessoa** | volta o código |
| `move {node, x, y}` | | pessoa | posição da caixa em `view.json` |
| `settings.save {node, values}` | | agente, pessoa | muda `pipeline.json` com commit; vale na nuvem depois do plano ou da troca de código |
| `add {app}`, `connector.build {name}`, `ask {text}` | | pessoa | conversa com o agente do pipeline (abre a sessão se não houver) |
| `sign_in {provider, node}` | | agente (só pede), pessoa | agente cria o aviso "needs you"; quem entra é a pessoa |

## Pasta de trabalho
```
$RACKY_HOME/pipelines/service.json, service.log, service.lock, connections.json (nomes e contas, sem segredo)
$RACKY_HOME/pipelines/<name>/
  link.json          onde está a pasta com o pipeline.json (repositório, ramo, caminho)
  copy/<versão>/     a cópia fixa que roda no Mac. NUNCA roda da pasta de trabalho: ela muda e o worktree pode sumir
  deployment.json    o que foi criado, onde, com que plano; escrito antes e depois de cada passo
  plans/<id>.json    planos e aprovações (quem, quando, hash)
  build.jsonl        recados e etapas dos agentes
  view.json          posição das caixas          choice.json    escolha do Claude e da pessoa de onde cada passo roda
  state.sqlite3, files/                          só no lugar `mac`
```
O nome do pipeline é único na casa. Outra pasta com o mesmo nome: `racky pipeline check` avisa e `racky pipeline use <pasta>` troca o endereço, sem mexer no que roda.

## Trocar o código sem recriar nada
Conserto aprovado, conector novo ou ajuste que não muda recurso: o serviço monta `code/<versão>.zip` (a pasta do pipeline, por `package`), grava em `Files` e escreve
`State meta/code = {"version", "at", "by", "why"}`. O motor confere essa ficha a cada 20 s e antes de cada corrida, baixa, confere o resumo e troca. Volta = escrever a versão
anterior. Igual nos quatro lugares, em segundos, sem CloudFormation nem publicação. Mudou recurso (fonte nova com webhook, horário, `runs`): precisa de plano.
Cada troca é um commit no repositório do pipeline, no ramo em que ele está.

## Onde o serviço lê
- Mac: o `keeper` avisa na hora. Nuvem: `connect(deployment)` e lê o `State` com o login da pessoa: `feed`, `node`, `run`, `incident`, `count`. Com a tela aberta a cada
  2 s; fechada, a cada 60 s; login vencido vira "needs you: sign in to AWS", nunca erro vermelho.
- Nada do Racky fica entre a nuvem da pessoa e o Mac dela.

## Ponte com o app (`control/bridge.py`)
O app se liga (`GET /api/bridge`) e recebe pedidos `{"id", "op", "args"}`; responde em `POST /api/bridge/<id> {"ok", "value"|"error"}`. Prazo 20 s (150 s para `computers.run`).
| op | faz |
|---|---|
| `vault.get/put/delete {name}` | cofre do Racky (Keychain). Valor nunca vai para o registro nem para um documento |
| `session.start {title, folder, prompt, provider, agent}` → `{session}` | sessão nova do Racky com a habilidade de pipelines |
| `chat.list`, `chat.read {session, before}`, `chat.send {session, text}`, `chat.stop`, `chat.screen` | o terminal espelhado |
| `computers.list`, `computers.picture {id}`, `computers.run {zip, argv, seconds}`, `computers.session {id, hosts}` | navegador no Mac; `session` = login feito pela pessoa num computador, direto para o cofre |
| `open {path, line}` ou `{url}` | abre no editor ou no navegador |
E empurra: `POST /api/bridge/push {"topic": "chat/<id>"|"sessions"|"computers"|"status", "doc"}`. Sem app ligado: `chat` e `computers` respondem "Open Racky to use this";
cofre em arquivo 0600 só com `RACKY_CONTROL_DEV=1` (testes).

**ChatDoc** (`chat/<id>`): `{"rev", "id", "title", "mark", "state": {text, tone}, "messages": [{"id", "role": "user"|"assistant"|"tool"|"note", "text", "tool": {"name", "title", "text", "state":
"running"|"ok"|"bad", "out"}|null, "at"}], "older": cursor|null, "asks": {"text", "options": [{"id", "label"}], "where": "Answer in Racky"}|null, "ask": {"placeholder", "off"}}`.
`text` do assistente é Markdown e o cliente aceita só: parágrafo, título, lista, código, negrito, itálico, tabela e link `https` que mostra o endereço. Nunca HTML.

## Login (`control/signin.py`)
Junta `racky/connect/oauth.py` com a tela `SignInDoc`. O navegador do sistema abre a página do app (`open`), a volta cai no `Loopback`, o resultado vai direto para o cofre e
`connections.json` guarda só provedor, conta, escopos e data. Provedor com servidor MCP oficial: um clique, sem app próprio. Provedor que exige app próprio: a folha mostra os
passos de `providers.json`, uma vez só. Nuvens: `aws login`, `gcloud auth login`, `az login` num terminal do Racky; o serviço só pergunta "quem sou eu" ao programa oficial.

## `racky pipeline` (`control/cli.py`)
O comando em Swift é um cano: lê `service.json`, manda `args` para `/api/cli`, imprime e sai com o código. Serviço parado: pede ao app que o ligue, senão diz "Open Racky and try again."
```
racky pipeline new <name> [--live|--runs] [--place aws|gcp|azure|mac] [--client X]      cria a pasta e o pipeline.json
racky pipeline check [<name>]                    modelo, conectores, regras: lista tudo que falta, com a dica
racky pipeline show <name>                       estado, nós, incidentes
racky pipeline connector new|check|try <app>     molde, padrão, e teste com amostra (`--live` usa a conexão de verdade; a chave nunca aparece)
racky pipeline logo <app> --from <url|arquivo>   baixa o logo oficial, confere e guarda com a origem
racky pipeline note "<título>" [--text ..] [--app <nó> --stage docs|sign-in|code|sample-test|real-test]      aparece na tela
racky pipeline connect <provider> [--node ..] [--wait]     pede o login à pessoa
racky pipeline look aws|gcp|azure                o que já existe na conta (só leitura)
racky pipeline place <node> function|job|browser --why ".."
racky pipeline test [<name>]                     roda tudo com amostras, duas vezes, num lugar de memória, e mostra as linhas
racky pipeline plan [<name>]                     o que será criado e quanto custa; diz "Approve it in Racky"
racky pipeline wait plan|fix|sign-in <id>        espera a pessoa
racky pipeline run|replay|pause|unpause|logs|rows|incident <name>
racky pipeline fix try|propose <name>            testa um conserto e manda para aprovação
```
Tudo aceita `--json`. Erro sai em uma frase que diz o que fazer. Código de saída 0, 1 (recusado) ou 2 (comando errado).

## Conserto (`control/fix.py`)
1. Incidente novo (`bug`, `stop`, formato mudou, corrida falhou) → junta as provas: erro, linha do código, 5 exemplos segurados, a última amostra boa, o que mudou nos campos.
2. Com o app aberto: manda para a sessão do pipeline (ou abre uma). Na nuvem, com o app fechado: `racky/repair` (abaixo) se a pessoa ligou.
3. O agente escreve numa cópia. `fix try` roda o arnês: exemplos segurados + amostras + entradas da última corrida boa, no código velho e no novo.
4. Só vira "Fix ready" se: todos os segurados passam, nenhuma linha boa muda, nenhuma conferência sumiu ou afrouxou, `needed` e `key` iguais, `hosts` igual (host novo aparece em
   destaque e nunca é automático), e o corte de linhas fica dentro de 10%.
5. `auto_fix` ligado e tudo do passo 4: aplica sozinho e avisa. Senão espera a pessoa.
**Na nuvem** (`racky/repair`): um laço curto com a API da Claude, dentro do contêiner de `job`: ler arquivo, escrever na pasta do conector, pedir página do app pelos `hosts`, rodar o
arnês, terminar. Modelo pela própria nuvem (Bedrock, Vertex AI, Foundry) com a identidade da função, ou chave da API no cofre. Teto de gasto por dia no plano. Texto vindo do app é
dado, vai marcado como tal e o agente não tem ferramenta que alcance nada além da pasta do conector.

## Arquivos e donos
`gate.py server.py stream.py` · `store.py` · `actions.py approvals.py plans.py` · `watch.py` · `bridge.py chat.py` · `signin.py connections.py` · `fix.py` · `cli.py` · `views/`
Testes: servidor de verdade numa porta livre, com lugar de memória, ponte de mentira e programa de nuvem de mentira. Toda regra da porta tem um teste que tenta furar.
