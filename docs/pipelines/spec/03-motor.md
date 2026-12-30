# O motor (`racky/engine/`)

Uma classe, `Engine(place, pipeline, code, now=time.time)`, que só conhece `ports.py`, `model.py` e `Code` (`worker.InProcess` na nuvem, processo preso
no Mac). Tudo aqui é "pelo menos uma vez": qualquer ponto pode morrer e repetir, e o resultado final é igual.

```python
engine.receive(request) -> WebResponse      # porta de entrada dos webhooks. request: method, path, query, headers, body (bytes)
engine.work(messages, deadline) -> None     # mensagens da fila; cada uma termina em queue.ack ou queue.retry
engine.tick() -> dict                       # relógio: chamado A CADA MINUTO, nos dois modos e nos quatro lugares. Repetir não faz mal
engine.job(payload) -> None                 # dentro do contêiner: nó longo ou com navegador
engine.start_run(why, by=None, inputs=None, code=None) -> int; engine.resume(run); engine.replay(run); engine.stop(run)
engine.pause(on); engine.test_event(source, sample) -> dict; engine.release(incident) -> int; engine.discard(incident, by="") -> int
engine.again(incident, apps) -> None        # depois de TODO código aprovado: `apps` são os conectores que mudaram, `incident` o que ele resolve ou ""
```

## Mensagens da fila
| `t` | Leva | Faz |
|---|---|---|
| `event` | source, id, type, at, got, method, address, headers, query, body (ou `file`), n | trabalha um aviso |
| `poll` | source, slot | pergunta ao app |
| `rows` | source, file, got · `only` (linhas do arquivo) · `held`, `probe` | trabalha as linhas que uma busca trouxe |
| `stage` · `flush` | to, line, held · to | uma linha solta de novo · descarrega um destino |
| `node` · `arrive` | run, node · source, at | um nó de uma corrida · junta numa corrida o que chegou no minuto |
| `resume` | run, incident, rows | `release` soltou uma corrida parada: ela continua |
| `hook` | source, on, base, was | liga ou desliga o aviso no app; `was` = a versão que ainda tinha uma fonte que saiu do desenho |
| `newer` · `again` | source, held, who, since · incident, source, since | procura versão melhor do que espera · uma coluna voltou sozinha |

Toda mensagem leva `code`, a versão de quem mandou. `hook`, `flush`, `newer`, `again`, `resume` e as com `probe` não contam para o teto do dia; parado, só `hook` anda. `kit.later` (ainda não é a hora) manda uma mensagem NOVA;
só `retry` conta entrega. `opening.py` monta as que um lugar manda depois de criar (`opening`) e antes de apagar (`closing`).

## Receber (`receive`)
1. Caminho `/in/<source>/<chave de 32 caracteres>`: fonte desconhecida ou chave errada = 404 sem detalhe. Corpo acima de 1 MB (ou `limit`) = 413. `HEAD` só confirma o endereço.
2. `signatures.hello` responde o aperto de mão. `signatures.verify` recusa (401, ou o número que o app espera); recusas contam em `count` e não viram incidente. 5xx = falta algo do nosso lado, e o cartão da fonte diz.
3. Põe na fila com o corpo inteiro e SÓ ENTÃO responde 200. Se a fila falhar, 503: o app manda de novo.
4. **Pausado ou no teto do dia: continua respondendo 200, em todo lugar.** App que recebe erro desliga o webhook. Quem para é o trabalho: `work` guarda cada mensagem (corpo em `Files`, ficha em
   `held:paused`) e confirma, então ela não envelhece nem conta tentativa. `unpause`, ou a virada do dia, devolve tudo. O relógio não abre fonte nem corrida enquanto isso.

