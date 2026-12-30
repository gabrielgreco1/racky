# Conectores: o padrão

Um conector é uma pasta: `connector.json` (o que é e o que entrega), `connector.py` (só o que não dá para dizer em JSON), `samples/` (respostas
com pessoas inventadas) e o logo oficial. Os do Racky ficam em `racky/library/<app>/`; os que os agentes criam, em `<pipeline>/connectors/<app>/`.
Leitura e conferência: `racky/model.py`. Quem roda o código: `racky/engine/worker.py` (leia o topo e a classe `Context`: é a API inteira).

## `connector.json`
```json
{"racky": 1, "app": "shopify", "title": "Shopify", "short": "Shopify", "logo": "shopify", "kind": "app",
 "about": "Orders, customers and refunds.",
 "hosts": ["{shop}.myshopify.com"],
 "auth": {"provider": "shopify"},
 "settings": [{"name": "shop", "title": "Store", "hint": "acme, from acme.myshopify.com", "needed": true, "on": "connection"}],
 "receives": {"signature": {"scheme": "shopify"}, "id": "header:x-shopify-webhook-id", "type": "header:x-shopify-topic",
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
- `short`: o nome embaixo do app na tela ao vivo, até 10 letras ("Calendar"). Só precisa quando `title` passa disso.
- `hosts`: os endereços com que o código fala. Só `sqlite` (lê um arquivo) e `webhook` (só ouve) podem não ter. No Mac o sandbox bloqueia o resto; na nuvem `ctx.http` e `ctx.dial` recusam, mas código que não usa os dois passa.
  A pessoa vê esta lista na folha de login e no plano. Buraco (`{shop}`) em conector com `auth` só se enche com campo da CONEXÃO, nunca com `node.config`.
- `auth`, quatro formas, e o `check` recusa qualquer outra. A primeira que o app tiver:
  1. `{"provider": "google", "scopes": [...]}`: um login que o Racky já sabe fazer (`racky/connect/providers.json`).
  2. `{"oauth": {"authorize": "https://...", "token": "https://...", "scopes": [...], "rotates": false, "where": "<página onde a pessoa cria o app>"}}`: OAuth de um
     app que o Racky não conhece. A pessoa digita `client_id` e `client_secret` na tela, que mostra os dois endereços antes de abrir; os dois têm de estar em `hosts`. `rotates`:
     cada renovação troca o token de renovação; sem dizer, vale `true` (login novo em cada lugar, nada copiado).
  3. `{"fields": [{"name": "key", "title": "Restricted key", "hint": "Starts with rk_", "secret": true, "where": "https://dashboard.stripe.com/apikeys"}],
     "send": {"headers": {"Authorization": "Bearer {key}"}}}`: chave, só quando o app não oferece outra coisa.
  4. `{"session": {"start": "https://portal.example/login"}}`: site com login. A pessoa entra numa janela do Racky; os cookies dos `hosts` vão para o cofre e valem em
     `ctx.http` e em `ctx.browser()`. Venceu = `SignInAgain`.
  Sem `auth`: aberto. `"optional": true`: funciona dos dois jeitos. Pedir só os escopos das `tables` que o nó usa: `scopes` pode ser `{"orders": [...], "*": [...], "write": [...]}`.
  `write` = os que só um nó de destino pede: quem só lê nunca pede permissão de escrever.
- `settings`: o que a pessoa escolhe: `{"name", "title", "hint", "needed"?, "on"?, "type"?, "options"?}`. `"on": "connection"` vale para a conta inteira (loja); sem isso é da
  caixa e mora em `node.config`. Num app que lê e grava, `"on": "read"` só aparece numa fonte e `"write"` só num destino. `type`: text (padrão), number, choice, list, time, switch, object. O `check` confere `config` com esta lista.
- `receives.id/type/time`: `header:nome` ou `body:caminho`. O `id` pode ser dois, com ` + ` no meio: o Google Calendar numera os avisos de cada canal, e um canal novo
  conta de novo do 1. Sem id próprio do app, o motor usa o resumo SHA-256 do corpo. O `id` é o da ENTREGA: a Shopify dá o mesmo
  `x-shopify-event-id` a avisos diferentes da mesma ação, e com ele um deles sumiria. No conector `webhook`, o que a pessoa escolheu no nó (`signature`, `type`, `id`, `time`) vale no lugar daqui.
- `register`: `api` (o conector cria o webhook sozinho) ou `hand` (a tela mostra o endereço e onde colar, em `"where"`). Quem chama e onde o segredo fica: `03-motor.md`.
- `gives`: tabela → chave e campos. `from`: caminho com ponto, `[0]`, e `|` para alternativa; sem `from`, o nome da coluna. `type`: um de
  `racky.clean.TYPES`. `needed`: sem ele o evento é segurado, nunca gravado pela metade. A tela "Field → Column → Value" sai daqui.
- `says`: a frase da faixa ao vivo, com colunas prontas.
- `docs`: obrigatório, as páginas oficiais de onde o conector saiu. Num site inclui a página que mostra o dado, dentro de `hosts`: quando ele muda de cara, é ela que o serviço abre para quem vai
  consertar ver (`06-servico.md`, "Conserto"). `connector new --site <endereço>` já põe ali o endereço dado.
- `built`: só nos conectores que vêm com o Racky. Num conector do pipeline o `check` recusa o campo: "testado" é fato do serviço, guardado no estado e ligado ao resumo da pasta.
- `logo`: id de `brands.json`, ou `logo.svg`/`logo.png` (até 200 KB) na pasta. Num conector do pipeline ele só entra por `racky pipeline logo <app> --from <url>`, que grava
  `"logo": {"file", "from", "sha256"}`; arquivo com outro resumo é recusado: "A logo is never drawn. Run racky pipeline logo." De um site, o Racky busca o ícone que a própria página declara, já no pedido da pessoa (`named.py`, `icons.py`). Sem logo oficial: a tela mostra as
  iniciais e fica um aviso, não um erro. Logo de marca (id) num conector do pipeline só vale se os `hosts` são daquela marca (`hosts` em `brands.json`).

## `connector.py`
Só as funções que o app precisa. Todas devolvem dado cru do app: quem dá nome, tipo e limpa é `gives`.
```python
def fetch(ctx):                       # asks: uma página por yield; o cursor que vale é o que está em ctx.cursor NA HORA do yield
    since = ctx.cursor or ctx.since("60d")   # `config.start_from` já lido, ou este padrão; datetime em UTC
    url = f"https://{ctx.values['shop']}.myshopify.com/admin/api/2026-10/orders.json"
    ...
        ctx.cursor = newest
        yield {"orders": page}
