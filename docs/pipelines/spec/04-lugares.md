# Os quatro lugares (`racky/places/`)

Cada lugar é um pacote com: `ports.py` (os contratos de `racky/ports.py`), `entry.py` (a porta de entrada que a nuvem chama), `deploy.py` (classe que
cumpre `places/base.Deployer`) e os moldes. `racky/places/package.py` monta o código, igual para todos. Criar e apagar passam por `base.Command`
com `changes=True`, dentro de `with command.allowed(plan, approval):`. Sem o sim da pessoa o comando nem roda, e o sim serve uma vez só.

Dentro da nuvem: `RACKY_PLACE`, `RACKY_PIPELINE`, `RACKY_VERSION` e os nomes dos recursos vêm do ambiente; o pipeline está em `pipeline/` ao lado de
`racky/`. `entry.py` monta `Place` e começa com `engine.start.load(place)`, guardado para a próxima chamada.
Do Mac: `connect(deployment)` monta o MESMO `Place` com o login da pessoa. É assim que as telas leem uma nuvem, sem serviço nosso no meio.

| Contrato | AWS | Google Cloud | Azure | Mac |
|---|---|---|---|---|
| Files | S3 | Cloud Storage | Blob Storage | pasta |
| State | DynamoDB | Firestore | Table Storage | SQLite |
| Queue | SQS + fila morta | Pub/Sub + tópico morto | Storage Queue + poison | SQLite |
| Secrets | Parameter Store (SecureString) | Secret Manager | Key Vault | cofre do Racky |
| Entrada de webhook | Lambda com endereço próprio | Cloud Run | Function | não tem |
| Trabalho | Lambda | Cloud Run | Function | processo preso no sandbox |
| Relógio, a cada minuto | EventBridge Scheduler | Cloud Scheduler | Timer da Function | o serviço local |
| Longo / navegador | Fargate | Cloud Run job | Container Apps job | processo / computador do Racky |
| Tabela do próprio lugar | S3 + Athena | BigQuery | Azure SQL | SQLite |
| Quem cria | CloudFormation (change set) | comandos `gcloud` conferidos um a um | ARM (`what-if`) | o serviço local |

## Para todos
- Cliente HTTP: `racky.http.Client` com `auth` que assina. **Nenhum SDK**: nem na função, nem no Mac.
- Uma função pequena para receber (responde em menos de 1 s, não abre o código do pipeline além de `model`) e uma para trabalhar.
- `State`: um documento é gravado com `put` ou com `add`, nunca com os dois. `add` usa a soma atômica do banco. O dado de `put` é um texto JSON só
  (volta idêntico), com `version` e `expires` em campos próprios; vencido é tratado como inexistente mesmo antes de o banco apagar.
- `Secrets`: documento de até 64 KB nos quatro lugares (cookies de um site passam de 8 KB). Na AWS, acima de 4 KB vai em partes (`<nome>.<marca>.1`, `.2`...) e `<nome>` guarda a lista,
  gravada por último; as partes antigas saem depois. No Google, `put` cria a versão nova e destrói a anterior: versão ativa custa US$ 0,06 por mês, e um login renova 720 vezes por mês.
- Mensagem acima do limite da fila vai para `Files` em `queue/<id>.json` e a fila leva o endereço; `ack` apaga.
- `retry(delay)`: onde a fila não sabe esperar, grava a mensagem de novo com a hora e confirma a antiga, levando `tries`: `deliveries` continua contando. Morrer no meio pode repetir,
  nunca perder. A fila morta do lugar só recebe depois de 20 entregas.
- Relógio: **a cada minuto, nos dois modos e nos quatro lugares**. São 43.200 chamadas curtas por mês: grátis na AWS; no Google 3 relógios grátis, depois US$ 0,10 por mês cada; na Azure
  21.600 dos 100.000 GB-s grátis. Continua sem máquina ligada. No plano a linha segue "Every day at 06:00", com "checked every minute" no detalhe.