## O endereço no app
Cada fonte com webhook tem o segredo `webhook-<fonte>` = `{"key", "address", "secret", "registered", "events", "old"}`; a chave do endereço nasce na criação. `signatures` procura ali e, para o app que assina com o
segredo do próprio cadastro (Shopify, HubSpot, Slack, Meta), na conexão.
Depois de criar, e quando mudam o endereço ou os eventos pedidos (`tables`), vai um `hook` com `on: true`: o motor chama `register` lá, onde a credencial está, e guarda `id` e `secret`. A fonte só fica verde quando
chega o primeiro evento. `register: hand`: a tela mostra o endereço e onde colar.
Cadastro que vence (`expires_at`: Google Calendar e Airtable, uns 7 dias): um dia antes o relógio cadastra de novo. O segredo novo fica na frente e o antigo ainda vale; se o id mudou, o cadastro velho fica em `old` até `unregister` tirá-lo.
Ao apagar: `hook` com `on: false` para cada fonte ANTES de tirar a função, com prazo de 60 s. O que falhar aparece como sobra, com o link do app.

## Trabalhar um lote (`live.py`, `walk.py`, `desk.py`)
Mensagens da mesma fonte andam juntas quando dá; erro numa não estraga as outras.
1. `seen:<fonte>/<id>` com `put(ABSENT)` = `working`, com prazo. Já `done` = repetido: conta e descarta. Prazo vencido = assume. A terceira morte no mesmo evento vira incidente `crash`.
   O mesmo id com outras linhas (o id escolhido era o do pedido) é outro evento, `<id>~<resumo do que ele diz>`: nem some, nem apaga o cru do primeiro. O que só muda fora das linhas (`attempt_number`) é repetido.
2. O cru fica em `raw/<fonte>/<dia>/<id>.json` (sem cabeçalho de credencial); as páginas de uma busca, em `.jsonl` de até 500 linhas.
3. Linhas: `rows()` do conector ou o próprio corpo, só das `tables` do nó, depois `clean.item` com `gives` e `add`. Campo `needed` faltando = segura, com o motivo.
   Tudo numa página, ou num aviso, tem a mesma hora. Quando o mesmo registro sai ou volta no meio dela (`_deleted`), vale a posição: a cada vez a linha fica 2 milionésimos de segundo mais nova
   (`Intake._turns`), e cada arquivo de uma página, 1 milésimo mais novo que o de antes (`trace.APART`). Destino, `keep`, `known:` e `ctx.again` já comparam horas, então concordam sozinhos.
   A foto do `keep` nunca é mais velha que uma linha dela (`Keep._point`): é a hora da foto que vale para a linha que um passo monta do zero.
4. Uma busca que traz igual o que já trouxe passa em silêncio (`known:`), também se aquela linha está esperando. Com o registro duas vezes na página, quem diz se ela já passou é a última.
5. Fonte com `keep`: guarda as linhas antes de seguir. Depois os nós na ordem: `when` filtra, `code` transforma, `match` junta, `check` separa a linha ruim (segurada, as boas seguem).
6. Destino: junta com `row:<destino>/<chave>`, grava em `stage/<destino>/`, tenta descarregar.
7. **Uma gravação só, `batch/<lote>`, faz valer o lote inteiro**: `seen`, `feed`, o que ficou segurado, as mensagens e as contas. Quem morre antes dela não deixou nada; quem vem depois a termina.

**Evento de teste** (`test_event`): o mesmo caminho, com `State` e `Files` de rascunho por cima dos de verdade. Não deixa nada e não chama destino. `sample`: {"headers", "body", "query"?} de
um webhook, ou {tabela: [itens]}. Devolve {"stages": [{"node", "before", "after"}], "rows": {destino: [linhas]}, "texts": {destino: [texto]}, "alerts": [{"alert", "to", "text", "since", "wrong"?}], "changes": [...],
"trouble": {...} | null}: a linha que IRIA para a tabela e o texto que IRIA para o Slack.
**A frase da faixa** (`Live.say`): a de `says` para o tipo do evento, ou para a tabela; sem ela, o tipo; quando o tipo é só o nome da tabela, "Order 5931". Várias linhas = "12 rows".

