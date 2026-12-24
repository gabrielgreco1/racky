# Primeira vez numa conta do Azure de verdade

Quem faz é uma pessoa. Nenhum agente escreve o "yes": ele vale para a lista que está na tela, e quem lê a lista é você.

Leva de duas a três horas, quase tudo espera, e custa menos de US$ 2 se você apagar no mesmo dia. Use uma assinatura de teste, nunca a de
produção da empresa. Os comandos daqui são o código do app sem o app (`tests/fakes/azure/first_run.py`), e o mesmo caminho já passa no Azure
de mentira (`tests/test_azure_first_run.py`). O que só esta conta prova está na tabela do fim.

## 0. Antes

- `az version` diz `"azure-cli": "2.76.0"` ou mais. Python 3.11 ou mais.
- Uma assinatura em que você é Owner. Só Contributor não basta: o pipeline precisa receber permissões, e quem as dá é você.
- Assinatura com menos de dois dias funciona, mas o Azure recusa o orçamento dela. O resto segue.
- Tudo daqui em diante roda no mesmo terminal, que fica aberto até o fim: o que ele mostrou é o registro desta vez.

```
cd runtime/pipelines
first-run() { python3.12 -m tests.fakes.azure.first_run "$@"; }
S=00000000-0000-0000-0000-000000000000   # o id da assinatura de teste, que o passo 1 mostra
R=eastus2                                # ou brazilsouth
F=~/racky-first-run                      # uma pasta nova: guarda um segredo e o que foi criado
```

## 1. Entrar

```
az login
first-run accounts
```
Aparece uma linha por assinatura: `<id>: <nome>, as <você>. Ready`. No lugar de `Ready` pode vir o que falta, por exemplo
`You cannot give permissions here`. Ponha em `S` o id da assinatura de teste.

## 2. O que já existe

```
first-run found --subscription $S
```
A lista tem os bancos Azure SQL e PostgreSQL, as contas de armazenamento e as filas que você vê no portal, e nada que comece com `racky`.

## 3. A lista, sem criar nada

```
first-run new $F --region $R
first-run plan $F --subscription $S
az group list --subscription $S --tag racky-managed=true --query "[].name" --output tsv
```
- São 17 linhas, todas `create`. Só `Function App` diz `(public)`.
- Numa assinatura nova há também linhas `Azure service`: ligar cada um é de graça, e só acontece no passo 5.
- O preço diz `US$ 1 to 4 a month`, e um aviso diz o limite de 20,000 execuções por dia.
- O último comando não mostra nada: planejar não criou nada.
- Se aparecer `Azure would also create ...`, pare e guarde a frase inteira. É o Azure de verdade falando de algo que a nossa lista não tem, e o
  conserto é em `racky/places/azure/listing.py`. Nada foi criado.

## 4. Dizer não

```
first-run create $F --subscription $S
```
Responda qualquer coisa menos `yes`. Aparece `Nothing changed.` e o comando dos grupos ainda não mostra nada.

## 5. Criar

Repita o comando do passo 4 e responda `yes`. Leva de 8 a 20 minutos. Cada passo sai com a hora:

| Aparece | O que está acontecendo |
|---|---|
| `Turning on Microsoft.Web` e outros | só na primeira vez da assinatura |
| `Creating everything on the list` | o molde inteiro, de uma vez. De 2 a 6 minutos |
| `Setting the budget e-mail` | numa assinatura nova ele diz que o Azure não aceitou, e segue |
| `Saving the sign-ins`, `Saving a copy of the code` | pode dizer `This is normal right after creating` por até 10 minutos: a sua permissão nova demora a valer |
| `Publishing the code` | o Azure instala os pacotes do lado dele |
| `Waiting for the pipeline to answer` | o pipeline leu a tabela, a fila, os arquivos e o cofre com a identidade dele, já com o código novo |

A última linha é `Done in ... seconds.` Anote o tempo de cada passo.

Se parar no meio, a mensagem diz o que ficou na conta e, embaixo dela, vem tudo o que o `az` escreveu. O mesmo comando continua dali; o passo 14
apaga.

```
first-run plan $F --subscription $S
```
Agora todas as linhas dizem `keep`: criar de novo não mudaria nada.

## 6. O endereço público

