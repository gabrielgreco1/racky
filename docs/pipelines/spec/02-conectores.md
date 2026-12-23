# Conectores: o padrão

Um conector é uma pasta: `connector.json` (o que é e o que entrega), `connector.py` (só o que não dá para dizer em JSON), `samples/` (respostas
reais sem dado de pessoa) e o logo oficial. Os do Racky ficam em `racky/library/<app>/`; os que os agentes criam, em `<pipeline>/connectors/<app>/`.
Leitura e conferência: `racky/model.py`. Quem roda o código: `racky/engine/worker.py` (leia o topo e a classe `Context`: é a API inteira).

## `connector.json`
```json
{"racky": 1, "app": "shopify", "title": "Shopify", "logo": "shopify", "kind": "app",
 "about": "Orders, customers and refunds.",
 "hosts": ["{shop}.myshopify.com"],
 "auth": {"provider": "shopify"},
 "settings": [{"name": "shop", "title": "Store", "hint": "acme, from acme.myshopify.com", "needed": true, "on": "connection"}],
 "receives": {"signature": {"scheme": "shopify"}, "id": "header:x-shopify-event-id", "type": "header:x-shopify-topic",
              "time": "header:x-shopify-triggered-at", "events": ["orders/create", "orders/updated"], "register": "api", "answer_in": 5},
 "asks": {"every": "15m", "overlap": "5m"},
 "gives": {"orders": {"key": ["order_id"], "events": ["orders/create", "orders/updated"], "fields": {
     "order_id":    {"from": "id", "type": "id", "needed": true},
     "email":       {"from": "email | customer.email", "type": "email"},
     "order_total": {"from": "total_price", "type": "money"},
     "ordered_at":  {"from": "created_at", "type": "time"}}}},
 "says": {"orders/create": "Order of {order_total:money}"},
 "docs": ["https://shopify.dev/docs/api/admin-rest/latest/resources/order"],
 "built": {"by": "racky", "at": "2026-12-23", "tested": "sample"}}
```
- `hosts`: os ÚNICOS endereços com que o código fala. No Mac o sandbox bloqueia o resto; na nuvem `ctx.http` recusa. A pessoa vê esta lista.
- `auth`: `{"provider": "google", "scopes": [...]}` usa `racky/connect/providers.json`. Chave: `{"fields": [{"name": "key", "title": "Restricted key",
  "hint": "Starts with rk_", "secret": true, "where": "https://dashboard.stripe.com/apikeys"}], "send": {"headers": {"Authorization": "Bearer {key}"}}}`.
  Sem `auth`: aberto. Preferir sempre login de um clique; chave só quando o app não oferece outra coisa.
- `settings`: o que a pessoa escolhe. `"on": "connection"` vale para a conta inteira (loja); sem isso é da fonte e mora em `node.config`.
- `receives.id/type/time`: `header:nome` ou `body:caminho`. Sem id próprio do app, o motor usa o resumo SHA-256 do corpo.
- `register`: `api` (o conector cria o webhook sozinho) ou `hand` (a tela mostra o endereço e onde colar, em `"where"`).
- `gives`: tabela → chave e campos. `from`: caminho com ponto, `[0]`, e `|` para alternativa; sem `from`, o nome da coluna. `type`: um de
  `racky.clean.TYPES`. `needed`: sem ele o evento é segurado, nunca gravado pela metade. A tela "Field → Column → Value" sai daqui.
- `says`: a frase da faixa ao vivo, com colunas prontas.
- `built.tested`: `sample` (só com exemplo) ou `real` (chegou dado de verdade; quem marca é o motor, nunca o agente).

## `connector.py`
Só as funções que o app precisa. Todas devolvem dado cru do app: quem dá nome, tipo e limpa é `gives`.
```python
def fetch(ctx):                       # asks: uma página por yield; o cursor que vale é o que está em ctx.cursor NA HORA do yield
    since = ctx.cursor or "1970-01-01T00:00:00Z"
    url = f"https://{ctx.values['shop']}.myshopify.com/admin/api/2026-10/orders.json"
    ...
        ctx.cursor = newest
        yield {"orders": page}
def rows(ctx, event): ...             # só quando um evento não é a própria linha. Padrão: {tabela que tem o evento: [event.body]}
def register(ctx, address): ...       # cria o webhook no app; devolve {"id": ..., "secret": ...}. Repetir não pode criar dois
def unregister(ctx, registered): ...
def test(ctx): ...                    # chamada barata que prova o login; devolve o nome da conta: {"account": "Acme"}
```
Destino (`"writes": {"how": ["merge", "append"], "every": "1m"}`), com `ctx.table = {"name", "key", "how", "columns": {"order_total": "decimal"}}`:
```python
def prepare(ctx): ...                 # cria a tabela e as colunas que faltam; repetir não faz mal; nunca apaga coluna
def write(ctx, rows): ...             # grava TODAS ou lança. merge: por chave, só se row["_v"] for maior que o guardado. row["_deleted"] apaga
def read(ctx, limit): ...             # as linhas mais novas, para a aba de dados
def count(ctx): ...                   # quantas linhas
```
Site que precisa de navegador (`runs: "browser"`): `with ctx.browser() as page:` devolve a página do Playwright com o login guardado. Veja `07-agentes.md`.
Regras: escrever duas vezes a mesma coisa dá o mesmo resultado; nome de tabela e coluna passam por aspas do próprio banco; a coluna `_v` (inteiro) é nossa.