## A linha guardada (`rows.py`): o que faz "mesma pessoa, uma linha" funcionar
`row:<destino>/<chave>` guarda a última palavra de cada REGISTRO de cada app sobre cada coluna, com a hora: `{"row", "v", "deleted", "trace", "from", "said", "under", "gone", "heard"?, "new"?, "out"?, "same_as"?}` (o topo do arquivo diz cada
uma). A linha mostra a palavra mais nova que não está vazia. Então: evento atrasado ou repetido não muda nada; repetir o que já tinha dito não é corrigir: a hora de uma palavra é a de quando o app a mudou, também quando outro registro do mesmo app diz o mesmo (`heard` lembra 4 repetições); coluna que não veio não muda; None só apaga o que o MESMO registro disse; e a ordem de chegada não importa, em
qualquer destino. Lembra 3 registros de cada tabela por coluna e 50 apagados; se nem assim cabe no documento (uma pessoa em cem tabelas), esquece as palavras que demorariam mais a aparecer de novo, e a linha não muda. Grava com `expect` e repete em `Conflict`. `v` sobe a cada mudança e nunca é menor que a hora em milissegundos: criar de novo em cima da mesma tabela continua
gravando por cima. Nada mudou = não descarrega. Num destino `append` só há `{"row", "at", "turn"}`, por 30 dias.
`match:<nó>/<coluna>:<valor>` → id. Nenhum valor conhecido = id novo (`c_` + 16 letras). Um = usa. Dois ids na mesma linha = as duas pessoas são a mesma: fica o mais antigo, o outro vira apelido (`{"same_as": id}`), a linha dele é
dobrada para dentro e apagada no destino. `@<fonte>.<tabela>:<registro>` lembra de quem é cada registro, para quem troca de e-mail e para o que é apagado.

## Fonte guardada (`keep.py`)
A linha atual de cada `key`, a mais nova pela hora do evento. Uma ficha só para todas as fontes, `keep/all` = `{"v", "sources": {fonte: {"file", "rows", "at"}}}`, e as linhas em `keep/<fonte>/<sorteio>.json.gz`, arquivo que nunca
muda: ler o `State` por linha custaria dólares por dia. `v` põe as fotos em ordem: um caminho usa uma foto do começo ao fim, grava o que trouxe ANTES de olhar, e entre duas contas da
mesma linha fica a da foto mais nova, também em `runs`. O que foi apagado no app sai das linhas que um passo montou do zero. Quando outra fonte guardada tem uma linha viva com a mesma chave (a entrega do
pedido que a loja apagou), ela passa de novo pelo passo: se ele ainda faz a linha, ela fica; se não faz, sai. Fora isso um apagado não acorda o passo: um nome ou um total já calculado com ele fica até aquela linha ser calculada de novo. `ctx.rows("<fonte>")` devolve todas, em `live` e em `runs`. Teto: 200.000 linhas ou 100 MB; passou, vira incidente que diz para juntar no banco.

## Uma linha que volta num dia marcado (`dates.py`, `ctx.again`)
"Este pedido está atrasado" muda com o relógio, e nada chega naquele dia. `ctx.again(quando)` num passo pede a mesma linha de novo; `ctx.again(quando, linha)` diz qual, num passo de `rows` ou para uma de `ctx.rows()`
(a fonte dela tem de estar no `after` do passo). `quando` = hora, ou dia, que só passa quando o seguinte começa no `zone` (a conta de `passed`). Só em `live`: em `runs` o passo recusa e diz o que fazer, que é olhar todas as linhas guardadas a cada corrida.
- **Um encontro por (passo, linha)**: vale o que o passo marcou na última vez que a linha passou; se não marcou, ela não volta. Duas datas na mesma vez = a primeira. Vazio ou passado não faz nada; o mais perto é daqui a 60 s, então um passo
  que sempre marca não vira laço. Um aviso atrasado não marca por cima do mais novo. A linha que parou no caminho não marca: ela ainda vai passar.
