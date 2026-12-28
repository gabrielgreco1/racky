# Racky pipelines: o plano

**Pronto é isto:** a pessoa escreve uma frase, um orquestrador divide o trabalho entre subagentes, eles criam conectores, limpeza, filas, funções e gatilhos (um e-mail que chega, por
exemplo), e o dado aparece certo no destino. No app, na página web e no terminal. Na AWS, no Google Cloud, na Azure ou só no Mac.

## Onde está (28/12/2026)
**Pronto e provado neste Mac:** contratos, motor, 23 conectores, os quatro lugares contra emuladores e cópias, serviço local, telas em Swift, página web, habilidade e tipos dos agentes, conserto
com o Mac aberto e com o Mac fechado (este só contra os falsos), telas com VoiceOver. A empresa de mentira inteira (loja, caixa de e-mail, site sem API, Postgres) foi do login à tabela.

**Claude Code de verdade, de uma frase:** desenhou, dividiu entre subagentes, testou, pediu o sim e pôs no ar. Tabela certa em 4,6 minutos; planilha nova no dia seguinte; site que mudou de cara consertado
em 7,4 minutos, com o sim da pessoa.

**App empacotado:** abre com o serviço de verdade e mostra esse pipeline; quem está na 0.3.1 troca de versão e volta sem perder nada (`scripts/upgrade-check.sh`).

**Falta, e é nosso:**
- Um site lido dentro de um computador do Racky e dentro da imagem do Playwright numa nuvem: o primeiro pede um download, o segundo uma conta.
- Baixar o Python, Touch ID, notificação e janela de login no app assinado, com a pessoa na frente do Mac.
- Compilar `repair.bicep` com o `bicep` de verdade, e medir a memória da cópia presa num Linux.
- Uma segunda revisão de segurança do conserto na nuvem, feita por quem não o escreveu.

**Falta, e depende do dono:** nenhuma conta de nuvem, loja, caixa de e-mail ou app de verdade foi usada até hoje. A lista está em "O que só o dono pode dar"; o roteiro de cada nuvem, em `runtime/pipelines/tests/live/first_run_*.md`.

## As decisões
| Decisão | Por quê |
|---|---|
| Um pipeline roda inteiro em um lugar: AWS, Google Cloud, Azure ou este Mac | pedido do dono. Uma conta, uma fatura, um lugar para olhar |
| Um motor só, em Python, igual nos quatro lugares | o que passa no teste do Mac é o que roda na nuvem |
| Sem servidor do Racky no meio | o dado vai do app para a nuvem da pessoa. Ela não depende da gente |
| Nada é criado na nuvem sem a pessoa aprovar a lista exata, com preço | agente propõe, pessoa aprova |
| Login de um clique sempre que o app oferece; chave só quando não há outra coisa | "tudo em OAuth" |
| O agente constrói e conserta; no dia a dia roda Python puro | não gasta token à toa e não inventa dado |
| App e web mostram o MESMO desenho, montado pelo serviço local | as duas telas nunca discordam |
| Logo oficial em cada caixa | é assim que se entende a tela de longe |

## As peças
| | Peça | Contrato | Como se prova |
|---|---|---|---|
| 1 | **Motor**: recebe, limpa, junta pessoas, confere, grava, segura erro, repete corrida | `spec/03-motor.md` | 100 eventos com 10 repetidos dão 100 linhas. Matar o processo em cada ponto não muda o resultado |
| 2 | **Conectores**: 23 prontos (Shopify, Stripe, WhatsApp, HubSpot, Slack, GitHub, Notion, Airtable, Google Sheets, Calendar, Gmail, Outlook, IMAP, BigQuery, Postgres, SQLite, S3 e outros) e o padrão para os agentes criarem o resto | `spec/02-conectores.md` | cada um contra uma cópia de mentira do app, com amostra da documentação e a conta da assinatura de verdade |
| 3 | **Quatro lugares**: criar, pausar, atualizar, apagar | `spec/04-lugares.md` | emuladores locais; depois, conta de verdade com aprovação |
| 4 | **Serviço local**: telas, login, aprovação, troca de código, conserto | `spec/06-servico.md` | testes que tentam furar a porta e aprovar sem ser a pessoa |
| 5 | **Telas em Swift** | `spec/05-telas.md`, `telas/*.png` | foto de cada estado ao lado da imagem aprovada; 60 quadros por segundo com 35 apps |
| 6 | **Orquestrador e subagentes** | `spec/07-agentes.md` | um Claude Code novo, só com a habilidade, entrega um pipeline que passa |
| 7 | **Página web** com login OAuth e o Racky chat | `spec/05-telas.md`, `spec/06-servico.md` | tudo que está no app, clicado num navegador de verdade |
| 8 | **Conserto com IA**, no Mac e na nuvem com o Mac fechado | `spec/06-servico.md`, `spec/08-conserto-na-nuvem.md` | o site muda, o conserto sai, e um conserto que pula linha é recusado |

## A ordem
Feitos: 1, 2, 3 e 4 no Mac, com a prova final contra a empresa de mentira (`tests/live/agent_run.py`). O 5 espera as contas, e o 6 com nuvem espera o 5.
1. Contratos (`spec/`) e exemplos de cada tela (`runtime/pipelines/fixtures/`), para todas as peças andarem ao mesmo tempo sem se esperar.
2. Ao mesmo tempo: motor, conectores, quatro lugares, logos.
3. Ao mesmo tempo: serviço local, telas em Swift, página web, habilidade dos agentes.
4. Juntar tudo no Mac e usar de verdade: o app fica perfeito primeiro, depois a web.
5. Conta de nuvem de verdade, uma por vez, com a lista aprovada pelo dono. Cria, manda dado, confere, apaga, confere que não sobrou nada.
6. A prova final: uma frase para o orquestrador e o pipeline no ar.