- **Pausar nunca fecha o endereço** nem responde erro: quem para é o motor (`meta/paused`). `Deployer.pause` só reduz execuções.
- Freio: teto de execuções da função por dia (`limits.events_per_day`, padrão 20.000 e o plano diz qual), contado pelo motor, que pausa com o motivo "Daily limit reached" e o botão
  "Allow more today". O alarme do lugar só reduz execuções em paralelo; nunca fecha o endereço nem responde 403. Teto de tamanho e de tentativas.
- Rótulos em tudo que cria: `racky-managed=true`, `racky-pipeline=<name>` (no formato que a nuvem aceita).
- Nome de recurso: `racky-<pipeline>-...`, cortado com resumo quando passa do limite. Conta, região e nome entram no plano.
- `requirements.txt` do pipeline: pacotes prontos (wheel) para a plataforma da nuvem, com `uv pip install --only-binary :all: --python-platform ... --target`, em `pipeline/packages/`
  dentro do pacote: a troca de código também os leva. `Deployer.content(pipeline)` devolve o pacote inteiro como roda lá, já com eles: é o que o plano congela e o conserto publica.

## Planejar
- **Planejar não escreve nada na conta**, nem bucket, nem change set. A lista sai do nosso molde comparado com o que existe (`describe-stacks`, `get-template` e iguais).
- Um `Item` por recurso de verdade, em linguagem de gente, e um por CONEXÃO copiada para a nuvem ("Your Slack sign-in, goes only to slack.com") e por endereço aberto para a internet.
  O que muda sem dar para desfazer (`replace`, `delete` com dado dentro) vai também em `warnings`.
- Preço em faixa ("Under US$ 1 a month"), calculado com os números da nota, nunca chute.
- `Plan.hash` cobre tudo que a pessoa viu e tudo que será usado: itens, avisos, molde, `facts`, a conta inteira e o SHA-256 do pacote. Plano igual = `hash` igual: nada de hora ou sorteio
  dentro dele. O serviço congela o pacote e o molde em `plans/<id>/`, e `create` usa só isso.
- `does`: `create` (cria ou atualiza), `code` (só troca o código, sem recurso novo) ou `remove`.

## Criar
1. Pergunta quem está logado e compara conta e região com as do plano. Diferente = `NotApproved`. Confere o SHA-256 do pacote.
2. `save(deployment)` antes e depois de CADA recurso, com `state` e a lista `things`: se o app fechar no meio, a tela mostra "Creation stopped", com "Continue" e "Remove".
3. No fim: `code/<versão>.zip`, `meta/code`, a cópia do registro em `Files` (`racky/deployment.json`), `hook` de cada fonte com webhook e a primeira pergunta de cada fonte.
4. Falhou no meio: desfaz o que dá, e diz exatamente o que ficou.

## Apagar
- `hook` com `on: false` primeiro (60 s). Depois só o que está em `things`, conferindo o rótulo, ou nome e descrição onde não há rótulo (conta de serviço e Scheduler do Google).
- O que tem o nosso rótulo e não está no registro entra no plano de apagar como "Found, made by Racky".
- `remove` devolve o que AINDA está lá, conferido na conta. Lista vazia é a única forma de a tela dizer "Nothing left".
- `running(account)`: pipelines nossos que já existem nesta conta (pelo rótulo e por `racky/deployment.json`), para outro Mac assumir com `racky pipeline adopt <name>`.

## Contêineres
- `job` sem navegador usa `python:3.14-slim` do Docker Hub, nos três. `browser` usa a imagem pública do Playwright na versão fixa. O código vem de `Files`, então trocar código não
  refaz imagem. A imagem do Playwright só existe no plano quando algum nó pede. Roda `python -m racky.places.<lugar>.entry job`.
- O Cloud Run não aceita imagem de `mcr.microsoft.com`: no Google ela passa por um repositório do Artifact Registry do projeto, com linha própria no plano. Preferir o que não precisa de build.
- **Conserto na nuvem** (`limits.repair_usd_per_day` acima de 0; `racky/places/repair.py` e cada nuvem): duas identidades a mais, `@think` e `@judge`, como diz `08-conserto-na-nuvem.md`. Sem teto, nada disso existe na conta. O plano mostra o
  teto por dia e, em `Plan.steps`, o que só a pessoa faz uma vez (aceitar os termos do modelo). Na AWS, guardar as mensagens por 30 dias, que o modelo pede, é uma linha do plano: o Racky liga depois do sim, e fica ligado depois de apagar. Escrito e testado com um modelo de mentira e nuvens de mentira; ainda não rodou numa nuvem de verdade.
  No Google e no Azure o juiz tem internet; na AWS não. O papel do Google é do projeto e fica depois de apagar. No Azure, sem o modelo publicado, nada é criado: o plano diz como publicar, e a pessoa planeja de novo. O motor
  nunca grava em `code/`: quem publica um conserto é o `@think`, que lê `code/` e cria a versão nova (`08`, "Publicar"). Em `crashes`, `where` pode ser `@think` ou `@judge`.

