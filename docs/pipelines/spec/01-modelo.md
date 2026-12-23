# `pipeline.json`

Código: `runtime/pipelines/racky/model.py` (lê, confere e lista todos os problemas com dica). Pasta de um pipeline:

```
<repo>/pipelines/<name>/   ou   ~/Racky/pipelines/<name>/   (sempre dentro de um git)
  pipeline.json
  connectors/<app>/connector.json, connector.py, samples/*.json, logo.svg
  steps/*.py
  requirements.txt        opcional: só quando um passo pede pacote de fora
```
O que roda, o que foi criado e as credenciais NUNCA ficam aqui: moram em `$RACKY_HOME/pipelines/<name>/` e no cofre.

## Exemplo ao vivo (`mode: live`)
```json
{"racky": 1, "name": "customer-360", "client": "Acme", "place": "aws", "region": "us-east-1", "mode": "live",
 "about": "Every app Acme uses in one customer table.",
 "nodes": [
  {"id": "shopify", "kind": "source", "connector": "shopify", "connection": "shopify-acme", "start": {"webhook": true, "every": "6h"}},
  {"id": "sheets", "kind": "source", "connector": "google_sheets", "connection": "google-acme", "start": {"every": "15m"},
   "config": {"sheet": "https://docs.google.com/spreadsheets/d/...", "tab": "Leads"}},
  {"id": "supplier-mail", "kind": "source", "connector": "gmail", "connection": "google-acme", "start": {"every": "1m"},
   "config": {"from": "*@supplier.example", "subject": "stock", "attachments": ["csv", "xlsx"]}},
  {"id": "carrier", "kind": "source", "connector": "carrier_portal", "connection": "carrier-acme", "runs": "browser",
   "start": {"at": "06:00", "zone": "America/Sao_Paulo"}, "why": "The carrier has no API."},
  {"id": "clean", "kind": "step", "after": ["shopify", "sheets", "supplier-mail", "carrier"], "code": "steps/clean.py", "text": "dates, money, repeats"},
  {"id": "join", "kind": "step", "after": ["clean"], "match": {"by": ["email", "phone"], "into": "customer_id"}, "text": "same person, one row"},
  {"id": "customers", "kind": "destination", "after": ["join"], "connector": "bigquery", "connection": "google-acme",
   "config": {"dataset": "acme", "table": "customers"}, "key": ["customer_id"]},
  {"id": "slack", "kind": "destination", "after": ["customers"], "connector": "slack", "connection": "slack-acme", "how": "append",
   "when": [{"rule": "above", "field": "order_total", "value": 1000}], "config": {"channel": "#sales", "text": "{name} bought {order_total:money}"}}]}
```

## Exemplo de corrida (`mode: runs`)
```json
{"racky": 1, "name": "hotel-prices", "place": "aws", "region": "us-east-1", "mode": "runs", "schedule": {"at": "06:00", "zone": "America/Sao_Paulo"},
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
   "config": {"bucket": "acme-archive", "path": "hotels/{date}.csv"}}]}
```

## Como cada modo funciona
- **live**: cada fonte anda sozinha. Evento de webhook, e-mail novo e página de API viram linhas que passam já por limpeza, junção, conferência e destino.
- **runs**: o pipeline inteiro roda em corridas numeradas, nó por nó, com o resultado de cada nó guardado. Começa pelo `schedule`, por "Run now" ou por
  uma fonte que tenha `start` (um e-mail que chega, por exemplo): o que ela trouxe é a entrada daquela corrida e as outras fontes são consultadas na hora.

## Regras que `model.py` cobra
- `mac` não aceita `webhook` (nenhum app alcança o Mac) nem `region`. Nuvem exige `region`.
- Toda fonte de `live` tem `start`. Fonte não tem `after`; os outros têm.
- Destino com `how: merge` exige `key`. Conector com `auth` exige `connection` (nome da credencial no cofre).
- `code` tem que existir dentro da pasta. `job` e `browser` para o que passa de 10 minutos ou abre navegador.
- `rows_within`, `unique`, `rows_at_least` e outras regras de conjunto só valem em `runs`. Em `live` o `check` olha uma linha por vez.