- `again:<passo>/<linha>` = o último encontro (o topo do arquivo diz cada campo), `when:<passo>/<hora>-<linha>` = a ficha do tempo. Gravados depois de `stage/` e antes de o lote valer; refeitos, dão no mesmo.
- **Quando vence**, o relógio manda páginas de até 100 linhas (`raw/<passo>/<dia>/wake-*.jsonl`, mensagem `rows` com `source` = o passo), até 2.000 linhas por minuto e só 500 se já há mais de 50 mensagens esperando: dez mil à meia-noite levam uns
  cinco minutos, e os avisos do dia passam no meio. Daí em diante é uma página como as outras: repete, segura, espera a pausa e conta para o teto do dia (uma por página). Não conta como linha que chegou, nem aparece na faixa.
- **Volta a linha de agora.** Da fonte com `keep`, e de uma tabela antes do passo, ela é lida de lá: a que o app apagou não volta. De uma fonte sem `keep`, ou com outro passo no meio, a ficha leva uma cópia da última versão que o passo recebeu (cada linha que passa por ele, por 30 dias,
  até 290 KB): recusar obrigaria a ligar `keep` por causa de uma data, e a cópia dá o mesmo resultado, porque versão nova e apagado também passam pelo passo.
- **Não é palavra nova do app**: a linha volta com o `_at` dela, então o que outro app corrigiu depois fica. As colunas que o passo calcula ganham das de antes pela foto (`Walk.seen`), que numa volta é a hora marcada. `ctx.day` é o dia de hoje.
- **Quem só acrescenta** (um canal) recebe cada versão da linha uma vez: a volta só manda para o que ainda não a recebeu, como um `when` que começou a valer. Para isso, num passo de `rows`, a linha de um registro que entrou uma vez e saiu uma vez tem o
  nome da que entrou, e não um tirado do conteúdo.
- O passo que saiu do pipeline leva as datas dele. O que deixou de chamar `ctx.again` recebe as que já estavam marcadas, uma vez cada. Um passo que nunca chama não paga nada: o motor procura `.again` no arquivo dele e nos auxiliares.
- `test` leva o relógio às 12 primeiras datas da história e diz o que cada uma mudou.

## Descarregar (`flush`)
Trava `lock/flush:<destino>` com prazo. Lê `stage/<destino>/` na ordem, fica com o maior `_v` de cada chave, `prepare` se surgiu coluna, `write`, soma `count/dest:<destino>`, manda os nós seguintes (um aviso no Slack só sai do que
foi gravado), apaga os arquivos. Morreu depois do `write`: repete, e `_v` faz a repetição não mudar nada. Destino fora do ar: os eventos continuam entrando, a tela diz "waiting for BigQuery", tenta de novo em 30 s até 15 min.
Ritmo: `writes.every` do conector (Postgres e SQLite na hora; BigQuery 1 min, um passo mais devagar a cada 100.000 linhas, no máximo 1 h).
Tabela pronta (`ready`) é só a que `prepare` deixou pronta: uma volta sem linhas não conta. Recusou uma linha: fica segurada a LINHA para aquele destino, não o evento, e `release` manda só ela. 12 recusas sem nenhum acerto = o problema é o destino, um incidente só.

**Destino que fala com gente** (`writes.once`): `_v` protege tabela, não protege pessoa. Antes de enviar, `sent:<destino>/<resumo>` com `put(ABSENT)`, por 90 dias. Resumo = chave e `v` da linha em `live`; número da corrida ORIGINAL e
linha em `runs` (`replay` guarda `origin`). Já existe = não envia. O app recusou = apaga a marca e tenta de novo. Morreu no meio = não repete, e o feed diz "May not have been sent". Um conector que estourou o tempo confere
ele mesmo se a mensagem saiu, como o Slack. Arquivo com caminho fixo (S3) não usa isto: gravar por cima é o certo.