## Particular
- **AWS** (nota `aws.md`): dois moldes, `racky-<nome>-data` (o bucket e a tabela: o que fica quando a pessoa guarda os dados) e `racky-<nome>-app` (o resto). Function URL precisa das DUAS permissões. Falha parcial de lote devolve
  `batchItemFailures`. Segredo é criado pela CLI antes do molde, com arquivo 0600. SigV4 próprio, conferido com os vetores públicos da AWS. O change set nasce DEPOIS do sim: se a lista
  dele não for a aprovada, é apagado junto com o que subiu, e o plano novo volta para a pessoa ("The account changed. Review it again.").
- **Google** (nota `gcp.md`, com mudanças): Pub/Sub entrega por **push** com identidade para o Cloud Run de trabalho. Espera (`delay`) fica em `later/` no State e o relógio devolve. Nunca
  chamar `gcloud beta` nem `alpha`. Sem build quando a API aceitar (`run services replace`); o plano B é `run deploy --source`. Só o banco `(default)` do Firestore tem cota grátis: todos os
  pipelines do projeto usam ele, cada um sob `racky/<pipeline>/`; apagar um pipeline remove só esses documentos, nunca o banco. Ligar a API e criar o banco são linhas do plano.
- **Azure** (nota `azure.md`): molde em JSON já compilado no repositório, com o Bicep de origem ao lado. Um grupo por pipeline. Hora só em UTC.
- **Mac** (nota `local-mode.md`): SQLite com WAL, `synchronous=FULL` e `fullfsync`, um arquivo por pipeline em `$RACKY_HOME/pipelines/<name>/`. Só o serviço
  local escreve. Também tem `Plan`: os horários, cada conexão com seus endereços e cada destino, custo "Free", botão "Turn on". Código de fora roda em `sandbox-exec` com o perfil da nota:
  sem casa da pessoa, sem outro programa, rede só pelo nosso intermediário, que confere os `hosts` do conector e recusa endereço privado, com UMA exceção: exatamente o `host:porta` que a
  PESSOA digitou numa conexão `database` ou `mail`, lido da conexão no cofre (nunca de `connector.json` nem de um comando), e só para o nó daquela conexão. Em desenvolvimento,
  `RACKY_CONTROL_DEV=1` libera `*.localhost`, também com `http://`. Se o teste do sandbox falhar, recusa rodar. Um processo por nó, some depois de 60 s parado.
  Um pedido grava no máximo 8 GB (ou metade do que está livre), e a mensagem de erro e o log que saem dele têm teto. O macOS não deixa fechar três coisas: ele sabe se um caminho
  existe (não o que há dentro), vê o nome do Mac e pode criar memória compartilhada antiga (SysV), que só fala com outro processo que saiba a chave.

## Testes
- `tests/ports_contract.py`: todo lugar passa, com servidor de mentira que confere a assinatura e o formato do pedido, e com o emulador em `tests/live/`.
  Inclui: 10 `retry` seguidos e `deliveries` chega a 11; segredo de 60 KB volta igual.
- Deployer: programa falso no `PATH` que grava os argumentos e devolve JSON gravado. Prova: nada com `changes=True` roda fora de `allowed`; planejar não roda nenhum; o segredo não
  aparece em nenhum argumento; plano igual dá `hash` igual; outra conta logada para tudo; rodar de novo não cria de novo; falhar no meio diz o que ficou, e `remove` limpa isso.
- `entry.py`: eventos com o formato exato da nuvem (Function URL v2, SQS, Scheduler, push do Pub/Sub, gatilhos da Function).