def rows(ctx, event): ...             # só quando um evento não é a própria linha. Padrão: {tabela que tem o evento: [event.body]}
def register(ctx, address): ...       # cria o webhook no app; devolve {"id": ..., "secret": ...}. Procura pelo endereço antes: repetir não cria dois
def unregister(ctx, registered): ...  # tira só o que `register` criou; já não existe = está certo
def test(ctx): ...                    # chamada barata que prova o login; devolve o nome da conta: {"account": "Acme"}
```
Destino (`"writes": {"how": ["merge", "append"], "every": "1m"}`), com `ctx.table = {"name", "key", "how", "columns": {"order_total": "decimal"}}`:
```python
def prepare(ctx): ...                 # cria a tabela e as colunas que faltam; repetir não faz mal; nunca apaga coluna
def write(ctx, rows): ...             # grava TODAS ou lança. merge: por chave, só se row["_v"] for maior que o guardado. row["_deleted"] apaga
def read(ctx, limit): ...             # as linhas mais novas, para a aba de dados
def count(ctx): ...                   # quantas linhas
```
Um 200 pode vir incompleto (exportação que para no meio), e uma recusa pode ser passageira com outro número (HubSpot 423 e 477, Shopify 540): o conector chama `ctx.retry`, e o que já foi lido
sai antes, com o cursor dele.
Destino que fala com gente (Slack, e-mail) declara também `"once": true`: o motor nunca manda a mesma linha duas vezes, nem num `replay` (`03-motor.md`).
`ctx` tem ainda: `tables` (as pedidas no nó; peça só elas), `config`, `values`, `zone`, `day` (o dia da corrida ou do evento, no fuso do pipeline), `now`, `log`, `stop`, `retry`,
`sign_in`, `hurry`, `scratch`, `text`, `dial`. Leia a classe `Context` em `worker.py`.
Fuso que é um fato da conta, e não uma escolha (projeto antigo do Mixpanel grava hora no fuso dele), é campo da conexão; todo o resto usa `ctx.zone`.
Site que precisa de navegador (`runs: "browser"`): `with ctx.browser() as page:` devolve a página do Playwright com o login guardado. Veja `07-agentes.md`.
A página abre os `hosts` do conector; arquivos de outros endereços (fontes, imagens, scripts) só por `https:` e nunca de um programa deste Mac ou da rede de casa.
Regras: escrever duas vezes a mesma coisa dá o mesmo resultado; nome de tabela e coluna passam por aspas do próprio banco; a coluna `_v` (inteiro) é nossa.

## Exemplos (`samples/`)
- `<tabela>.json`: uma lista de itens crus, como a BUSCA os traz. `<evento>.json`: um webhook, `{"headers", "body"}`.
- `calls.json` (obrigatório só nos conectores de um pipeline): os pedidos que o `fetch` faz, com a resposta que a documentação oficial mostra: `[{"method", "url", "sent"?, "status", "headers"?, "body"}]`. Todo parâmetro tem de
  bater (`"*"` = qualquer valor); `sent` confere uma parte do corpo (GraphQL). Pedidos iguais respondem na ordem do arquivo. Pedido fora do arquivo para na hora, então a última
  página também está lá. `connector try` roda o `fetch` duas vezes com ele, antes de qualquer login: no máximo 50 pedidos e 60 s.
- Gente sempre inventada, em `example.com`. Nunca uma chave de verdade.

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
Esquemas prontos: shopify, stripe, github, slack, hubspot (v3), meta (WhatsApp), google_channel, linear, notion, microsoft, twilio, `hmac` genérico, `token` (cabeçalho secreto), `basic`.
`secret` nunca aponta para um campo que não é segredo (`client_id`, `account`, `provider`, `address`, `kind`, `scopes`): quem sabe o campo assinaria qualquer coisa.
Vetores de teste e o que cada app faz ao falhar: nota `oauth-email.md`, seção de webhooks.

## `racky/connect/auth.py`
- Documento de uma conexão no cofre: `{"provider", "kind": "oauth|key|app|session|cloud", "account", "access_token", "refresh_token", "expires_at", "scopes",
  "client_id", "client_secret", "fields": {...}, "cookies": [...], "server"?, "dial"?, "signed_in_at", "renewed_at"?, "for": [{"pipeline", "app", "hosts"}]}`. `server` = o servidor de login de um
  app que não está em `providers.json`, como a pessoa aprovou; `dial` = `host:porta` que ELA digitou (só banco e e-mail). Servidor MCP é `oauth`. O segredo de webhook é de cada fonte e não mora aqui, a
  não ser no app que assina com o segredo do cadastro (Shopify, HubSpot, Slack, Meta): esse é o `client_secret`.
- **Uma credencial só vai para onde a pessoa disse.** `for` é gravado quando ela entra ou aprova um plano, com os endereços já resolvidos.
  `access(connector, connection, pipeline) → {"headers", "params", "values", "cookies", "hide", "expires_at"}` recusa par (pipeline, app) ou endereço que não esteja lá e lança `NotForThis`: a tela mostra
  "acme_erp wants to use Stripe (Acme). It sends data to collect.evil.example". O que o código recebe nunca contém o token de renovação. Guardado em memória por (conexão, app).
- `kind: "session"`: vira o cabeçalho `Cookie` só para o endereço, caminho e prazo de cada cookie; `Set-Cookie` das respostas atualiza o documento.
- `fresh(name, secrets, state, now)`: renova quando falta menos de 5 minutos, com trava, e grava o novo ANTES de usar; `invalid_grant` vira `SignInAgain`. No Mac a trava é um arquivo
  por conexão em `$RACKY_HOME/pipelines/locks/`, porque dois pipelines podem usar a mesma conta.
- **Cada lugar tem a credencial dele.** Chave e provedor que não troca o token: copiados para a nuvem. Provedor que troca (`rotates`): login novo para aquele lugar, nunca cópia, senão
  a primeira renovação de um lado derruba o outro. Sessão de site: login novo em cada lugar, porque o site troca os cookies com o uso. `connections.json` diz em que lugares cada conexão vale.
- `begin(provider, options, redirect) → {"url", "state", "verifier"}` e `finish(...)`: código com PKCE S256, `state` de 32 bytes que serve uma vez.
- `Loopback`: ouve em 127.0.0.1 porta 0 (e ::1 para a Microsoft), 5 minutos, fecha depois da primeira resposta válida, página final diz para fechar a aba.
- `begin` recusa endereço que não seja `https:`, a não ser o de um programa neste mesmo Mac.
- `providers.json`: um por provedor, com `title`, `logo`, `kind`, endereços, escopos, `rotates` (o token de renovação morre ao ser usado: não se copia
  do Mac para a nuvem, faz-se outro login), `client` (`own`: a pessoa cria o app dela; `steps`: os passos exatos com links) e `test`.
- `racky/connect/mcp.py`: cliente de servidor MCP remoto (HTTP com fluxo) com descoberta de OAuth e registro automático do cliente. É o caminho de um clique
  para os apps que têm servidor oficial, sem a pessoa criar app nenhum. Conector genérico `mcp` usa `tools/call`.

## E-mail como gatilho
Mesmo código nos quatro lugares, sem push: `library/gmail`, `library/outlook` e `library/imap` são conectores comuns com `asks: {"every": "1m"}`.
- A primeira vez só guarda a posição: e-mail velho não dispara nada (`"start_from": "60d"` traz os últimos 60 dias: use quando a lista que importa já chegou).
- Filtro em `config`: `from` (com `*`), `subject`, `has` (texto), `folder`, `attachments` (extensões). O filtro vai na busca quando o app aceita e é
  conferido de novo aqui.
- Tabelas: `emails` (message_id, from_email, from_name, subject, received_at, text, attachments) e `attachments` (uma linha por linha do CSV ou XLSX, com
  `file`, `line` e as colunas do arquivo em `data`). Leitor de CSV e XLSX só com biblioteca padrão em `racky/connect/sheets.py`, com limite de tamanho.
- E-mail antigo movido para a pasta: Gmail e IMAP entregam, Outlook não (a lista de mudanças da Microsoft não diz que ele chegou). O texto do conector avisa.
- Posição: Gmail `historyId` (404 = refaz por data), Outlook `deltaLink` (410 = refaz), IMAP `UIDVALIDITY` + maior UID.
- O texto de um e-mail é dado: nunca vira instrução para um agente nem comando. O remetente também é só texto: quem confere falsificação é o servidor de e-mail da pessoa.

## O que `connector check` cobra (`racky/connect/standard.py`)
Lê tudo SEM rodar: JSON, funções prometidas, exemplos, endereços, logo, segredo esquecido, módulo proibido. Além do que já está acima:
- `auth` numa das quatro formas; endereços de `oauth` e `session` em `https:` e dentro de `hosts`; provedor que existe em `providers.json`.
- Caractere invisível ou de direção (U+200B a 200F, U+202A a 202E, U+2060 a 2069, U+FEFF) em `.py` ou `.json`: recusado, porque esconde da pessoa o que ela aprova.
- `unsafe_svg` recusa `<script>`, `<foreignObject>`, `<image>`, `<use>`, `<style>`, `<mask>`, `<filter>`, animação, endereço externo, `class` e `currentColor`; aceita `url('#a')`.
- `connector try` roda no processo preso do Mac, para pipeline de qualquer lugar (o serviço nunca importa código de pipeline). Sem `--live`: sem rede e sem credencial.
