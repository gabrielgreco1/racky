# Racky — lista de tarefas

Uma lista só. Todo pedido novo entra aqui na hora; quando sai, vai pra "Feito" com o commit.

## A fazer

Em ordem do mais fácil pro mais difícil (pedido 03/11).

| # | Tarefa | Estado |
|---|--------|--------|
| 33 | **Pipelines de dados** (pedido 23/12): o Racky monta e roda pipelines inteiros na AWS, no Google Cloud, na Azure ou só no Mac. App em Swift, página web, comando `racky pipeline`, orquestrador com subagentes que criam conectores, raspadores, filas, funções, limpeza e gatilhos. Plano em `docs/pipelines/PLANO.md`. | em andamento (`gabrielgreco1/pipelines`) |
| 26 | **Landing nova** (pedido 04/11): a atual está fraca. Algo "wow" com identidade própria, misturando referências (nossamentoria.com.br, relem.com.br, onorca.dev, pitombas.com.br) sem copiar; transições ao clicar em abas como a do Orca, mas mostrando a interface do Racky feita em HTML em vez de vídeo; features na cara: cada agente com seu computador, tráfego monitorado, dados, envio direto pro Supabase. Sem botão de baixar por enquanto: lista de espera gravada no storage da Vercel. Pode subir. | em andamento (subagente) |
| 28 | **App mais leve** (pedido 04/11): medir e reduzir o tamanho do app instalado, memória e CPU parados; o ajudante de bancos (Go) só roda quando uma conexão é usada e fecha depois. | a fazer |
| 29 | **Bilhões de linhas sem travar** (pedido 04/11): testar com bancos públicos grandes (Ensembl e UCSC em MySQL, sem senha) e 100 mi de linhas geradas no Postgres local; medir abrir, rolar, pular página, filtrar e ordenar. Trocar OFFSET por keyset nas páginas fundas, prazo e aviso ao ordenar coluna sem índice; o mesmo nos datasets locais (SQLite). | a fazer |
| 30 | **Datasets num arquivo próprio** (decisão de 11/12, depois do lançamento): hoje os datasets moram no `racky.sqlite` junto com projetos, sessões e estado da UI. Com 1,1 GB, o `quick_check` do boot leva 3 a 5 s e cada backup copia o arquivo todo (antes eram 7 diários + 5 pré-migração, até ~13 GB; agora 3 + 3, até ~6,6 GB). Como todo boot e toda saída gravam no banco (`appRunning`), o "pular backup se nada mudou" quase nunca vale. Proposta: datasets em `datasets.sqlite` anexado (`ATTACH`), com backup próprio mais raro (semanal ou só quando um dataset muda) e `quick_check` próprio depois do boot; o banco principal fica em poucos MB, e o backup diário e a conferência dele viram instantâneos. Cuidados: migração que move as tabelas sem cópia dupla no disco, transações que cruzam os dois arquivos, e a recuperação de corrupção por arquivo. | a fazer |
| 31 | **Closures async nos módulos nonsending** (14/12, depois do crash do `LaunchCoordinator`, corrigido na 0.3.1): com `NonisolatedNonsendingByDefault` o Swift 6.3.2 compila errado uma closure `nonisolated(nonsending)` **com lista de captura** (`[weak self]`, `[store]`…) que suspende em qualquer ponto: ela volta sem pular de volta para o ator de quem chamou, e o ator (ou o MainActor) segue rodando fora do executor dele, em corrida com os próprios métodos. Sem lista de captura sai certo. A correção é pôr `@concurrent` no tipo declarado (aí quem pula de volta é o chamador). Fazer em lotes, um módulo por PR; lista e riscos logo abaixo da tabela. | a fazer (em lotes) |
| 32 | **ASan aborta em `VZBalloonPolicyTests`** (14/12): `swappingCountsAsUseSoTheBalloonGivesMemoryBack` (linha 59) dá `stack-buffer-overflow` de 9 bytes num `memcpy` dentro de `_convertToAnyHashable` (o `Optional<UInt64>` do `#expect(...?.swapUsed == 60 * 1024)`), em toda rodada com `--sanitize=address`. Parece falso positivo do toolchain. Depois do crash o `swift test` trava com o helper zumbi. Contornar comparando o valor desembrulhado (ou pular a suíte sob ASan) e reportar ao Swift. | a fazer |
| 8 | **Developer ID**: assinar e notarizar o app pros testers. | a fazer |
| 17 | **Sobras da auditoria de segurança** (31/10): o instalador confia num `.sha256` da mesma release e o app não é notarizado; o daemon só confere o uid em build ad-hoc. Os dois resolvem com o item 8 (assinar com certificado). | junto com o item 8 |
| 21 | **Computers ainda pesados** (pedido 03/11: 7 GB pra 4 computers é muito). Medido: o balão não devolve memória ao Mac depois de um pico (balão encheu 2 GB, o Mac seguiu em 2,3 GB); Chromium aberto ~0,6 GB + ~0,4 GB de cache de arquivos dele; base ~0,4 GB. Caminhos: fazer a devolução funcionar (free page reporting / drop_caches / testar sob pressão), fechar o Chromium parado, reiniciar a VM entre tarefas, um Chromium só com vários perfis, VM headless de 3 → 2 GB. | análise enviada, aguardando escolha |
| 2 | **AWS: próximos passos**: (a) reconciliar o gasto com o Cost Explorer (precisa ativar a tag `racky:owner` como cost allocation tag); (b) adotar computers que seguiram vivos num host remoto ao reabrir o app; (c) imagem pronta (AMI própria) pra o host subir em 1 min em vez de ~3; (d) papel IAM mínimo por CloudFormation em vez da sessão de admin do `aws login`. | a fazer |
| 1 | **Envios fora do pedido** (ideia do tweet): comparar cada request que manda dados (POST/PUT com corpo, upload) com a tarefa do agente. Sinais baratos primeiro: host fora da tarefa e da navegação, corpo com linhas do dataset, corpo com segredo do cofre, volume anormal. Depois um modelo pequeno revisa só as sinalizadas. Na UI: cor "fora do pedido" nas requests, filtro no Traffic, aviso no Inbox se um segredo sair. Bloquear só segredo vazando. | aguardando seu OK pra ordem (antes ou depois da cloud) |
| 18 | **Modelo certo pra cada tarefa** (pedido 01/11, ideia do Santos nas calls de 23/10 e 30/10): o orquestrador continua no modelo forte; cada subagente recebe o modelo pelo tipo de tarefa (planejar, navegar/clicar, ler e extrair, escrever o crawler, ajuste pequeno, QA). Em Settings e no composer, um modo: Economizar / Equilibrado / Melhor resultado / Adaptativo, cada um com uma tabela tarefa → modelo que o dev pode editar. Sem nomes fixos: o app detecta o que o usuário tem (Claude, Codex/GPT, OpenCode com OpenRouter etc.) e só escolhe entre esses; a ordem inicial vem do preço, não de "qual é melhor", e o placar é quem decide. O Racky mede cada run (modelo, custo, tempo, smoke passou, linhas, % de campos válidos, se precisou de takeover) e monta um placar por tarefa × modelo; no adaptativo, um classificador barato escolhe o modelo e o placar sugere mudanças na tabela. Versão de 01/11: (a) base de referências externas (estudos, benchmarks, artigos por modelo e por habilidade, com fonte e data, atualizada de tempos em tempos); (b) o orquestrador dá um veredito curto de cada subagente (ok / faltou X / falhou) numa única chamada de ferramenta, somado aos sinais objetivos do Racky; (c) sem roteador por chamada: uma tabela tarefa → modelo montada a partir da base externa e dos modelos que o usuário tem; o orquestrador diz o tipo da tarefa no `agent_spawn` e o app só consulta a tabela; a tabela é recalculada por conta (sem LLM) conforme o placar cresce; testa outro modelo só de vez em quando e nunca um mais caro; o usuário vê só uma linha discreta no subagente. | proposta enviada, aguardando seu OK |
| 2b | **Racky Cloud gerenciado (lançamento público)**: VMs sempre ligadas na conta do Racky, um pool com vagas livres, cada usuário ganha um computer na hora; isolamento entre clientes por microVM (Firecracker/gVisor) em vez de só Docker; IP de saída por cliente; cobrança por minuto de computer; autoscaling (manter N vagas livres, desligar à noite). | futuro, quando houver usuários pagando |

