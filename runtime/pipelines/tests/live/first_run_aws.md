# Primeira vez numa conta AWS de verdade

Quem faz é uma pessoa. Nenhum agente escreve o "yes": ele vale para a lista que está na tela, e quem lê a lista é você.

Leva umas duas horas, quase tudo espera, e custa menos de US$ 1 se você apagar no mesmo dia. Use uma conta de teste, nunca a de produção da empresa.
O programa daqui é o código do app sem o app (`tests/fakes/aws/first_run.py`), e o mesmo caminho já passa na AWS de mentira
(`tests/test_aws_first_run.py`). O que só esta conta prova está na tabela do fim.

## 0. Antes

- `aws --version` diz 2.32 ou mais. Python 3.12. Para o passo 11, `uv`.
- Um login que pode criar papéis do IAM (`AdministratorAccess` numa conta de teste).
- Na pasta do repositório, no terminal do Mac:

```
cd runtime/pipelines
setopt interactivecomments
first-run() { python3.12 -m tests.fakes.aws.first_run "$@"; }
export AWS_PROFILE=racky-test AWS_REGION=us-east-1 AWS_PAGER=
P=racky-test
F=~/racky-first-run
B=racky-first-run-files-$RANDOM
```

`P` é o perfil da AWS. `F` é uma pasta nova, que guarda um segredo e o que foi criado. `B` é o SEU bucket, onde as linhas vão aparecer. Se fechar o
terminal, repita o bloco, com o nome do bucket que você já criou no lugar do sorteio.

## 1. Entrar

```
aws login --profile racky-test
first-run accounts
```

Aparece `racky-test: account <12 números>, as <você>`. Um perfil com o login vencido diz `Sign in again`, e tudo bem.

## 2. O que já existe

```
first-run found --profile $P
```

A lista tem os bancos Postgres (RDS e Aurora), os buckets, o Redshift e as filas que você vê no console, e nada com nome `racky-`.

## 3. A lista, sem criar nada

```
aws s3api create-bucket --bucket $B
first-run new $F --bucket $B
first-run plan $F --profile $P
aws cloudformation describe-stacks --query "Stacks[?starts_with(StackName, 'racky-')].StackName"
```

- Uma linha por coisa, todas `create`. Só a linha `Public address` diz `(public)`.
- A linha do login diz para onde ele vai: `only checks what arrives and goes nowhere`.
- O preço diz `US$ 2 to 4 a month`.
- Dois avisos falam do seu bucket: o pipeline vai ler e gravar só o que começa com `orders-file/` e com `rates-file/`.
- Numa conta do plano grátis, um aviso diz o dia em que a AWS a fecha. Numa conta nova, outro diz que ela roda poucas funções ao mesmo tempo.
- O último comando responde `[]`: planejar não criou nada.

## 4. Dizer não

```
first-run create $F --profile $P
```

Responda qualquer coisa menos `yes`. Aparece `Nothing changed.`, e o comando das pilhas ainda responde `[]`.

## 5. Criar

Repita o comando do passo 4 e responda `yes`. Leva de 3 a 6 minutos. A última linha é `Done in ... seconds.` e a anterior, `Checking that it answers`:
nessa hora a própria função leu a tabela, o bucket, a fila e o segredo com o papel dela, e o endereço público respondeu com o nosso código.

Se parar no meio, a mensagem diz o que ficou na conta. O mesmo comando continua dali, e o passo 14 apaga. Vale tentar de propósito: feche o terminal
no meio da criação, abra de novo, repita o bloco do passo 0 e rode o mesmo comando. `$F/made.json` diz o que existe a cada momento.

## 6. O endereço público

```
first-run send $F 1            # 200. "The address is not ready yet": espere um minuto, é o pipeline que o cria
first-run send $F 1            # 200, e não vira outra linha: a loja repete quando duvida
first-run send $F 2 --wrong    # 401: o segredo está errado
first-run send $F 3 --large    # 200: passa de 900 KB, então vai por um arquivo
first-run look $F
aws s3 cp s3://$B/orders-file/$(date -u +%F).csv -
```

Em até dois minutos `look` mostra `orders-file: 2 rows` e a fila com `0 waiting, 0 working, 0 given up`, e o arquivo tem os pedidos 1 e 3.
Um `403` no lugar de `200` quer dizer que falta uma das duas permissões do endereço.