```
first-run send $F 1                # 200
first-run send $F 1                # 200, e não vira outra linha: a loja repete quando duvida
first-run send $F 2 --wrong        # 401: o segredo está errado
first-run send $F 3 --large        # 200: passa de 48 KB, então vai por um arquivo
first-run look $F
```
Em até um minuto `look` mostra os pedidos 1 e 3 embaixo de `orders-table: 2 rows`, e a fila em `0 waiting, 0 working, 0 given up`. O pedido 2
não aparece.

Anote os segundos da primeira resposta e os da segunda. A primeira acorda a função. A segunda tem que ficar abaixo de 1 segundo.

## 7. O relógio

Sem fazer nada, em até cinco minutos `look` mostra o câmbio do dia, buscado na internet, embaixo de `rates-table`. A linha `Clock` nunca passa de
90 segundos.

```
first-run look $F
```

## 8. Pausar

```
first-run pause $F
first-run send $F 4                # 200: pausado, ele continua recebendo
first-run look $F                  # Paused: person
first-run resume $F
```
O pedido 4 aparece em `orders-table` um ou dois minutos depois do `resume`, nunca antes.

## 9. Quebrar, desistir e consertar

O passo `clean` que está no ar mata o programa quando a observação é `break`, como faz a falta de memória.

```
first-run send $F 5 --note break   # 200
first-run look $F                  # em até 10 minutos: Crash at ... in work
```
- O pedido volta para a fila a cada morte: em 30 segundos, ou em 10 minutos se caiu a máquina inteira. Na quinta a fila desiste dele e `look` diz
  `1 given up`. Em mais 10 minutos aparece `Incident dead-letters, open`. Os outros pedidos passam enquanto isso.
- Anote quanto tempo levou até `Crash` e até `1 given up`.

```
first-run new $F --region $R --step works
first-run create $F --subscription $S
first-run release $F dead-letters
first-run look $F
```
- Na lista só a linha `Code` diz `update`. O resto diz `keep`. Responda `yes`.
- O pedido 5 chega à tabela com a observação `BREAK`. Se você consertar antes da quinta morte, ele chega sozinho, sem o `release`.

## 10. O freio

```
first-run new $F --region $R --step works --limit 300
first-run create $F --subscription $S
first-run send $F 100 --many 500
first-run plan $F --subscription $S
first-run resume $F
first-run send $F 900              # em até um minuto: 200
first-run look $F
```
- Os 500 pedidos mostram as respostas contadas, como `200 x 312, 503 x 4, 403 x 184`. Perto de 300 ele passa a recusar, e segundos depois o app está
  desligado. Quem recusa com 403 é o Azure.
- O plano avisa `This pipeline is turned off now. This turns it on again.`
- Depois do `resume`, tudo o que teve 200 está na tabela.
- O relógio também conta, uma vez por minuto: com o limite em 300, cinco horas no ar no mesmo dia desligam o app do mesmo jeito.

## 11. Pacotes de fora

```
first-run new $F --region $R --step packages
first-run create $F --subscription $S
first-run send $F 7 --note packed
first-run look $F
```
O pedido 7 chega à tabela com `Packed`: o pacote, que tem código nativo, foi instalado pelo Azure e abriu na função.

## 12. Contêiner e navegador

```
first-run new $F --region $R --step works --shape browser
first-run create $F --subscription $S
first-run look $F
az containerapp job execution list --name racky-first-run --resource-group racky-first-run --subscription $S --output table
```
- A lista ganha `Container job` e `Container environment`, e o preço passa para `US$ 8 to 17 a month`: ele conta uma página a cada meia hora.
- `Function App`, `Permissions` e `Code` dizem `update`. Se outra linha disser `update`, anote qual: é o Azure avisando de uma mudança que não
  existe, e `listing.py` precisa aprender a ignorá-la.
- Em até 10 minutos `page-table` tem `Example Domain`, que o navegador leu, e a execução diz `Succeeded`. Anote quanto ela durou.

## 13. Um horário marcado, noutro pipeline

Troque `14:30` por uma hora daqui a uns 20 minutos, no fuso de São Paulo.

```
first-run new $F-daily --region $R --shape daily --at 14:30 --zone America/Sao_Paulo
first-run create $F-daily --subscription $S
first-run look $F-daily
```
Nesta lista não há nada público. Em até 10 minutos depois da hora marcada `look` mostra
`Run 1: done, rates done, right done, rates-table done`.

## 14. Apagar