### Item 31: closures async nos módulos nonsending

Regra (testada com swiftc 6.3.2, `-Onone` e `-O`): o defeito precisa de (1) um tipo de função async declarado num módulo com `NonisolatedNonsendingByDefault` (RackyCore, RackyStore, RackyPlatform, RackyVZ, RackyDocker, RackyProtocol, RackyTerminalCore), (2) uma closure literal com lista de captura e (3) uma suspensão dentro dela. O módulo onde a closure é escrita não importa (as do RackyUI também quebram). Tipos declarados no RackyUI (por exemplo os handlers do `registry.register`) não são afetados. Uma closure sem lista de captura hoje está certa, mas quebra em silêncio se alguém acrescentar `[weak self]`: por isso a correção é no tipo, não nos usos.

Riscos reais (closure com lista de captura que suspende, esperada por um ator ou numa cadeia que vem de um ator):

- RackyCore: `ActivityService.setCwdObserver` (`ActivityService.swift:77`) ← `RackyUI/Shell/AttentionWiring.swift:23` (`[files]` + `MainActor.run`); `JupyterServer.ensure(willStart:)` (`JupyterServer.swift:67`) ← `RackyUI/Data/NotebookController.swift:161` (`[weak self]`); `DatasetBackend(sessionID:)` (`ComputerToolService.swift:40`, esperado pelo ator `ComputerToolService`) ← `ComputerOrchestrator.swift:60` (`[hub, parents]`); `SubagentComputersGate.liveMode` (`ComputerApprovals.swift:315`) ← `ComputerOrchestrator.swift:71` (`[store]`); `ComputerDatabaseWatcher` `computers` e `sessionOf` (`ComputerDatabaseWatcher.swift:75-76`, ator) ← `ComputerOrchestrator.swift:82-83`; `keepAwake` (`ComputerScheduler.swift:51`, esperado pelo ator `VZPod` em `VZPod.swift:494`) ← `ComputerScheduler.swift:423` (`[computer]`).
- RackyVZ: `VZPod(finished:)` (`VZPod.swift:180`, ator) ← `VZPlacement.swift:35` (`[weak self]`); `VZComputerProvisioning.Context` (`VZComputerProvisioning.swift:14`, chamado de dentro do ator `VZRuntime`) ← `VZRuntime.swift:140` (`[self]`); latentes, esperados numa classe e perigosos quando a cadeia vem de um ator: `ContainerizationVM(release:)` (`ContainerizationBackend.swift:179`) ← `:120`, `VZPortBridge(dial:)` (`VZPortBridge.swift:11`) ← `VZPod.swift:430`.
- RackyDocker (latente): `withDeadline` (`DockerTransport.swift:6`) ← `ExecSession.swift:82` (`[self]`); só sem prazo, porque com prazo o corpo roda numa child task.
- Não são risco: `PostgresConnector.withDeadline` (a operação roda num `Task {}`), `LaunchCoordinator` (já `@concurrent` na 0.3.1).