## 7. O relógio

```
first-run look $F              # rates-file: 2 rows
aws s3 cp s3://$B/rates-file/$(date -u +%F).csv -
```

Sem ninguém pedir nada, um ou dois minutos depois da criação o arquivo tem o câmbio do dia, em BRL e EUR: a primeira pergunta não espera o horário.

## 8. Pausar

```
first-run pause $F
first-run send $F 4            # 200: pausado, ele continua recebendo
first-run look $F              # Paused: person
first-run resume $F
```

O pedido 4 aparece no arquivo um ou dois minutos depois do `resume`, nunca antes.

## 9. Quebrar e consertar

O passo `clean` que está no ar mata o programa quando a observação é `break`, como faz a falta de memória.

```
first-run send $F 5 --note break
first-run look $F              # em um minuto: Crash at ... in work
```

Espere uns 12 minutos. A cada três e meio a AWS entrega o pedido 5 de novo e a função morre outra vez. Na quarta o motor o separa sem abrir, e `look`
mostra `Incident, open: Orders sent something that stops the program.` A partir daí os outros passam:

```
first-run send $F 6            # chega ao arquivo em um ou dois minutos
first-run new $F --bucket $B --step works
first-run create $F --profile $P
first-run release $F
first-run look $F              # em dois minutos: Incident, closed
```

- A lista do `create` tem uma linha só, `Code`: nenhum recurso muda. Responda `yes`. Ele termina em segundos.
- O pedido 5 chega ao arquivo com a observação `BREAK`: o passo consertado escreve em maiúsculas. Nada se perdeu.

## 10. O freio

```
M=$(aws lambda list-event-source-mappings --function-name racky-first-run-work --query "EventSourceMappings[0].UUID" --output text)
aws cloudwatch set-alarm-state --alarm-name racky-first-run-money --state-value ALARM --state-reason "first run"
aws lambda get-event-source-mapping --uuid $M --query ScalingConfig     # em um minuto: 2 no lugar de 10
first-run send $F 7                                                     # 200, e o pedido chega ao arquivo
aws lambda invoke --function-name racky-first-run-brake --cli-binary-format raw-in-base64-out --payload '{"racky":"arm"}' /dev/null
aws lambda get-event-source-mapping --uuid $M --query ScalingConfig     # 10 de novo
```

O alarme de gasto só diminui quantos lotes trabalham ao mesmo tempo: o endereço não fecha e a fila não para. Uma vez por dia o próprio pipeline faz o
que o penúltimo comando fez. Numa conta nova, o número de sempre é 4.

## 11. Pacotes de fora

```
first-run new $F --bucket $B --step packages
first-run create $F --profile $P
first-run send $F 8 --note packed
```

Desta vez a função também muda, porque passa a ter 1 GB, e o código tem vários MB. O pedido 8 chega ao arquivo com `Packed`: o pacote, que tem código nativo, abriu na função.

## 12. Contêiner e navegador

```
first-run new $F --bucket $B --step works --shape long
first-run create $F --profile $P
first-run look $F
aws s3 cp s3://$B/long-file/$(date -u +%F).jsonl -
aws ecs list-tasks --cluster racky-first-run-jobs
```

- A lista ganha a rede e as duas tarefas, e o preço passa para `US$ 19 to 20 a month`: ele conta as duas ligadas a cada meia hora.
- Em até 10 minutos o arquivo tem três linhas: BRL, EUR e `Example Domain`, que o navegador leu.
- A última lista mostra as tarefas enquanto rodam, e fica vazia quando acabam.
- Numa conta que nunca usou o ECS a criação pode falhar por falta do papel dele. Crie-o uma vez, com o comando abaixo, e repita o `create`:

```
aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com
```

## 13. Um horário marcado, noutro pipeline

Troque `14:30` por uma hora daqui a uns dez minutos, no fuso de São Paulo.

```
first-run new $F-daily --bucket $B --shape daily --at 14:30 --zone America/Sao_Paulo
first-run create $F-daily --profile $P
first-run look $F-daily
```

Nesta lista não há nada público. Um ou dois minutos depois da hora marcada, `look` mostra `Run 1: done, rates done, right done, rates-file done`.

## 14. Apagar

```
first-run remove $F
first-run create $F --profile $P
first-run remove $F --data
first-run remove $F-daily --data
aws s3 rb s3://$B --force
```