## Erros
| Tipo (`worker`) | O que o motor faz |
|---|---|
| `retry` | a mensagem volta com espera 30 s, 1, 2, 4, 8, 15 min (ou o que o app pediu). Depois de 8 vezes, segura |
| `sign_in` | a fonte fica `needs_sign_in`; nada se perde: webhook segue guardando, a pergunta para de insistir; volta sozinha depois do login |
| `stop`, `bug` | segura na hora: não adianta repetir |

Segurar = `incident` (um por nó + assinatura do erro: arquivo, linha, tipo) com contagem, primeira e última vez e exemplos, e uma ficha em `held:<incidente>`. O resto continua. A mesma página pode esperar por dois motivos, e
cada um sai sozinho. A ficha diz o que é antes de alguém abrir o arquivo:
```
de uma fonte     {"source", "file", "only", "at", "why", "id", "batch", "feed", "title": "Order 5931, Order 5932 and 4 more", "names": [[linha, nome], ...até 10], "records", "rows", "counted"}
de uma corrida   {"run", "source", "file", "only", "rows", "at", "why", "title"}   a que uma chegada abriu e parou, em `run-<N>`: o que ela trouxe espera nela,
                 uma vez só mesmo que dois galhos parem (`held` na ficha da corrida diz por qual)
de um destino    {"to", "line", "rows", "at", "why", "id"}          parado, ou aviso que não cadastrou   {"message", "rows", "at", "why"?}
```
- `release(incidente)` devolve todos à fila; `discard(incidente)` joga fora, com registro de quem mandou. O lote que solta linhas seguradas soma os números na hora, sem esperar os 2 s.
- **Sai sozinha** (`newer.py`, só em `live`) quando o app manda uma versão mais nova do mesmo registro, que diz tudo que a outra dizia e chega às tabelas dela, ou para pelo mesmo motivo (aí é ela que espera). Mesma hora = dúvida, fica.
  O que espera código ou login (`bug`, `crash`, `sign_in`) nunca sai assim: é com ele que o conserto é provado. `waits:<fonte>/<registro>` = `{"held": [...]}` diz onde cada um espera; `waits:<destino>/<chave>`, a linha recusada.
- **A fila do lugar nunca desiste antes do motor.** `deliveries` conta também quando `retry` grava a mensagem de novo (vai em `tries` dentro dela), e a fila morta só recebe depois de 20. O relógio lê `queue.dead` a
  cada 10 minutos e abre o incidente `dead-letters`; `release` chama `redrive`.

**O app mudou o que manda** (`shape.py`). `shape:<fonte>/<tabela>` conta a presença de cada campo de `gives`, e um que sempre vinha e some vira incidente `shape`, "Shopify stopped sending
total_price", com os campos novos de valor parecido. Nada para: as linhas são gravadas sem ele. (Campo `needed` não entra: a linha já fica segurada.)
- Quem diz se um campo veio é a LEITURA inteira (um aviso, ou tudo que uma busca trouxe), nunca cada linha: pedido novo não tem data de envio, e enquanto outro da mesma leitura tem, nada
  sumiu. Sumiu = vinha em 98% (de 20 ou mais) e faltou 5 seguidas (um aviso é uma, cada 5 linhas de uma busca também); ou a lista é a mesma de antes e mais da metade das linhas o tinha; ou veio 5
  vezes de um jeito que não dá para ler.
- Só conta registro diferente, na ordem em que chegou. A primeira busca é a história do app: serve para saber que um campo falta às vezes, nunca que vem sempre.
- O aviso que veio sem o campo fica anotado em `held:`. O que uma busca trouxe não precisa: o app é perguntado de novo desde o primeiro que faltou (corrida com `why: "again"` em `runs`).
- O incidente fecha com um conserto aprovado, quando a pessoa diz que o campo pode faltar (`discard`: "It can be empty"), ou quando ele volta. Voltou sozinho = `back`: não há código que traga
  o que não veio, então o app é perguntado de novo; se só ele manda, os avisos continuam anotados para a pessoa saber, e ela só tem "Leave them as they are".
