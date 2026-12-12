# Replay de sessão (fase 1: estudo e desenho)

Pedido do dono (dez/2026): uma linha do tempo do que o agente e cada computador dele fizeram, que dá para percorrer e
compartilhar, por exemplo anexada ao pull request como prova do trabalho. O estudo de concorrentes pôs isso em primeiro lugar
depois do lançamento: o Cursor anexa vídeo, screenshots e logs dos cloud agents ao PR; ProofShot, proofreel, Clipy e Vidmatic
existem só para isso; Browserbase e Kernel tratam replay como padrão. Nenhum junta vídeo do navegador, comandos do shell e
requisições de rede numa linha só, e o Racky já grava as três coisas.

**Decisão do dono (11/12/2026): a gravação é opt-in.** Desligada por padrão; o usuário liga por agente e por sessão (e há um
padrão global em Settings). Nada é capturado antes disso. A linha do tempo de eventos que já existe sem gravação continua
aparecendo para todo mundo.

Protótipo clicável: `docs/design/replay.html` (abrir no navegador; os botões de estado ficam abaixo da janela, ou use `#replay`,
`#stuck`, `#request`, `#takeover`, `#off`, `#live`, `#enable`, `#settings`, `#export`, `#pr`, `#file`). Os dados são inventados:
um agente de QA testando o checkout de uma loja num servidor de desenvolvimento. Como o computador alcança o servidor de
desenvolvimento do Mac (`localhost:5173` no exemplo) fica fora deste desenho.

## 1. Estudo

### 1.1 O que já existe (código lido em `6610e71`)

| Peça | Onde | Serve para o replay |
|---|---|---|
| Pasta do run por computador, fora do alcance do agente | `RunFolder.swift`: `~/Racky/runs/<sessão>/<computador>/{work,logs,transcript}` | lugar natural dos quadros |
| Logs encadeados por hash (`ChainedLog`) | `logs/journal.jsonl`, `commands.jsonl` (+ `commands/`), `help.jsonl`, `messages.jsonl`, `events.jsonl` (lease, modo, proxy), `requests.jsonl` (reqlog do egress), `transcript/agent.jsonl` | todas as raias menos quadros e git |
| Junção pronta | `ComputerToolService+Evidence.swift` `timelineRows` (ferramenta `timeline` do agente e `logs/timeline.md` ao coletar) | a ordem e os campos já existem; falta a tela |
| Miniatura | `browser.py` `frame`: `page.screenshot` JPEG q40-45; `ManagedComputer.thumbnail()`; `ComputersModel` pede no máximo 1 por segundo | é o capturador do replay, sem código novo no convidado |
| Navegador parado | `server.py` `passive_when_off`: `frame` com o Chromium desligado responde do que foi guardado, sem acordar | gravar nunca acorda o navegador |
| Tela | `__main__.py`: Xvfb 1440x900x24 sob demanda; x11vnc só sobe com o viewer aberto | gravar pelo VNC obrigaria o x11vnc ligado a sessão inteira |
| Take Over | `browser.py`: com o lease humano nenhum corpo vai ao reqlog (`WITHHELD`); `events.jsonl` registra "human took over/handed back"; `HandBack` com nota | marcas e nota, sem pixels |
| Redação | egress `reqlog.py` `Redactor` (headers, query, padrões de token, valores secretos configurados, chaves sensíveis em corpos, cartões) antes de gravar; app `SensitiveBody.swift` ao mostrar; `LogRedactor.swift` (tokens, cookies, pasta pessoal vira `~`) em logs e diagnóstico | a exportação reaproveita as três |
| Transcripts | Insights lê os do Claude Code e do Codex (só uso de tokens hoje) | mensagens e chamadas de ferramenta do agente principal e dos subagentes, com horário |
| GitHub | `GitHubService` roda o `gh` do usuário; `PullRequestChipModel` sabe o PR do branch da sessão | ação "comentar no PR #N" |

Fato medido que decide a captura (`research_notes/Reduzir RAM por VM no Racky/measured_ground_truth.md`): o footprint de uma VM
no Mac é marca d'água. Memória que o convidado usa uma vez fica cobrada até a VM parar. Qualquer processo novo no convidado
durante a gravação vira custo permanente daquela sessão.

### 1.2 Medições (11/12/2026, neste Mac)

Sem VM (proibido nesta fase). Chrome 1440x900 headless no Mac (M4, carregado por builds de outros agentes, load 3 a 33), uma
página de checkout, 90 s por modo, laço de 7 checkouts (digitar a 60 ms por caractere, clicar, spinner, rolar, 4 s parado). CPU =
usuário + sistema do Python, do driver do Playwright e de todos os processos do Chrome. Os números do convidado (arm64, 2 vCPU,
GL por software) devem ser piores e precisam ser remedidos na fase 2 (passo 2).