Inventário dos tipos de closure async sem `@concurrent` nesses módulos (nome:linha por arquivo, levantado por script, pode ter algum falso positivo):

- **RackyCore** (138): `ActivityService.swift` childObserver:72, observer:73, cwdObserver:76, observer:77, of:86; `AgentAuthoring.swift` loginEnvironment:169, loginEnvironment:172; `AWSCLI.swift` Runner:24, LoginRunner:26, runner:30, loginRunner:31, runner:42, loginRunner:42; `AWSProvider.swift` publicIP:23, pause:24, publicIP:34, sleep:35; `CloudHostManager.swift` acceptedAUP:27, acceptedAUP:37; `CloudHostSupervisor.swift` tunnel:16, tunnel:17, closePlacements:43, sweepPlacements:44, pause:45, closePlacements:61, sweepPlacements:61, sleep:62; `CloudStack.swift` settings:143, onHostClosed:145, settings:151, onHostClosed:151, regions:215, settings:221, regions:221, acceptedAUP:222; `ComputerHostPool.swift` pause:46, onHostClosed:47, sleep:59, onHostClosed:60; `ComputerDatabaseWatcher.swift` Append:67, computers:75, sessionOf:76, append:77, computers:99, sessionOf:99, append:100, append:185; `ComputerPortForward.swift` Target:9, target:11, target:15, target:52; `DockerComputerBackend.swift` ProxyConfigResolver:6, resolver:61, resolver:64, resolver:68; `ComputerToolService.swift` sessionID:39, sessionID:40; `AppComputerProvisioning.swift` resolver:85, forceDocker:91, removeOldImages:95; `CloudComputerProvisioning.swift` check:22, preflight:26, place:85, place:88; `ComputerApprovals.swift` effectiveProxy:310, effectiveLeftovers:312, liveMode:315, effectiveProxy:320, effectiveLeftovers:321, liveMode:322; `ComputerScheduler.swift` keepAwake:51, teardown:86, teardown:87, capacity:202, runDirectory:203, sessionProxy:207, sessionInfo:209, githubAccess:250, access:251, leftoversPolicy:253, policy:254, capacity:266, runDirectory:267, sessionProxy:269, sessionInfo:270; `DockerComputerProvisioning.swift` resolver:20, resolver:25; `JupyterServer.swift` willStart:67; `DiagnosticsEngine.swift` gh:8, docker:9, image:11, conflicts:12, runtime:14, gh:17, docker:18, image:19, conflicts:20, runtime:21, onUpdate:71, operation:151; `LiveDiagnosticsProbes.swift` choice:16; `GitService.swift` trash:337; `AWSCredentials.swift` Runner:49, runner:52, runner:56, runner:80; `PostgresConnector.swift` body:385, operation:416; `PrefectClient.swift` transport:63, transport:65; `S3Client.swift` Transport:7, credentials:86, transport:87, credentials:92, transport:92; `CLIProber.swift` environment:68, environment:81; `NativeIDCapture.swift` pause:174, pause:180; `ModelDiscovery.swift` environment:108, environment:113; `DiagnosticsExporter.swift` dockerSummary:18, dockerSummary:24; `PTYResizeCoordinator.swift` apply:30, apply:35; `GitChangeWatcher.swift` context:14; `GitStatusRefresher.swift` Update:7, onUpdate:18, onUpdate:25; `RepoCloner.swift` Register:175, register:176, register:179; `SessionReconciler.swift` runIDOfProcess:24; `SessionRemoval.swift` trash:137; `UpdateChecker.swift` UpdateTransport:142, transport:155, transport:162, urlSession:169
- **RackyDocker** (3): `DockerTransport.swift` body:6; `SSHTunnel.swift` pause:57, sleep:69
- **RackyPlatform** (5): `BackgroundAgentHost.swift` pause:67, pause:92; `Perf.swift` body:122; `AppSockServer.swift` Handler:19, handler:163
- **RackyVZ** (23): `ContainerizationBackend.swift` release:179, release:188; `VZComputerProvisioning.swift` Context:14, context:16, resolver:22, resolver:29, context:29, cleanup:89; `VZForceStop.swift` work:11; `VZPlacement.swift` body:105; `VZPod.swift` finished:166, finished:180, keepAwake:375, keepAwake:391; `VZPortBridge.swift` Dial:9, dial:11, dial:18, dial:65; `VZRegistry.swift` stopOwn:90; `VZRuntime.swift` resolver:22, BackendFactory:35, makeBackend:44, backendFactory:52