```
first-run remove $F
first-run create $F --subscription $S
first-run look $F
first-run remove $F --data
first-run remove $F-daily --data
```
- O primeiro guarda os dados: `Storage account` diz `keep`. Criar de novo aproveita a conta, e os pedidos de antes ainda estão na tabela.
- Os outros dois apagam tudo. Cada um termina com `Removed.`

## 15. Conferir que não ficou nada

```
az group list --subscription $S --tag racky-managed=true --query "[].name" --output tsv
az resource list --subscription $S --tag racky-managed=true --query "[].id" --output tsv
az keyvault list-deleted --subscription $S --query "[?starts_with(name, 'racky-')].name" --output tsv
az deployment sub list --subscription $S --query "[?starts_with(name, 'racky-')].name" --output tsv
az role assignment list --subscription $S --all --query "[?contains(scope, 'racky-first-run')].id" --output tsv
```
Nenhum dos cinco mostra nada. O Azure guarda os dois `Log store` por 14 dias, de graça, e depois os apaga sozinho:

```
az monitor log-analytics workspace list-deleted-workspaces --subscription $S --query "[].name" --output tsv
```

No dia seguinte, no portal, em Cost Management, Cost analysis, por grupo de recursos: `racky-first-run` e `racky-first-run-daily` somam menos de
US$ 2.

## Se der para deixar um dia no ar

Antes do passo 14, deixe os dois pipelines no ar até o dia seguinte.

```
first-run look $F --hours 24
first-run look $F-daily --hours 24
```
- Nenhuma linha `Crash`, e `Clock` abaixo de 90 segundos em `racky-first-run`.
- Em `racky-first-run-daily` há uma `Run 2`, na hora certa.
- Em Cost analysis, um dia de cada pipeline, multiplicado por 30, cabe na faixa que o plano mostrou.

## Apagar à mão, se o Racky não conseguir

O grupo leva quase tudo. O que sobra fora dele é o nome do cofre, preso por uma semana, e o registro da criação.

```
az group delete --name racky-first-run --subscription $S --yes
az group delete --name racky-first-run-daily --subscription $S --yes
az keyvault list-deleted --subscription $S --query "[?starts_with(name, 'racky-')].name" --output tsv
az keyvault purge --name NOME --location $R --subscription $S
az deployment sub list --subscription $S --query "[?starts_with(name, 'racky-')].name" --output tsv
az deployment sub delete --name NOME --subscription $S
```
Troque `NOME` por cada nome que o comando de cima mostrou.

## O que só esta conta prova

| O quê | Passo |
|---|---|
| Que o Azure aceita o molde, e que o que ele diz que faria é igual à nossa lista | 3, 12 |
| Que as permissões do pipeline e as suas bastam, e que passam a valer dentro dos 10 minutos que esperamos | 5 a 13 |
| Que o Azure instala os pacotes, acha as três funções e troca o código sem parar | 5, 9, 11 |
| Que a função acorda a tempo de responder a um app, e que o relógio não falha | 6, 7 |
| Que uma função morta devolve o pedido, que a quinta morte o tira da fila, e que o registro dela é lido como esperamos | 9 |
| Que o pipeline consegue desligar a si mesmo, e que ligar de novo não perde nada | 10 |
| Que o contêiner começa com a identidade do pipeline, pega o código e abre o Chromium | 12, 13 |
| Que o horário marcado respeita o fuso, com o relógio do Azure em UTC | 13 |
| Que a lista de coisas da conta é a que você vê no portal | 2 |
| Que o orçamento é aceito, e que apagar o grupo o leva junto | 5, 15 |
| Que apagar não deixa nada, e que dá para criar de novo com o mesmo nome | 14, 15 |
| Que o preço cabe na faixa que mostramos | o dia seguinte |

## O que mudar com o que você anotou

| Se | Mude |
|---|---|
| uma permissão levou mais de 10 minutos para valer | `PATIENCE`, em `racky/places/azure/build.py` |
| publicar levou mais que os dois ou três minutos que dizemos | o texto do passo, no mesmo arquivo |
| a primeira resposta do passo 6 passou de 5 segundos | nada, se o app repetir o aviso. Para um que não repete, uma máquina sempre ligada em `infra/main.bicep`, cerca de US$ 5 por mês |
| `Crash` nunca apareceu no passo 9 | a pergunta ao registro, em `racky/places/azure/crashes.py` |
| o Azure falou de algo fora da lista, ou de mudança que não existe | `racky/places/azure/listing.py` |
