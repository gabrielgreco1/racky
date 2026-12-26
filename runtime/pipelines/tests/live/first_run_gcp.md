# Primeira vez num projeto de verdade do Google Cloud

Quem faz é uma pessoa. Nenhum agente escreve o "yes": ele vale para a lista que está na tela, e quem lê a lista é você.

Leva umas duas horas e meia, quase tudo espera, e custa menos de US$ 1 se você apagar no mesmo dia. Use um projeto novo, só para isto: o banco
`(default)` do Firestore que nasce nele é grátis, mas nunca muda de região. O programa daqui é o código do app sem o app
(`tests/fakes/gcp/first_run.py`), e o mesmo caminho já passa no Google de mentira (`tests/test_gcp_first_run.py`). O que só este projeto prova está
na tabela do fim.

## 0. Antes

- `gcloud version` responde, sem precisar de `beta` nem de `alpha`. Python 3.12. Para o passo 11, `uv`.
- Um projeto novo, com uma conta de cobrança ligada, em que você tem o papel Owner.
- Na pasta do repositório, no terminal do Mac:

```
cd runtime/pipelines
setopt interactivecomments
first-run() { python3.12 -m tests.fakes.gcp.first_run "$@"; }
P=o-id-do-seu-projeto
F=~/racky-first-run
```

`P` é o projeto. `F` é uma pasta nova, que guarda um segredo e o que foi criado. Se fechar o terminal, repita o bloco.

## 1. Entrar

```
gcloud auth login
first-run accounts
```

Aparece `<projeto>: <nome>, as <você>`. Um projeto sem cobrança, ou em que você não pode criar, diz por quê no lugar do nome.

## 2. O que já existe

```
first-run found --project $P
```

Num projeto novo não aparece nada. Num que já tem coisas, a lista tem os conjuntos do BigQuery, os buckets, os bancos do Cloud SQL e os tópicos do
Pub/Sub que você vê no console.

## 3. A lista, sem criar nada

```
first-run new $F
first-run plan $F --project $P
gcloud services list --enabled --project $P
gcloud storage buckets list --project $P
```

- Uma linha por coisa, todas `create`. Só `Web address /in/orders` diz `(public)`.
- A primeira linha diz que serviços do Google vão ser ligados, e outra, que o banco grátis do projeto vai nascer.
- O preço diz `US$ 2 to 7 a month`: a ponta de baixo desconta o que o Google dá de graça.
- Um aviso diz que o banco do projeto nasce nesta região e que o Google nunca o muda de lugar.
- Os dois últimos comandos mostram o mesmo de antes do plano: planejar não ligou nem criou nada. Com `--commands`, `plan` mostra cada comando que
  vai rodar.

## 4. Dizer não

```
first-run create $F --project $P
```

Responda qualquer coisa menos `yes`. Aparece `Nothing changed.`, e a lista de buckets ainda está vazia.

## 5. Criar

Repita o comando do passo 4 e responda `yes`. Leva de 4 a 15 minutos: uma permissão nova do Google demora de dois a sete minutos para valer, e o Racky
espera. A última linha é `Done in ... seconds.`, e antes dela o relógio já acordou o pipeline uma vez.

Se parar no meio, a mensagem diz o que ficou na conta. O mesmo comando continua dali, e o passo 14 apaga. Vale parar de propósito uma vez, com
Ctrl+C logo depois de `Creating the Cloud Storage`, e repetir.

## 6. O endereço público

```
first-run send $F 1            # 200
first-run send $F 1            # 200, e não vira outra linha: a loja repete quando duvida
first-run send $F 2 --wrong    # 401: o segredo está errado
first-run send $F 3 --large    # 200: passa do que cabe numa mensagem, então vai por um arquivo
first-run look $F
first-run rows $F orders-file
```

Em até dois minutos `look` mostra `orders-file: 2 rows` e a fila com `0 waiting, 0 working, 0 given up`, e as linhas são os pedidos 1 e 3.
`The address is not ready yet` quer dizer que o relógio ainda não acordou o pipeline: espere um minuto.

## 7. O relógio

```
first-run rows $F rates-file
```

Sem ninguém pedir nada, em até cinco minutos aparecem duas linhas: o câmbio do dia, em BRL e EUR.

## 8. Pausar

```
first-run pause $F
first-run send $F 4            # 200: pausado, ele continua recebendo
first-run look $F              # Paused: person
first-run resume $F
```

O pedido 4 aparece em `rows` um ou dois minutos depois do `resume`, nunca antes.

## 9. Quebrar e consertar

O passo `clean` que está no ar mata o programa quando a observação é `break`, como faz a falta de memória.

```
first-run send $F 5 --note break
first-run look $F              # em uns minutos: Crash at ... in work
```

Espere uns 35 minutos. A cada dez o pedido 5 volta e o contêiner morre outra vez. Na quarta o motor o separa sem abrir, e `look` mostra
`Incident, open: Orders sent something that stops the program.` Os outros passam o tempo todo:

```
first-run send $F 6            # chega em um ou dois minutos
first-run new $F --step works
first-run create $F --project $P
first-run release $F
first-run rows $F orders-file
```

- Na lista do `create` há uma linha só, `update  Code`: o conserto não toca em mais nada da conta. Responda `yes`. Leva menos de um minuto.
- O pedido 5 chega com a observação `BREAK`: o passo consertado escreve em maiúsculas. Nada se perdeu.

## 10. Código que não sobe

```
first-run create $F --project $P --broken
first-run send $F 7
```

O motor vai com um defeito na primeira linha. Responda `yes`. Em alguns minutos aparece `The code did not start in Google Cloud. It wrote: RuntimeError:
broken on purpose. The code from before is still running.` O pedido 7 chega do mesmo jeito.

## 11. Pacotes de fora

```
first-run new $F --step packages
first-run create $F --project $P
first-run send $F 8 --note packed
first-run rows $F orders-file
```

O pedido 8 chega com `Packed`: o pacote, que tem código nativo, abriu no contêiner. A linha do `Cloud Run` também diz `update`, porque com pacotes o
contêiner tem mais memória.

## 12. Contêiner e navegador

```
first-run new $F --step works --shape long
first-run create $F --project $P
first-run rows $F long-file
gcloud run jobs executions list --region us-central1 --project $P
```

- A lista ganha dois `Cloud Run job` e o `Artifact Registry`, e o preço passa para uns `US$ 31 to 42 a month`: ele conta os dois ligados a cada meia
  hora por cinco minutos. Aqui cada um dura menos de um.
- Em até 45 minutos `rows` tem três linhas: BRL, EUR e `Example Domain`, que o navegador leu.
- As duas execuções aparecem como terminadas.

## 13. Um horário marcado, noutro pipeline

Troque `14:30` por uma hora daqui a uns vinte minutos, no fuso de São Paulo.

```
first-run new $F-daily --shape daily --at 14:30 --zone America/Sao_Paulo
first-run create $F-daily --project $P
first-run look $F-daily
```

Nesta lista não há nada público, e o banco do Firestore diz `keep`: os dois pipelines usam o mesmo. Um ou dois minutos depois da hora marcada, `look`
mostra `Run 1: done, rates done, right done, rates-file done`.

## 14. Apagar

```
first-run remove $F
first-run create $F --project $P
first-run remove $F --data
first-run look $F-daily
first-run remove $F-daily --data
```

- O primeiro guarda os dados: Cloud Storage e Firestore dizem `keep`. O `create` os aproveita, com outro endereço para os avisos.
- O segundo `remove` apaga tudo do primeiro pipeline. O `look` mostra que o outro continua com o que tinha: os dois moram no mesmo banco.
- Os que apagam terminam com `Removed.` e dizem que o banco `(default)` fica. `Still there: Webhook` só lembra que quem usou o endereço foi você.

## 15. Conferir que não ficou nada

```
gcloud run services list --project $P
gcloud run jobs list --project $P
gcloud pubsub topics list --project $P
gcloud pubsub subscriptions list --project $P
gcloud scheduler jobs list --location us-central1 --project $P
gcloud secrets list --project $P
gcloud storage buckets list --project $P
gcloud artifacts repositories list --project $P
gcloud iam service-accounts list --project $P
gcloud projects get-iam-policy $P --flatten "bindings[].members" --filter "bindings.members:racky-first-run" --format "value(bindings.members)"
gcloud firestore databases list --project $P
```

Nada com o nome `racky-first-run` em nenhum. O último mostra só o banco `(default)`, vazio: no console, a página do Firestore não tem coleção nenhuma. Os
serviços que foram ligados continuam ligados, e isso não custa nada.

No dia seguinte, em Billing, o total fica abaixo de US$ 1. Se o projeto era só para isto, `gcloud projects delete $P` leva o banco junto.

## Apagar à mão, se o Racky não conseguir

O caminho curto num projeto que é só deste teste é apagar o projeto. Num que tem outras coisas, `first-run remove $F --data --commands` mostra os
comandos, na ordem, sem rodar nenhum até você responder `yes`: copie os que faltam.

## O que só este projeto prova

| O quê | Passo |
|---|---|
| Ligar um serviço do Google e usá-lo logo depois passa dentro do tempo que esperamos | 5 |
| As permissões de cada conta de serviço bastam, inclusive a do banco que é de todos | 5 a 13 |
| O endereço do Cloud Run abre sem login, e só ele | 6 |
| O Pub/Sub entrega com identidade ao serviço fechado, e o relógio também | 6, 7 |
| Um contêiner morto não perde o que segurava, e o registro dele sai como esperamos | 9 |
| Uma troca de código vale sem uma revisão nova do Cloud Run | 9 |
| Uma revisão que não sobe não tira do ar a que funciona | 10 |
| Os pacotes para Linux abrem no contêiner | 11 |
| A imagem do navegador passa pelo Artifact Registry e o Chromium abre | 12 |
| Apagar um pipeline não toca no outro, que mora no mesmo banco | 14 |
| Apagar não deixa nada além do banco vazio | 14, 15 |