## Feito (04/11)

| Tarefa | Commit |
|--------|--------|
| **Agentes de verdade** (item 25, a–i): Agents primeiro na barra, seções recolhíveis, página do agente (avatar, tom, instruções, skills, anexos, computador, variáveis mascaradas, sites logados, memória editável), Library por nome com arrastar, criar agente e skill com o Claude ao lado do rascunho, avatar gerado ou foto, memória com `racky memory`, lançamento nos 3 CLIs, sites logados por cookies. Falta: Inbox de login vencido, localStorage dos sites, chat em streaming. | ea18566, 2809be3, 7559255, a8582a3, a3a4368 |
| **Data arrumado** (item 27): conexões primeiro com estado (conectado, desligado, login recusado) checado sozinho, sessões fechadas, filtro, "Reading schemas…" não trava mais. | 4dda0fe |
| **Mais bancos** (item 27): MySQL/MariaDB (testado ao vivo), SQL Server e Oracle (só com testes) por um ajudante em Go de 22 MB, só leitura. | 86af07f |

## Feito (03/11, quarta leva)

| Tarefa | Commit |
|--------|--------|
| **Left on disk melhor** (item 2c): já mostrava os 4 maiores com "Show all", Delete por linha e Delete all; agora o nome da sessão abre a sessão. | este commit |
| **Testar o "Change…" de proxy** (item 6): o egress trocou de proxy ao vivo várias vezes em 03/11 pelos agentes (zyte ↔ direct, fechando túneis abertos); o caminho da UI (backend, saída mostrada e nota "set by the user" no diário) ganhou teste. Falta só ver o clique numa sessão real. | este commit |
| **Scroll liso no terminal** (item 3): no histórico, o trackpad desloca a tela pixel a pixel; o SwiftTerm segue rolando linhas inteiras e o resto vira deslocamento, que volta a zero no fim do gesto. vim/less e programas que pedem o mouse continuam como antes. | este commit |