| Modo | CPU, % de um núcleo | Quadros | KB por quadro | Observação |
|---|---|---|---|---|
| sem captura (duas rodadas) | 6,1 e 8,8 | — | — | ruído entre rodadas iguais: ~3 pontos |
| CDP `Page.startScreencast`, JPEG q40 | 20,0 | 1.890 em 93 s (~20/s com atividade) | 39,3 | 2,9 GB por hora em JPEG cru; exige encoder |
| quadros esparsos pela op `frame` (q40), a cada ação e a cada 10 s | 9,5 | 98 (12 distintos: o laço repete) | 38,7 | 17 ms de mediana por captura |
| idem a 720x450 (CDP com `clip.scale` 0,5, q50) | 12,1 | 100 | 15,0 | 45 ms: abre uma sessão CDP por quadro |

Pico de RSS somado: 808 a 924 MB em todos os modos, com 108 MB de diferença entre as duas rodadas sem captura. Diferenças de
RAM abaixo de ~100 MB não aparecem por esse método; o teto de RAM de cada caminho vem do processo extra (abaixo).

Vídeo contínuo a 5 fps (442 quadros, 88 s, montados dos quadros do screencast como faria um `x11grab`), `ffmpeg -threads 2`,
`/usr/bin/time -l`, decodificação descontada (0,35 s, 23 MB):

| Encoder | CPU, % de um núcleo | RSS máximo do processo | Disco por hora |
|---|---|---|---|
| x264 ultrafast, CRF 30 | 1,3 | 81 MB | 49 MB |
| x264 veryfast, CRF 30 | 1,8 | 176 MB | 12 MB |
| VP8 realtime 1 Mb/s (como o `recordVideo` do Playwright) | 2,0 | 101 MB | 88 MB |

O mesmo quadro em WebP q50 (feito no Mac): 19,8 KB a 1440x900 e 6,9 KB a 720x450.