## `racky/clean.py`
`TYPES`: id, text, name, email, phone, money, number, integer, percent, boolean, date, time, url, country, currency, document, json.
- `clean.value(tipo, valor, **opções)` e uma função por tipo: `money("R$ 1.249,90") → Decimal("1249.90")`, `date("23/12/26", day_first=True)`,
  `time(...)` sempre em UTC, `phone("(11) 98765-4321", country="BR") → "+5511987654321"`, `email(" ANA@Example.com ")`, `document` (CPF/CNPJ com dígito).
- Ambíguo não se adivinha: `money("1.234")` e `date("03/04/2026")` sem dica lançam `clean.Unclear` com o texto do que falta (`decimal=","`, `day_first=True`).
  Quem erra 1.234 por 1,234 estraga dinheiro. Vazio, "-", "N/A" e "null" viram None.
- `clean.pick(item, "customer.email | email")` lê o caminho; `clean.item(raw, fields) → (linha, faltando, trocas)`, com `trocas` = antes e depois para a tela.
- `clean.show(valor, "money"|"date"|"time"|"number"|None)` formata para gente. `clean.latest(rows, key, by)` tira repetidos ficando com o mais novo.

## `racky/checks.py`
`checks.row(rules, row) → [motivo...]` e `checks.whole(rules, rows, last) → [{"title", "state": "ok|bad", "text", "rows": [...]}]`.
Regras: `present`, `above`, `below`, `between`, `one_of`, `matches`, `type`, `unique`, `rows_at_least`, `rows_within` (percent, contra a última corrida
boa), `fresh` (hours), `total_within`. Linha: `present…type`. Conjunto: todas. Regra que não existe ou campo sem nome é erro na leitura, não na corrida.

## `racky/connect/signatures.py`
`verify(receives, request, secrets, now) → None ou lança Refused(motivo)`; comparação em tempo constante; corpo CRU; janela de tempo quando o app assina a hora.
`hello(receives, request, secrets) → resposta ou None` (Slack `url_verification`, Meta `hub.challenge` com `verify_token`, Microsoft `validationToken`).
Esquemas prontos: shopify, stripe, github, slack, hubspot (v3), meta (WhatsApp), google_channel, linear, twilio, `hmac` genérico, `token` (cabeçalho secreto), `basic`.
Vetores de teste e o que cada app faz ao falhar: nota `oauth-email.md`, seção de webhooks.

## `racky/connect/auth.py`
- Documento de uma conexão no cofre: `{"provider", "kind": "oauth|key|app", "account", "access_token", "refresh_token", "expires_at", "scopes",
  "client_id", "client_secret", "fields": {...}, "webhook_secret", "signed_in_at"}`.
- `access(connector, connection) → {"headers", "params", "values", "expires_at"}`: o que o código recebe. Nunca contém o token de renovação.
- `fresh(name, secrets, state, now)`: renova quando falta menos de 5 minutos, com trava, e grava o novo ANTES de usar; `invalid_grant` vira `SignInAgain`.
- `begin(provider, options, redirect) → {"url", "state", "verifier"}` e `finish(...)`: código com PKCE S256, `state` de 32 bytes que serve uma vez.
- `Loopback`: ouve em 127.0.0.1 porta 0 (e ::1 para a Microsoft), 5 minutos, fecha depois da primeira resposta válida, página final diz para fechar a aba.
- `providers.json`: um por provedor, com `title`, `logo`, `kind`, endereços, escopos, `rotates` (o token de renovação morre ao ser usado: não se copia
  do Mac para a nuvem, faz-se outro login), `client` (`own`: a pessoa cria o app dela; `steps`: os passos exatos com links) e `test`.
- `racky/connect/mcp.py`: cliente de servidor MCP remoto (HTTP com fluxo) com descoberta de OAuth e registro automático do cliente. É o caminho de um clique
  para os apps que têm servidor oficial, sem a pessoa criar app nenhum. Conector genérico `mcp` usa `tools/call`.

## E-mail como gatilho
Mesmo código nos quatro lugares, sem push: `library/gmail`, `library/outlook` e `library/imap` são conectores comuns com `asks: {"every": "1m"}`.
- A primeira vez só guarda a posição: e-mail velho não dispara nada (`config.start_from` pode pedir N dias).
- Filtro em `config`: `from` (com `*`), `subject`, `has` (texto), `folder`, `attachments` (extensões). O filtro vai na busca quando o app aceita e é
  conferido de novo aqui.
- Tabelas: `emails` (message_id, from_email, from_name, subject, received_at, text, attachments) e `attachments` (uma linha por linha do CSV ou XLSX, com
  `file`, `line` e as colunas do arquivo em `data`). Leitor de CSV e XLSX só com biblioteca padrão em `racky/connect/sheets.py`, com limite de tamanho.
- Posição: Gmail `historyId` (404 = refaz por data), Outlook `deltaLink` (410 = refaz), IMAP `UIDVALIDITY` + maior UID.
- O texto de um e-mail é dado: nunca vira instrução para um agente nem comando.