Cada peça é escrita por um agente e atacada por outro, que não viu o raciocínio do primeiro.

### As peças em Swift
As dez estão escritas, com teste.
| # | Peça | Onde |
|---|---|---|
| 1 | `ServiceProcess`: entrada aberta, primeira linha, fim do erro | RackyPlatform/ProcessRunner/ |
| 2 | Python fixado e cópia do serviço: `AssetDownloader` em RackyPlatform, `python.json`, `build.sh` | RackyPlatform, scripts/ |
| 3 | Tipos dos documentos (desconhecido = neutro), cliente HTTP e fluxo | RackyCore/Pipelines/ |
| 4 | `PipelineServer`: liga, vigia, religa; a ponte | RackyCore/Pipelines/ |
| 5 | `racky pipeline` e `AppSockService.pipelines` | racky/, RackyProtocol/ |
| 6 | Página nativa, com os exemplos de `fixtures/` | RackyUI/Pipelines/ |
| 7 | `openBackgroundSession`, injeção da habilidade e dos tipos, exceção no `SubagentSpawnGuard`, sessão de conserto | RackyUI/Tabs, RackyCore/Launch, RackyProtocol/Hooks |
| 8 | Janela fechada e ⌘Q com pipeline do Mac; avisos do macOS | RackyCore/AppLifecycle, RackyUI/Shell |
| 9 | `computers.start/poll/stop` e a janela de login num site | RackyCore/Computers |
| 10 | Leitor do Codex e `chat.*` | RackyCore/Sessions, RackyUI/Panes |

## A prova final
> "Every order from the shop, the price lists our supplier e-mails me and the carrier's website, in one clean table. Tell me when something is late."

| | Só no Mac | Nuvem |
|---|---|---|
| Gatilho | e-mail com planilha chega numa caixa de teste | o mesmo, mais webhook da loja |
| Conectores | loja (API), e-mail, site da transportadora sem API | os mesmos |
| O que os subagentes criam | conector, raspador, limpeza, junção, conferências, horário | tudo isso, mais fila, funções, horário, papel de acesso e segredo |
| Destino | Postgres local | BigQuery, Athena ou Azure SQL |
| Confere | linhas iguais às esperadas, contadas no banco | o mesmo, e a conta fica limpa depois de apagar |

Durante a prova, de propósito: evento repetido, fora de ordem, valor torto, destino fora do ar por 10 minutos, site que muda de cara, Mac fechado no horário.

## O que só o dono pode dar
Pedido uma vez só, perto do fim, com a lista pronta. Até lá tudo é testado sem conta.
- AWS, Google Cloud e Azure: em qual conta criar o teste, e o sim para cada lista. Custo esperado: menos de US$ 2 por mês em cada uma, apagado no fim.
- Google: um projeto com cobrança ligada (o BigQuery exige para juntar linhas).
- Apps de login: criar o cadastro do Racky na Microsoft e, se quiser um clique para todo mundo, nos outros provedores. Até lá cada pessoa cria o dela uma vez, com o passo a passo na tela.
- Uma loja de teste da Shopify e uma caixa de e-mail só para teste.
- Marcas: qual logo do Codex usar (a nuvem com `>_` ou a flor da OpenAI) e o sim para as 23 marcas que pedem permissão para aparecer num produto.
- LinkedIn Ads: pedir acesso à API de anúncios.
- Conserto com o Mac fechado, só se quiser usar, uma vez por conta de nuvem. Nas três o provedor guarda as mensagens por 30 dias.
  - AWS: uma mensagem ao Claude Opus 5.6 no catálogo do Bedrock. O modo de guarda das mensagens é uma linha do plano, criada com o sim.
  - Google: "Enable" no Model Garden e, na região `global`, o sim para compartilhar os dados com a Anthropic.
  - Azure: publicar `claude-opus-5-6` em ai.azure.com, a opção "Hosted on Anthropic".
- Quem usa Google Workspace: aceitar o AI Tools Addendum antes de 1/2/2027.
- O sim para baixar neste Mac o Python que o Racky usa quando a pessoa não tem um: cpython 3.13.18, 22.986.874 bytes, do python-build-standalone no GitHub.
- O sim para baixar a imagem dos computadores do Racky (592 MB, das nossas releases no GitHub), para um site ser lido dentro de um deles no app empacotado.

## Riscos que estamos olhando
| Risco | O que fazemos |
|---|---|
| Google limita IA lendo dado do Workspace a partir de 1/2/2027 | dois caminhos para Gmail, Calendar e Sheets: a API comum e o servidor oficial do Google |
| Agente aprova o próprio plano | a chave dele não aprova; só o app e a página da pessoa |
| Conserto que "funciona" jogando linha fora | arnês com amostras boas e seguradas; conferência não pode sumir nem afrouxar |
| Página ou erro com ordem escondida para o agente que conserta | ele trabalha numa cópia, sem terminal e sem rede; quem testa e quem aplica é o serviço |
| Endereço novo recebendo credencial | cada conexão só vale para o pipeline, o app e os endereços que a pessoa viu |
| Mac dormindo ou app fechado com pipeline do Mac ligado | o app fica na barra de menus, avisa ao sair e recupera o horário perdido |
| Site malicioso falando com o serviço local | endereço, origem e chave conferidos em todo pedido; sem cookie |
| Código de conector malicioso no Mac | roda preso, sem a casa da pessoa e só fala com os endereços declarados |
| Conta de nuvem com sobra | tudo com rótulo e registro; apagar confere que nada ficou |
| App pesado | cada nó redesenha sozinho; serviço dorme sem tela aberta |