## Feito (03/11, terceira leva)

| Tarefa | Commit |
|--------|--------|
| **OSC 52 desligado por padrão** (item 17): programas no terminal só trocam a área de transferência se ligar "Let programs copy to the clipboard" em Settings › Terminal. | este commit |
| **PR e diário do subagente** (item 24b): "#N" na linha do subagente abre o PR que ele citou no resumo final; a aba dele mostra o diário inteiro (mais novo em cima, relido a cada 5 s). | este commit |
| **Pasta do projeto ou da sessão sumiu** (item 11): a barra mostra "Folder not found"; o menu do projeto oferece Clone Again (remote salvo) e Locate Folder… (só aceita o mesmo repositório); o da sessão oferece Locate Folder… e, sem Git, Recreate Empty Folder. Remove Project… continua e não apaga nada. | este commit |

## Feito (03/11, segunda leva)

| Tarefa | Commit |
|--------|--------|
| **Barra da esquerda por subagente** (pedido 03/11): uma linha por subagente com o logo da AI, setinha que abre o computador e as tabelas dele, "N finished", "N tables"; aba do subagente com a coluna do que ele entregou. | 37a078e |
| **Subagentes e tabelas voltam ao reabrir o app** (visto 03/11: sessão sem subagentes e "53 tables"). | 8276221 |
| **Full access ignorado depois de reabrir o app** (pedido 03/11): o pedido de computador lê o modo atual da sessão. | ad36f9a |
| **VMs de subagente que já terminou continuavam ligadas** (visto 03/11): o keep 24h desliga a VM e guarda só a pasta; o próximo box_claim religa com a mesma /work. | 37a078e |
| **Fechar a VM mais cedo** (item 2a): resolvido junto: a VM desliga na hora em que o subagente solta o computador. | 37a078e |
| **"Racky is not running" para os agentes**: o app.sock não é mais roubado por testes (RACKY_HOME isolado) e o app religa o socket se ele for trocado. | 676a3c8 |
| **Redesenho da página Computers** (pedido 28/10). | feito antes, só faltava tirar da lista |
| **Merge da branch de trabalho na main** (item 9): cada leva já vai direto para a main. | contínuo |