- Um conserto num conector pergunta de novo por TODOS os campos que faltam naquele app, e solta os outros incidentes dele. Em `runs`, a fonte de um destino `append` não é relida: dobraria linhas.
- O que uma caixa que saiu do pipeline segurava continua guardado, e as telas não falam mais dele.

Linha, log e erro que saem do `worker` passam por um filtro que troca valor de segredo por pontos. Evita acidente; quem segura vazamento é a lista de endereços.

## Onde uma fonte parou
`cursor/<fonte>` = `{"cursor", "at", "pages", "past", "first", "read"}`: `read` = as páginas de uma pergunta que morreu antes de contar o que trouxe; `past` guarda um cursor por dia, por 30 dias, e é dele que sai "perguntar de novo
desde"; `first` = a primeira busca não acabou; `pages` = o resumo das últimas páginas, para uma repetida não andar. Em `runs` o cursor de uma corrida fica em `cursor/<nó>@<corrida>` e só vale quando ela termina.

## Corridas (`runs`)
- Leitura do `State` que falha é repetida até 3 vezes ali mesmo, dentro do tempo do trabalho; gravação nunca. Um nó em que o lugar falhou 24 vezes ao longo de 6 horas, ou recusou 8, para a corrida com "could not save its work"; nada se perde e `resume` continua.
`run/<mais novo primeiro>` = `{"id", "why": schedule|arrival|person|replay|again|test, "by", "state": running|done|failed|waiting|stopped, "day", "at", "started", "ended", "code", "sha256", "origin",
"note", "inputs", "nodes": {id: {"state": wait|ready|running|done|failed|skipped, "tries", "turn", "started", "seconds", "rows", "files", "note", "error"}}}`. Número em `meta/runs` com `add`.
Mensagem `node`: marca `running` com `expect`, faz, guarda a saída em `runs/<id>/<nó>/<vez>-0001.jsonl` (pedaços de até 5 MB), marca `done`, solta os próximos.
Passo de linha roda aos pedaços; passo que pede `rows` recebe tudo. `check` ruim para ANTES do destino. Destino recebe `_v` = a hora dos dados da corrida em milissegundos (num `replay`, a da original).
Se antes dele há pessoas (`match`) ou uma fonte com aviso, não: um aviso atrasado abre uma corrida mais nova que a do certo. Aí vale a hora de cada linha contra a que `row:<destino>` já ouviu, como em `live`.
O que cada nó tem a contar fica em `told/<corrida, nó e vez>` até alguém somar, e não na ficha da corrida: a de 35 fontes passaria do teto de um documento.
Numa busca em que o mesmo registro veio em duas páginas (a lista mudou enquanto era lida) fica a última; sem chave, ficam todas.
`resume`: os nós prontos ficam, o que falhou volta a `ready`. Falhou com o código velho logo depois de um novo entrar = continua sozinha já com o novo. `replay`: corrida nova com os arquivos das fontes daquela. Corrida parada há mais tempo que o `timeout` do nó: o relógio marca o nó como falho e conta uma
tentativa. Fonte com `start` em `runs`: cada chegada (ou lote do mesmo minuto) abre corrida, e cada corrida só leva chegadas de um dia e até 100 KB de `inputs`; o resto abre outra.
**O dia de uma corrida** é o do horário (ou da chegada) que a abriu, no `zone` do pipeline. Chega em `ctx.day`, igual em todos os nós; `resume` e `replay` usam o da original. `{date}` e colunas como `collected_on` saem
dele, então repetir no dia 30 a corrida do 23 corrige o 23. `ctx.now` continua sendo a hora de verdade. Em `live`, `ctx.day` é o dia do evento. `count day:<data>` e o teto viram à meia-noite do mesmo fuso.
Para consertar uma fonte depois ficam as 3 últimas respostas cruas da última corrida boa e da que falhou, até 1 MB cada: `runs/<id>/<nó>/answers/<1..3>.json` = {"method", "url", "status", "body", "cut"?, "sent"?}, a forma de
`samples/calls.json`, sem o que assina o pedido. `runs/<id>/<nó>/evidence/` tem page.png, page.html e requests.json de uma página que falhou. `answers/<fonte>` = {"good", "bad"} diz quais corridas olhar.