GitHub em dez/2026: pela web, anexos de imagem até 10 MB, vídeo até 10 MB (plano grátis) ou 100 MB (pago), outros arquivos até
25 MB, e `.html` e `.zip` são aceitos ([docs](https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/attaching-files)).
O `gh` 2.99 (1/9/2026) ganhou `--attach` em `gh pr comment`, `gh pr create` e `gh pr edit`, só para PNG, JPEG, GIF, WebP, SVG,
MP4, MOV e WebM, com acesso de push ([changelog](https://github.blog/changelog/2026-09-01-github-cli-media-in-issues-pull-requests-and-comments)).
Não há API pública para anexar HTML. Este Mac tem `gh` 2.88, então a versão antiga é um caso real. O ProofShot contorna com um
branch `proofshot-artifacts` no repositório do usuário ou com o endpoint interno da web.

### 1.3 Os três caminhos de captura

| | Vídeo no convidado (ffmpeg `x11grab`, ou screencast + encoder) | **Quadros esparsos pela op `frame`** | Framebuffer do VNC gravado no Mac |
|---|---|---|---|
| RAM no convidado | +80 a 176 MB de processo encoder, permanente no footprint da VM; o ffmpeg nem está na imagem slim | **nenhum processo novo**; o bitmap transitório é o mesmo da miniatura que já existe | x11vnc ligado a sessão inteira: 10 a 20 MB estimados (estudo, não medido) |
| CPU no convidado | 1,3 a 2 % de um núcleo só no encoder; com screencast +11 a 14 pontos | ~17 ms por quadro; 360 a 1.200 quadros por hora = 0,2 a 0,6 % de um núcleo | x11vnc compara e codifica cada mudança de tela |
| Custo no Mac | nenhum | gravar o JPEG que chega | cliente RFB decodificando sem parar (o viewer atual é noVNC num WKWebView) e encoder |
| Disco por hora | 12 a 88 MB, mesmo com a tela parada | **15 a 50 MB com o navegador em uso, 0 parado** | parecido com o vídeo |
| Privacidade | grava tudo, inclusive o que se digita; precisa pausar no Take Over | grava só em momentos escolhidos; o Racky pinta campos sensíveis antes de salvar | grava cada pixel |
| O que perde | nada | movimento entre ações (animação, spinner) | nada |

**Escolha: quadros esparsos pedidos pelo app à op `frame`, gravados no Mac.** É o único caminho que não muda a RAM do computador,
que é a prioridade do dono, e o único em que a privacidade é o padrão. Para prova de trabalho, a foto de cada passo com a
requisição e o comando ao lado vale mais que um vídeo contínuo: é o que se lê num PR. O vídeo para o PR é montado depois, no Mac,
a partir dos quadros (AVAssetWriter com o encoder de hardware), sem custo para o convidado.

## 2. Decisões de desenho

### 2.1 Opt-in, indicador e desligar

- Três níveis: padrão global (Settings › Replay, **Off**), agente (On, Off ou Default) e sessão (On ou Off). Vale o mais
  específico. Sem escolha em nenhum nível, nada é capturado.
- Onde liga: a aba Replay de uma sessão sem gravação (botão "Turn on recording…"), a página do agente (bloco Computador) e
  Settings › Replay. A primeira vez em qualquer lugar abre a folha de explicação (`#enable`): o que é gravado, o que nunca entra
  num quadro, onde fica e quanto ocupa, quem vê. A escolha é "o resto desta sessão", "toda sessão deste agente" ou "toda sessão".
- Indicador enquanto grava: ponto vermelho ao lado da sessão e do agente na barra lateral (o azul continua sendo só "precisa de
  você") e a pílula `Recording · 12:31 · 4.6 MB` no topo do computador e da aba Replay. A pílula abre: pausar (⇧⌘R), abrir a
  replay, parar nesta sessão, parar e apagar os quadros, Settings (`#live`).
- Apagar: por sessão (pílula, aba Replay, lista em Settings) e tudo de uma vez. Apaga só os quadros; o log de eventos é o do
  computador e segue a limpeza de sempre dos runs.
- **Com a gravação desligada** a aba Replay existe igual, com tudo que vem dos logs: mensagens e ferramentas do agente,
  comandos com saída, requisições, ajuda, Take Over e nota, edições e commits, trechos parados, pular para erros, comentário de
  PR como texto. No lugar do quadro, um aviso com o botão para ligar (`#off`). Sem fotos não há tira de quadros nem clipe.

### 2.2 Quando um quadro é tirado

O app (`ManagedComputer`) pede `frame` ao runtime nestes momentos, só se a gravação vale para a sessão:

1. Depois que uma escrita do agente assenta (`open`, `click`, `type`, `press`, `select`, `scroll`, `back`, `forward`, `reload`,
   `upload`): o pedido sai quando a ferramenta devolve, que já espera o `domcontentloaded` e o `settled()`.
2. Navegação que a página fez sozinha (redirecionamento, `location`), vista como documento novo no reqlog.
3. Pedido de ajuda criado, e 1 s depois do Hand Back.
4. A cada 10 s, só se desde o último quadro o agente agiu ou o reqlog cresceu.
5. Descarte: mesmo SHA-256 do quadro anterior não é gravado (só a marca de tempo vai ao índice). Na medição, 98 pedidos
   viraram 12 arquivos.

Nunca: com o lease humano (`lease != agent`), com o Chromium desligado (o `frame` responde do guardado e o app não grava esse
quadro), com o computador em modo `http`. Se a página de Computers pediu uma miniatura há menos de 1 s, ela é reaproveitada.

### 2.3 O que nunca aparece

- Campos sensíveis: o `frame` ganha `masks: true` e devolve, junto com o JPEG, as caixas de `input[type=password]`, dos
  `autocomplete` `cc-number`, `cc-csc`, `cc-exp`, `one-time-code`, `current-password`, `new-password` e dos inputs cujo `name` ou
  `id` é sensível pela regra que o egress já usa (`_sensitive_key`). O app pinta as caixas (CoreGraphics) antes de gravar; o disco
  nunca tem o original. Se a consulta das caixas falhar, o quadro é descartado.
- Texto digitado: o resultado do `type` diz se o campo era sensível; aí a linha do tempo mostra pontos e o tamanho. Valores do
  cofre de segredos viram `[redacted]` em todo texto do replay, como no reqlog.
- Take Over: nenhum pixel. Fica início, fim, nota do Hand Back, e as requisições sem corpo (como hoje). Não é configurável.
- Só no Mac. Nada sai sem a ação de exportar.

### 2.4 O que entra na linha do tempo (lido na hora de abrir, nada copiado)

| Raia | Fonte | Campos |
|---|---|---|
| Agent | transcript da sessão (Claude Code `~/.claude/projects/*.jsonl`, rollouts do Codex; o formato do OpenCode falta conferir) e dos subagentes; `transcript/agent.jsonl` dos computadores | mensagens, chamadas de ferramenta com nome e argumentos curtos |
| Browser | ferramentas de navegador do agente + `frames.jsonl` | ação, seletor, URL, título, quadro |
| Network | `logs/requests.jsonl` | método, URL redigida, status, tempo, origem (`browser`, `http`), bloqueio, id para o Traffic |
| Shell | `commands.jsonl` do computador; Bash/exec do transcript para o worktree no Mac | linha de comando, saída (arquivo), código de saída, duração |
| Files, git | Edit/Write/apply_patch do transcript; `git log` do worktree entre início e fim da sessão | arquivo, +/−, commit, push |
| You | `help.jsonl`, `events.jsonl` (lease), `HandBack` | pedido de ajuda, espera, Take Over, nota |

Trecho parado (âmbar, `⌘↓`), calculado ao abrir: mesma URL e mesmo hash de quadro depois de 3 ações seguidas; mesmo comando
falhando 3 vezes; 2 min sem saída do agente com uma operação em curso; pedido de ajuda aberto (até ser respondido). Sem
gravação, a regra do quadro usa a URL e o tamanho da resposta.

Visão por computador e por sessão (`Session | qa-1`): a da sessão junta todos os computadores da sessão numa raia Browser por
computador quando há mais de um.

### 2.5 Modelo de dados

Um evento normalizado, montado em memória ao abrir (RackyCore, `ReplayIndex`):

```
ReplayEvent { t: Double (epoch), lane: agent|browser|net|shell|files|you, kind, title, status: ok|error|neutral,
              computer: String?, ref: (file, line | request id | commit) , frame: FrameRef? }
FrameRef    { file: String, w: Int, h: Int, bytes: Int, cause, url, title, masked: Int }
```

`frames.jsonl`, uma linha por quadro gravado (encadeada como os outros logs):

```
{"ts":1765461802.41,"file":"f/000231-9c41e0aa.jpg","cause":"click","op_id":"01JF…","url":"http://localhost:5173/checkout",
 "title":"Checkout · Larder","w":1440,"h":900,"bytes":39811,"masked":2,"sha256":"9c41e0aa…","same_as_prev":0}
```

`replay.json` do run: intervalos em que a gravação esteve ligada (`[{from, to, by: "agent"|"session"|"default"}]`), pausas, tamanho,
versão do formato. O ajuste por agente mora no arquivo do agente em `~/Racky/agents`; o da sessão, no registro da sessão; o
global, nas preferências do app.

### 2.6 Onde fica no disco

```
~/Racky/runs/<sessão>/<computador>/logs/replay/
  replay.json
  frames.jsonl
  f/000231-9c41e0aa.jpg        JPEG como veio do runtime (pintado e regravado só se houve máscara)
~/Racky/replays/               exportações (HTML, MP4, tira), escolha do usuário na folha
```

`logs/` não é montado no computador, então o agente não lê nem apaga os quadros. A varredura de `RunLeftovers` ganha a regra de
retenção do replay: 14 dias, 500 MB por sessão (acima disso saem primeiro os quadros de intervalo, depois os mais antigos), 5 GB
no total.

### 2.7 A tela (protótipo `#replay`)

Aba Replay na sessão, ao lado de Changes e dos computadores. Quadro do navegador a 720x450 com a barra de URL do momento e o
anel do clique (o app sabe a coordenada ou a caixa do seletor). Abaixo, o detalhe do evento escolhido (requisição com
"Open in Traffic" e "Copy as cURL", saída do comando, diff). À direita, inspetor do momento (causa, seletor, máscaras, o que o
agente disse antes) e a lista de eventos sincronizada, com filtro e "Errors". Embaixo, a barra de tempo com uma raia por fonte,
faixas âmbar (parado) e azul (você), seleção de trecho, play, 1×/4×/16×, "Skip waits" (pula esperas maiores que 10 s) e atalhos
(`←→` evento, `space`, `⌘↓` parado, `E` próximo erro, `⌘E` exportar). Escolher um evento de outra raia mantém o último quadro
anterior a ele.

### 2.8 Exportar e compartilhar

- **HTML**: um arquivo só, com os quadros em base64, os eventos em JSON e o visualizador (a mesma tela, sem a barra do app,
  `#file`), sem nada carregado da rede. Abre offline. ~2 MB para uma sessão de 10 minutos; uma hora com 1.000 quadros dá ~50 MB,
  então acima de 25 MB a folha oferece manter só quadros de ação (ou 720x450).
- **Vídeo**: MP4 H.264 feito no Mac, cada quadro por 1,5 s, esperas cortadas. GIF fica de fora: o GitHub mostra MP4 no
  comentário e um GIF do mesmo trecho é várias vezes maior.
- **Comentário no PR da sessão**: corpo em Markdown (resumo de duas frases, tira de 8 quadros escolhidos por evento, clipe,
  tabela de passos, linha do tempo e erros em `<details>`), postado com
  `gh pr comment <n> --body-file comment.md --attach strip.webp --attach clip.mp4`. Com `gh` abaixo de 2.99 o comentário vai só com
  texto e os arquivos ficam salvos para arrastar. O HTML não pode ir pelo `gh`: a folha diz para arrastá-lo ao comentário (a web
  aceita até 25 MB). Empurrar arquivos para um branch do repositório do usuário, como o ProofShot, não entra sem uma escolha
  explícita, e não na primeira versão.
- **O que sai redigido**: tudo que o reqlog e o `LogRedactor` já redigem; valores do cofre; texto de campos sensíveis; pasta
  pessoal como `~`; corpos de requisição e resposta e saída de comandos ficam fora por padrão (a saída pode ser incluída no
  HTML, nunca no PR). A folha lista cada redação ("Review 18 redactions"); dá para acrescentar, não para desfazer.

### 2.9 Metas de desempenho e disco (a fase 2 tem que cumprir)

| Meta | Valor |
|---|---|
| Processos novos no computador | 0 |
| Footprint da VM depois de 1 h gravando, contra a mesma hora sem gravar | até +5 MB |
| Captura no convidado, mediana | até 40 ms por quadro (17 ms medidos no Mac) |
| Disco | 15 a 50 MB por hora de navegador em uso, 0 parado; 500 MB por sessão, 5 GB no total, 14 dias |
| Abrir a replay de 1 h (1.500 quadros, 5.000 requisições, 300 mensagens) | até 300 ms até o primeiro quadro |
| Memória do app com essa replay aberta | até 60 MB (índice em memória, quadros decodificados sob demanda, cache de 30) |
| Arrastar a barra | quadro novo em até 16 ms com o JPEG em cache, 50 ms fora dele |
| Exportar HTML de 10 min | até 2 s; MP4 de 30 s, até 3 s |

### 2.10 Fora da primeira versão

Vídeo contínuo (só se aparecer pedido real; o caminho seria um screencast curto ligado à mão num trecho), link de
compartilhamento hospedado (precisa de servidor; nada de Supabase), push para branch do repositório, postar sozinho ao abrir o
PR, ferramenta para o agente marcar "passou/falhou" na linha do tempo, WebP no disco.

## 3. Plano da fase 2

Cada passo entra sozinho e é útil sem o seguinte. Tamanhos contam código de produção + testes.

### Passo 1: linha do tempo sem quadros, para todos (~1.400 + 600 de teste; 3 a 4 dias)
`ReplayIndex` em RackyCore lendo os logs do run, o transcript e o `git log`, com a regra de trechos parados; aba Replay com raias,
lista, inspetor, detalhe, atalhos, "Open in Traffic". Não captura nada, então não depende do opt-in. Testes: junção e ordem
com logs de exemplo, regras de parado, desempenho com 5.000 requisições.

### Passo 2: gravação opt-in com quadros (~1.600 + 800 de teste, mais ~120 de Python; 4 a 5 dias)
Ajustes global/agente/sessão, folha da primeira vez, ponto e pílula, pausar e apagar; `FrameRecorder` no `ManagedComputer` (os
gatilhos da 2.2, descarte por hash, `frames.jsonl`); `masks` no `frame` do runtime (testes em `runtime/computer/tests`); pintura das
máscaras; retenção no `RunLeftovers`; quadro na tela. Medir numa VM real: tempo de captura, footprint antes e depois de 1 h.

### Passo 3: exportar HTML, MP4 e tira (~1.100 + 500 de teste; 3 dias)
`ReplayExporter` com a passada de redação (reqlog, `LogRedactor`, cofre, campos sensíveis), folha de exportar com revisão das
redações, visualizador embutido no HTML, AVAssetWriter para o MP4.

### Passo 4: comentário no PR (~500 + 300 de teste; 1 a 2 dias)
Versão e login do `gh`, Markdown do comentário, `--attach`, plano B para `gh` antigo, botão no chip do PR.

## 4. O que mostrar ao dono primeiro

A primeira versão realista são os passos 1 a 3: a linha do tempo sem gravação para todo mundo (já dá "onde travou" e o
comentário de PR em texto), os quadros opt-in e o HTML exportado. O passo 4 vem logo depois. Vídeo contínuo, links hospedados e
automação de PR ficam para quando houver uso medido.