- O primeiro guarda os dados: S3 e DynamoDB dizem `keep`. O `create` aproveita os dois, com outro endereço para os avisos.
- Os outros dois apagam tudo. Cada um termina com `Removed.` Se algo não sair, a linha `Still there` diz o quê e por quê, e o mesmo comando tenta de novo.
- O último comando apaga o SEU bucket.

## 15. Conferir que não ficou nada

```
aws cloudformation describe-stacks --query "Stacks[?starts_with(StackName, 'racky-')].StackName"
aws ssm describe-parameters --parameter-filters Key=Name,Option=BeginsWith,Values=/racky/first-run --query "Parameters[].Name"
aws logs describe-log-groups --log-group-name-prefix /racky/first-run --query "logGroups[].logGroupName"
aws resourcegroupstaggingapi get-resources --tag-filters Key=racky-pipeline,Values=first-run,first-run-daily --query "ResourceTagMappingList[].ResourceARN"
```

Os quatro respondem `[]`. O último pode mostrar por mais um dia as definições de tarefa do ECS, inativas e sem custo. Se o papel do ECS do passo 12 não
existia, ele fica: é da conta, não do pipeline, e é grátis.

No dia seguinte, no Cost Explorer, o total fica abaixo de US$ 1.

## Se der para deixar um dia no ar

Antes do passo 14, deixe o pipeline rodando até o dia seguinte. Uma vez por dia o alarme volta ao começo, e isso também roda na função do freio. O
primeiro comando tem que responder 1 ou mais, e o segundo, 0:

```
aws cloudwatch get-metric-statistics --namespace AWS/Lambda --metric-name Invocations --dimensions Name=FunctionName,Value=racky-first-run-brake --statistics Sum --period 86400 --start-time $(date -u -v-1d +%FT%TZ) --end-time $(date -u +%FT%TZ) --query "Datapoints[].Sum"
aws cloudwatch get-metric-statistics --namespace AWS/Lambda --metric-name Errors --dimensions Name=FunctionName,Value=racky-first-run-brake --statistics Sum --period 86400 --start-time $(date -u -v-1d +%FT%TZ) --end-time $(date -u +%FT%TZ) --query "Datapoints[].Sum"
```

## Apagar à mão, se o Racky não conseguir

Nesta ordem, para `N=first-run` e depois para `N=first-run-daily`. As duas primeiras linhas só valem para quem fez o passo 12: a segunda, uma vez para
cada tarefa da lista.

```
N=first-run
aws ecs list-tasks --cluster racky-$N-jobs
aws ecs stop-task --cluster racky-$N-jobs --task TASK
aws cloudformation delete-stack --stack-name racky-$N-app
aws cloudformation wait stack-delete-complete --stack-name racky-$N-app
aws ssm delete-parameters --names /racky/$N/first-run-webhook /racky/$N/webhook-orders
OLD=$(aws cloudformation describe-stack-resource --stack-name racky-$N-data --logical-resource-id Files --query StackResourceDetail.PhysicalResourceId --output text)
aws s3 rm s3://$OLD --recursive
aws cloudformation delete-stack --stack-name racky-$N-data
```

Uma pilha vazia em `REVIEW_IN_PROGRESS`, que sobra se o Mac desligar no meio da criação, sai com o mesmo `delete-stack` e não custa nada.

## O que só esta conta prova

| O quê | Passo |
|---|---|
| A lista de coisas da conta é a que você vê no console | 2 |
| As permissões de cada papel bastam, e uma permissão nova passa a valer dentro dos dois minutos que esperamos | 5 a 13 |
| O endereço público abre com as duas permissões | 6 |
| O papel do pipeline grava no seu bucket sem chave | 6 |
| O Scheduler chama a função a cada minuto | 7, 13 |
| Uma função morta não perde o que segurava, e o registro dela sai como esperamos | 9 |
| O alarme do CloudWatch chama a função do freio, e ela muda quantos lotes trabalham | 10 |
| A AWS aceita as duas listas de mudança antes de o bucket e o código existirem | 5 |
| Os pacotes para ARM abrem na função | 11 |
| As imagens públicas ligam no Fargate, a tarefa pega o código no S3 e o Chromium abre | 12 |
| Apagar não deixa nada | 14, 15 |