## Relógio (`clock.py`)
É ele que pergunta às fontes com `start`, devolve o que está em espera, descobre job morto, descarrega e cobra horário. Quem decide a hora é `Timing.slots`, com o fuso do pipeline, nunca o agendador da nuvem.
Nada para fazer = 3 leituras do `State` e volta, sem abrir o código do pipeline; `meta/health` diz até quando, no máximo 10 minutos.
Cada horário vira `slot/<fonte>@<hora>` com `put(ABSENT)`, então nunca dispara duas vezes, nem com dois relógios. Horários perdidos (Mac fechado, nuvem parada) viram UMA execução, com a
nota "Missed 3 times". Nada espera mais de um dia: uma hora marcada mais longe do que isso foi marcada com a data do Mac adiantada, e não vale. Depois: flush pendente, trabalho travado, jobs mortos, fila morta, `tidy`, avisos.
No fim de cada `work` e `tick` que mudou alguma coisa, soma 1 em `meta/now`: é a única ficha que as telas olham de tempos em tempos.
`start.sweep()`, ao ligar: apaga da pasta temporária os rascunhos (`racky-step-*`) de um processo que morreu, com mais de 15 minutos.

## Avisos (`alerts`)
Nunca varre a tabela. Ao gravar uma linha no destino de `from`, o motor calcula se o aviso já vale ou QUANDO vai valer se nada mudar (`passed`), e guarda `due:<aviso>/<hora>-<chave>`; a versão nova da linha troca a ficha
antiga. O relógio lê só o que venceu e confere a linha de novo. `alert/<aviso>/<chave>` = `{"k", "v", "row", "since", "told"?}`: uma vez por linha, e volta a poder avisar quando a condição deixar de valer. Uma volta por vez
(`lock/alert:<aviso>`, `alert/<aviso>`), no máximo uma a cada `every`. Aviso novo num pipeline antigo lê a tabela guardada uma vez, e o que já valia sai junto. Aviso que sai por um destino leva chave própria, nunca a da linha:
senão o `once` o tomaria por repetido.
Cada um entra em `notice/<mais novo primeiro>` = {"alert", "node", "text", "count", "at", "since"}, que a tela mostra e o app transforma em notificação. `since` = quando passou a valer, ou null se não se sabe: o Mac estava
fechado, e o aviso diz desde quando. Mais de 5 linhas = uma mensagem só: `count` é quantas, e o texto tem uma linha para cada: "8 alerts", os três primeiros e "and 5 more". Na lateral fica só a primeira linha.

## Trocar o código com o pipeline no ar (`swap.py`)
- `meta/code = {"version", "sha256", "commit", "at", "by", "why"}` é a única verdade sobre o código que roda, nos quatro lugares. Quem grava, na criação e num conserto aprovado, é
  `swap.publish`: primeiro `code/<versão>.zip`, por último a ficha. `RACKY_VERSION` só vale se a ficha não existir. Gravada com `expect`: quem chegou depois refaz.
- O motor confere a ficha a cada 20 s, antes de cada corrida e quando chega mensagem com outro `code`; baixa, confere o SHA-256 inteiro e passa em `model.load` antes de valer. Falhou: segue na versão anterior e abre
  o incidente `new-code`. Cada versão abre na própria pasta, e um arquivo auxiliar (`import helpers`) é sempre o da mesma versão e do mesmo conector.
- Do pacote, a troca usa só `pipeline/`, os conectores do Racky que ele traz e `pipeline/packages/`. Mudou o motor = plano.
- `fix.approve` grava a ficha e só depois solta os segurados: eles nunca passam de novo pelo código velho.
- Uma corrida usa `run.code` do começo ao fim, mesmo que a versão mude no meio; `resume` passa para a versão atual.

