# Os quatro lugares (`racky/places/`)

Cada lugar é um pacote com: `ports.py` (os contratos de `racky/ports.py`), `entry.py` (a porta de entrada que a nuvem chama), `deploy.py` (classe que
cumpre `places/base.Deployer`) e os moldes. `racky/places/package.py` monta o código, igual para todos. Criar e apagar passam por `base.Command`
com `changes=True` e `base.Approval`: sem o sim da pessoa o comando nem roda.

Dentro da nuvem: `RACKY_PLACE`, `RACKY_PIPELINE`, `RACKY_VERSION` e os nomes dos recursos vêm do ambiente; o pipeline está em `pipeline/` ao lado de
`racky/`. `entry.py` monta `Place`, lê `model.load("pipeline")`, cria `Engine(place, pipeline, InProcess())` e guarda para a próxima chamada.
Do Mac: `connect(deployment)` monta o MESMO `Place` com o login da pessoa. É assim que as telas leem uma nuvem, sem serviço nosso no meio.

| Contrato | AWS | Google Cloud | Azure | Mac |
|---|---|---|---|---|
| Files | S3 | Cloud Storage | Blob Storage | pasta |
| State | DynamoDB | Firestore | Table Storage | SQLite |
| Queue | SQS + fila morta | Pub/Sub + tópico morto | Storage Queue + poison | SQLite |
| Secrets | Parameter Store (SecureString) | Secret Manager | Key Vault | cofre do Racky |
| Entrada de webhook | Lambda com endereço próprio | Cloud Run | Function | não tem |
| Trabalho | Lambda | Cloud Run | Function | processo preso no sandbox |
| Relógio | EventBridge Scheduler | Cloud Scheduler | Timer da Function | o serviço local |
| Longo / navegador | Fargate | Cloud Run job | Container Apps job | processo / computador do Racky |
| Tabela do próprio lugar | S3 + Athena | BigQuery | Azure SQL | SQLite |
| Quem cria | CloudFormation (change set) | comandos `gcloud` conferidos um a um | ARM (`what-if`) | nada a criar |

## Para todos
- Cliente HTTP: `racky.http.Client` com `auth` que assina. **Nenhum SDK**: nem na função, nem no Mac.
- Uma função pequena para receber (responde em menos de 1 s, não abre o código do pipeline além de `model`) e uma para trabalhar.
- `State`: um documento é gravado com `put` ou com `add`, nunca com os dois. `add` usa a soma atômica do banco. O dado de `put` é um texto JSON só
  (volta idêntico), com `version` e `expires` em campos próprios; vencido é tratado como inexistente mesmo antes de o banco apagar.
- Mensagem acima do limite da fila vai para `Files` em `queue/<id>.json` e a fila leva o endereço; `ack` apaga.
- `retry(delay)`: onde a fila não sabe esperar, grava a mensagem de novo com a hora e confirma a antiga. Morrer no meio pode repetir, nunca perder.
- Relógio: `live` a cada minuto; `runs` só no horário, com fuso (nada fica ligado entre corridas). O motor confere o horário de novo.
- Freio: teto de execuções por dia (`limits.events_per_day`, padrão 20.000 e o plano diz qual), teto de tamanho e de tentativas, e o alarme do lugar.
- Rótulos em tudo que cria: `racky-managed=true`, `racky-pipeline=<name>` (no formato que a nuvem aceita). Apagar só o que tem rótulo E está no registro.
- Nome de recurso: `racky-<pipeline>-...`, cortado com resumo quando passa do limite. Conta, região e nome entram no plano.
- Plano: `Item` por recurso de verdade, em linguagem de gente. Preço em faixa ("Under US$ 1 a month"), calculado com os números da nota, nunca chute.
- O contêiner de `job`/`browser` usa a imagem pública do Playwright na versão fixa, baixa o código de `Files`, instala `playwright` da mesma versão e roda
  `python -m racky.places.<lugar>.entry job`. A imagem de Playwright só existe no plano quando algum nó pede.
- `requirements.txt` do pipeline: pacotes prontos (wheel) para a plataforma da nuvem, com `uv pip install --only-binary :all: --python-platform ... --target`.

## Particular
- **AWS** (nota `aws.md`): dois moldes, `base.yaml` (bucket) e `pipeline.yaml`. Function URL precisa das DUAS permissões. Falha parcial de lote devolve
  `batchItemFailures`. Segredo é criado pela CLI antes do molde, com arquivo 0600. SigV4 próprio, conferido com os vetores públicos da AWS.
- **Google** (nota `gcp.md`, com uma mudança): Pub/Sub entrega por **push** com identidade para o Cloud Run de trabalho, não por pull a cada 15 minutos,
  porque o motor já separa trabalho de descarga. Espera (`delay`) fica em `later/` no State e o relógio devolve. Nunca chamar `gcloud beta` nem `alpha`.
  Sem build quando a API aceitar (`run services replace`); o plano B é `run deploy --source`.
- **Azure** (nota `azure.md`): molde em JSON já compilado no repositório, com o Bicep de origem ao lado. Um grupo por pipeline. Hora só em UTC.
- **Mac** (nota `local-mode.md`): SQLite com WAL, `synchronous=FULL` e `fullfsync`, um arquivo por pipeline em `$RACKY_HOME/pipelines/<name>/`. Só o serviço
  local escreve. Código de fora roda em `sandbox-exec` com o perfil da nota: sem casa da pessoa, sem outro programa, rede só pelo nosso intermediário, que
  confere os `hosts` do conector e recusa endereço privado. Se o teste do sandbox falhar, recusa rodar. Um processo por nó, some depois de 60 s parado.

## Testes
- `tests/ports_contract.py`: todo lugar passa, com servidor de mentira que confere a assinatura e o formato do pedido, e com o emulador em `tests/live/`.
- Deployer: programa falso no `PATH` que grava os argumentos e devolve JSON gravado. Prova: nada com `changes=True` roda sem `Approval`; o segredo não
  aparece em nenhum argumento; plano igual dá `hash` igual; rodar de novo não cria de novo; falhar no meio diz o que ficou.
- `entry.py`: eventos com o formato exato da nuvem (Function URL v2, SQS, Scheduler, push do Pub/Sub, gatilhos da Function).
