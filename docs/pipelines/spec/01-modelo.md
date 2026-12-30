# `pipeline.json`

Código: `runtime/pipelines/racky/model.py` (lê, confere e lista todos os problemas com dica). Pasta de um pipeline:

```
~/Racky/pipelines/<name>/   ou   <repositório da pessoa>/pipelines/<name>/
  pipeline.json
  connectors/<app>/connector.json, connector.py, samples/*.json, logo.svg
  steps/*.py
  samples/story.json      linhas inventadas que combinam entre si, uma lista por fonte: o que `racky pipeline test` usa
  tests/<caso>.json       outros casos, no mesmo formato
  requirements.txt        opcional: só quando um passo pede pacote de fora
```
`~/Racky/pipelines` é UM repositório git, com uma pasta por pipeline: o Claude Code pergunta uma vez só se pode confiar nela. O que roda, o que foi criado e as
credenciais NUNCA ficam aqui: moram em `$RACKY_HOME/pipelines/<name>/` e no cofre.

## Exemplo ao vivo (`mode: live`)
```json
{"racky": 1, "name": "customer-360", "client": "Acme", "place": "aws", "region": "us-east-1", "zone": "America/Sao_Paulo", "mode": "live",
 "about": "Every app Acme uses in one customer table.",
 "nodes": [
  {"id": "shopify", "kind": "source", "connector": "shopify", "connection": "shopify-acme", "start": {"webhook": true, "every": "6h"},
   "tables": ["orders", "customers"]},
  {"id": "sheets", "kind": "source", "connector": "google_sheets", "connection": "google-acme", "start": {"every": "15m"},
   "config": {"sheet": "https://docs.google.com/spreadsheets/d/...", "tab": "Leads"}},
  {"id": "supplier-mail", "kind": "source", "connector": "gmail", "connection": "google-acme", "start": {"every": "1m"}, "tables": ["attachments"],
   "config": {"from": "*@supplier.example", "subject": "stock", "attachments": ["csv", "xlsx"], "start_from": "60d"},
   "add": {"attachments": {"sku": {"from": "data.sku", "type": "id"}, "price": {"from": "data.price", "type": "money"}}}, "key": ["sku"], "keep": true},
  {"id": "carrier", "kind": "source", "connector": "carrier_portal", "connection": "carrier-acme", "runs": "browser",
   "start": {"at": "06:00"}, "why": "The carrier has no API."},
  {"id": "clean", "kind": "step", "after": ["shopify", "sheets", "supplier-mail", "carrier"], "code": "steps/clean.py", "text": "dates, money, repeats"},
  {"id": "join", "kind": "step", "after": ["clean"], "match": {"by": ["email", "phone"], "into": "customer_id"}, "text": "same person, one row"},
  {"id": "customers", "kind": "destination", "after": ["join"], "connector": "bigquery", "connection": "google-acme",
   "config": {"dataset": "acme", "table": "customers"}, "key": ["customer_id"]},
  {"id": "slack", "kind": "destination", "after": ["customers"], "connector": "slack", "connection": "slack-acme", "how": "append",
   "when": [{"rule": "above", "field": "order_total", "value": 1000}], "config": {"channel": "#sales", "text": "{name} bought {order_total:money}"}}],
 "alerts": {"late": {"from": "customers", "when": [{"rule": "passed", "field": "promised_date"}, {"rule": "empty", "field": "delivered_at"}], "every": "1h",
   "to": ["notice"], "text": "Order {order_id} is late since {promised_date:date}"}}}
```

## Exemplo de corrida (`mode: runs`)
```json
{"racky": 1, "name": "hotel-prices", "place": "aws", "region": "us-east-1", "zone": "America/Sao_Paulo", "mode": "runs", "schedule": {"at": "06:00"},
 "nodes": [
  {"id": "hotels", "kind": "source", "connector": "hotels_example", "runs": "browser"},
  {"id": "exchange-rates", "kind": "source", "connector": "wise"},
  {"id": "clean-prices", "kind": "step", "after": ["hotels", "exchange-rates"], "code": "steps/clean_prices.py"},
  {"id": "prices-look-right", "kind": "check", "after": ["clean-prices"], "rules": [
    {"rule": "above", "field": "price_brl", "value": 0, "title": "price above zero"},
    {"rule": "unique", "fields": ["hotel", "collected_on"], "title": "no repeated hotel"},
    {"rule": "rows_within", "percent": 10, "title": "rows within 10%"}]},
  {"id": "postgres", "kind": "destination", "after": ["prices-look-right"], "connector": "postgres", "connection": "shop-prod",
   "config": {"table": "hotel_prices"}, "key": ["hotel", "collected_on"]},
  {"id": "archive", "kind": "destination", "after": ["prices-look-right"], "connector": "s3", "connection": "aws", "how": "append",
   "config": {"path": "hotels/{date}.csv"}}]}
```