## Feito (03/11)

| Tarefa | Commit |
|--------|--------|
| **Computers mais leves** (pedido 02/11): navegador, tela e VNC só sobem quando o agente usa (ou a tela ao vivo abre); Chromium com menos processos; swap de 2 GB em arquivo na VM (pico deixa lento, não trava); balão de memória ajustado o tempo todo (a VM só ocupa no Mac o que usa + 512 MB). Teste com 4 computers: pico 8,9 → 6,2 GB no cenário misto, 9,1 → 6,9 GB todos navegando; parado 1,79 GB → 0,40 GB por computer. Runtime runtime-1-e9994cd837e6. | este commit |
| **Seletores do painel direito e VM travada** (pedido 02/11): seletor de computador e menus da aba Data voltaram a abrir; VM sem memória (pytest + Chromium) não fica mais girando: o desligar tem prazo de 30 s e mata só o processo daquela VM. | 393305c |

## Feito (31/10)

| Tarefa | Commit |
|--------|--------|
| **Crash na demo (pedido 31/10)**: o app caiu às 11:09 de 30/10 ao autorizar o `aws login`. Causa: o ProcessRunner vazava os pipes de cada comando que não chegava a rodar (pasta apagada) e o app acumulou ~5 mil descritores até o sistema não conseguir abrir a biblioteca Metal. | histórico novo |
| **Arrastar dataset pro notebook** (pedido 31/10): arrastar um dataset da coluna Data para a aba do notebook põe ele em "Datasets in this notebook"; "Load into notebook" carrega no notebook. | histórico novo |
| **QA forte + segurança** (pedido 31/10): procurar bugs e vulnerabilidades no código todo. | histórico novo |
| **Audit de peso** (pedido 31/10): o que pesa no código, o que não precisa estar no repo, limpeza geral. | histórico novo |
| Testes estáveis: `scripts/test.sh all` (unit em paralelo, integração em série); testes que cobravam UI removida foram ajustados | histórico novo |
| **Repo limpo de nomes** (pedido 31/10): tirar do repo nomes de empresa, nomes pessoais e de projetos pessoais; histórico reescrito num commit só com force push (OK do dono 31/10). | histórico novo |

## Feito (sessão de 27/10)

| Tarefa | Commit |
|--------|--------|
| Limpeza do que o agente deixa no computer (escolha no card + padrão em Settings + "Left on disk") | 34f5c65 |
| Visual próprio v5 (cores, fonte do Mac, sidebar com miniaturas dos computers) | ae82d5b |
| Notebook reabre, aba de notebook com cara de notebook, notebook ao lado do agente | 0ce8260 |
| Scrollbar piscando no painel direito | 0ce8260 |
| Aba Computers no painel direito + mini Burp (Traffic) por computer | 0ce8260, 8fd5a5b, 4bb40af |
| Logos oficiais dos provedores de proxy, ícones por tipo de request | 4bb40af |
| Lag ao redimensionar o painel | c7a2478 |
| Cores como no Data, tiles no lugar da timeline | 7cb8d75 |
| "Talked to" e "Exit" (proxy em uso, custo por proxy, troca ao vivo) | c4f2040 |
| Página Computers volta a rolar com muitos runs em Left on disk | 1265c5e |
| AWS funcionando: Connect AWS (aws login), VM na sua conta, computer rodando nela, VM apagada ao terminar/sair, registro de custo na tela | este commit |
| Landing nova (racky-site.vercel.app): "racky" gigante e os computers dos subagentes entrando num rack com legenda ao rolar; Agents, Take Over, Traffic, Cloud, Install | este commit |
| Pastas de trabalho só em ~/Racky (projects, sessions, worktrees) | este commit |