## Mudar de lugar (`move.py`)
`copy(from_place, to_place, say)`: com os dois pausados, leva tudo que está marcado "vai" no mapa abaixo, de forma repetível, e confere a contagem de cada parte.
Sem isso todo cliente ganharia id novo e apareceria duas vezes. `copy` recusa enquanto houver mensagem na fila ou corrida no meio, e depois que o lugar novo foi ligado (`meta/moved` o marca como cópia até lá). Lança `PlaceError` com uma frase
para a pessoa, e `Unavailable` quando é só tentar daqui a pouco. Um pipeline parado pelo teto do dia muda com o teto dele: no velho a pausa vira a da mudança, senão ele acordaria à meia-noite ao lado do novo.
**O que ainda chega ao endereço antigo** (há app em que só a pessoa troca o endereço): o velho, pausado, guarda; `late(from_place, to_place) -> int` leva para a fila do novo, e `seen:` não deixa nada contar duas vezes. Quem
chama, e quando, está em `06-servico.md`.

## Mapa do estado (`State`)
Parte com `:` tem uma por nó, incidente ou aviso. "Vai" = `move.py` leva para o lugar novo.
| Parte | O que é | Vive | Vai |
|---|---|---|---|
| `row:` `match:` `known:` `columns:` `shape:` `keep` `cursor` `inbox:` `source` `node` | o que se sabe: linhas, pessoas, última versão de cada registro, colunas, campos, fotos, onde parou, chegadas por juntar, estado e cartão de cada fonte e nó | sempre | vai |
| `again:` · `when:` | o que cada passo marcou para olhar de novo · a mesma coisa na ordem do tempo | até a data, e 30 dias · até a data | vai |
| `seen:` · `sent:` | já trabalhei · já mandei | 30 · 90 dias | vai |
| `incident` · `held:` · `waits:` | o que quebrou · o que espera · onde cada registro espera | 180 dias, e nunca some segurando alguma coisa · até sair · 90 dias | vai |
| `alert` `due:` · `notice` | avisos | enquanto valem · 30 dias | vai |
| `count` | `total`, `dest:<id>` · `day:<data>` · `used:<data>` (teto) | sempre · 400 dias · 3 dias | vai |
| `feed` · `trace` | a faixa ao vivo · o caminho de cada linha | 30 · 90 dias | fica |
| `run` · `active` `answers` | corridas · as que andam, onde estão as respostas para um conserto | 90 dias, como os arquivos delas · sempre | fica |
| `told` | o que um nó de uma corrida contou | até somar | fica |
| `batch` `counted` `slot` `job` | lote por somar, o que já foi somado, horário já disparado, trabalho longo | até somar · 30 dias | fica |
| `lock` `sign-in` | `flush:` `later:` `poll:` `hook:` `write:` `arrive:` `alert:` `count` `sign-in/` · quem precisa entrar | com prazo · até entrar | vai, menos `poll:` `hook:` `sign-in/` |
| `meta` | `code` `paused` `runs` `schedule` `health` `now` `moved` `app` `auto_fix` | sempre | `runs` `schedule` (e o serviço leva `auto_fix` e `paused`) |
| `fix` | um conserto na nuvem, por incidente (`08`) | 30 dias | fica |
| `check` · `later` `dead` | a prova da Azure e do Google depois de publicar · a fila do Google | 1 dia · até andar | fica |

O que um conserto na nuvem (`08`) gastou soma em `count day:<data>`, `repair_usd`, em dólares, no dia em que começou. Escrito e testado com um modelo de mentira e nuvens de mentira; ainda não rodou numa nuvem de verdade. Arquivos: `raw/` e `runs/` (90 dias), `logs/<dia>/` (30 dias), `stage/` e `keep/` (enquanto valem), `queue/` (mensagem grande), `code/<versão>.zip` (as 10 últimas).
Rastro: cada linha carrega `_trace` = chaves de `trace` com método, endereço sem query, status, segundos, hora e quem coletou. É a tela "Where this row came from".