## Como cada modo funciona
- **live**: cada fonte anda sozinha. Evento de webhook, e-mail novo e página de API viram linhas que passam já por limpeza, junção, conferência e destino.
  Um passo recebe só as linhas NOVAS da fonte que acabou de falar.
- **runs**: o pipeline inteiro roda em corridas numeradas, nó por nó, com o resultado de cada nó guardado. Começa pelo `schedule`, por "Run now" ou por
  uma fonte que tenha `start` (um e-mail que chega, por exemplo): o que ela trouxe é a entrada daquela corrida e as outras fontes são consultadas na hora.

## Campos que pedem explicação
- **`zone`**: o fuso do pipeline. "Hoje", "atrasado", `{date}`, o dia de uma corrida e o teto diário são contados nele. `schedule.zone` e `start.zone` valem por
  cima. `racky pipeline new` escreve o fuso do Mac. É obrigatório quando há horário (`at`) ou `alerts`.
- **`tables`** (fonte): quais tabelas do conector vêm. Só elas são pedidas, limpas e mandadas adiante, e o login pede só os escopos delas. Obrigatório quando o
  conector dá mais de uma: sem isso, reembolsos cairiam na tabela de pedidos.
- **`add`** (fonte): `{tabela: {coluna: {"from", "type", ...}}}`, coluna a mais tirada da linha crua, com o mesmo formato de `gives`. Vale mais que a de `gives`
  com o mesmo nome. O `check` recusa um `from` que não existe em `samples/<tabela>.json`, mesmo que exista no exemplo do webhook. Coluna que é da pessoa
  (de um banco, ou dentro de `data` de um arquivo) não está no exemplo da biblioteca e não é conferida. As de `data` dizem todos os nomes já vistos
  (`data.Código | data.CODIGO`) e ao menos uma é `needed` ou `key`: no dia em que o fornecedor troca o nome, o motor segura as linhas e abre um conserto.
  `racky pipeline test` recusa um passo que olha dentro de `data` por conta própria, porque ali as linhas sumiriam em silêncio.
- **Nome que começa com `_`** é do Racky (`_v`, `_table`, `_deleted`…): o motor tira da linha antes do destino. O `check` recusa em `key`, `match`, `add` e `gives`; num passo, dê outro nome à coluna.
- **`keep`** (fonte): o motor guarda a linha atual de cada `key` (a do nó; sem ela, a da tabela) e qualquer passo lê todas com `ctx.rows("<fonte>")`, em `live` e
  em `runs`. É assim que um pedido acha o preço da semana passada. O passo procura nos dois sentidos: preço que chega busca os pedidos dele e os manda de novo.
- **`alerts`**: `from` = um destino. Regras de linha e mais `passed` (dia sem hora só passa no dia seguinte, no `zone`; `"after": "5d"` conta cinco dias depois do
  campo), `empty` e `not_one_of`. Todas têm de valer. Uma vez por linha; o que já valia na primeira leitura sai num aviso só, com a conta.
  `to`: `notice` (a tela e a notificação do Mac) ou o id de um destino `append` do pipeline. `every`: 15 minutos ou mais; padrão 1 hora.
- **`limits`**: `events_per_day` (execuções da função, padrão 20.000) e `repair_usd_per_day` (teto do conserto com o Mac fechado; 0 = desligado, o padrão).
- **`config`**: só nomes que estão em `settings` do conector, com o tipo certo. `start_from` tem um formato só, em todos: `"60d"` (dias para trás), `"60"` ou `"2026-01-31"`.

## Rascunho
`model.load(pasta)` só devolve um pipeline sem problema: é o que `test`, `plan` e o motor usam. `model.draft(pasta) -> (Pipeline, [Problem])` nunca lança: conector
ou passo que ainda não existe vira um nó de verdade, apagado na tela, e um `Problem` com `node` e `kind`: `build` (falta construir, normal no meio do trabalho) ou
`wrong` (está errado, conserte agora). As telas desenham sempre o rascunho.

## Regras que `model.py` cobra
- `mac` não aceita `webhook` (nenhum app alcança o Mac) nem `region`. Nuvem exige `region`.
- Toda fonte de `live` tem `start`. Fonte não tem `after`; os outros têm.
- Fonte com `webhook` também tem `every`, se o conector sabe perguntar: é o que traz os dados do primeiro dia e o que um webhook perdeu.
- Destino com `how: merge` exige `key`. Conector com `auth` exige `connection` (nome da credencial no cofre).
- `code` tem que existir dentro da pasta. `job` e `browser` para o que passa de 10 minutos ou abre navegador.
- `rows_within`, `unique`, `rows_at_least` e outras regras de conjunto só valem em `runs`. Em `live` o `check` olha uma linha por vez.
- Nome que a página usa como caminho (`connections`, `sessions`, `computers`, `data`, `library`, `assets`, `api`, `new`) não serve de nome de pipeline.
