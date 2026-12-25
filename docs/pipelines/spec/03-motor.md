# O motor (`racky/engine/`)

Uma classe, `Engine(place, pipeline, code, now=time.time)`, que só conhece `ports.py`, `model.py` e `Code` (`worker.InProcess` na nuvem, processo preso
no Mac). O código da nuvem e do Mac é o mesmo. Tudo aqui é "pelo menos uma vez": qualquer ponto pode morrer e repetir, e o resultado final é igual.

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
`{"t": "event", "source", "id", "type", "at", "headers", "query", "body"}`, `{"t": "poll", "source", "slot"}`, `{"t": "rows", "source", "file", "from"}`,
`{"t": "flush", "to"}`, `{"t": "stage", "to", "line"}`, `{"t": "node", "run", "node"}`, `{"t": "hook", "source", "on", "base"}`, `{"t": "arrive", "source", "at"}` (junta o que
chegou no minuto numa corrida), `{"t": "newer", ...}` (procura versão melhor do que espera), `{"t": "again", "incident", "source", "since"}` (uma coluna voltou sozinha). `hook`,
`flush`, `newer` e `again` não contam para o teto do dia. Toda mensagem leva `"code"`: a versão de quem mandou.
`racky/engine/opening.py` monta as que um lugar manda depois de criar (`opening`) e antes de apagar (`closing`).

## Receber (`receive`)
1. Caminho `/in/<source>/<chave de 32 caracteres>`: fonte desconhecida ou chave errada = 404 sem detalhe. Corpo acima de 1 MB (ou `limit`) = 413.
2. `signatures.hello` responde o aperto de mão. `signatures.verify` recusa com 401; recusas contam em `count` mas não viram incidente.
3. Põe na fila com o corpo inteiro e SÓ ENTÃO responde 200. Se a fila falhar, 503: o app manda de novo.
4. **Pausado ou no teto do dia: o endereço continua respondendo 200, em todo lugar.** App que recebe erro desliga o webhook. Quem para é o trabalho: `work` guarda cada mensagem
   (corpo em `Files`, ficha em `held:paused`) e confirma, então ela não envelhece na fila nem conta tentativa. `unpause`, ou a virada do dia, devolve tudo. O relógio não abre
   fonte nem corrida enquanto isso.

## O endereço no app
Cada fonte com webhook tem o segredo `webhook-<fonte>` = `{"key", "address", "secret", "registered", "events"}`; a chave do endereço nasce na criação. `signatures` procura o segredo
ali e, para o app que assina com o segredo do próprio cadastro (Shopify, HubSpot, Slack, Meta), na conexão. Uma conexão pode servir a duas fontes: uma não apaga o segredo da outra.
Depois de criar, e quando mudam o endereço ou os eventos pedidos (`tables`), o serviço manda `hook` com `on: true`: o motor chama `register` lá, onde a credencial está, e guarda `id` e
`secret`. A fonte só fica verde quando chega o primeiro evento. `register: hand`: a tela mostra o endereço e onde colar.
Cadastro que vence (`expires_at`: Google Calendar e Airtable duram uns 7 dias): um dia antes o relógio cadastra de novo. O segredo novo fica na frente e o antigo ainda vale, e, se o id mudou, o motor chama
`unregister` com o cadastro ANTIGO. Assim nenhum evento se perde e nenhum chega em dobro para sempre.
Ao apagar: `hook` com `on: false` para cada fonte ANTES de tirar a função, com prazo de 60 s. O que falhar aparece como sobra, com o link do app.

## Trabalhar um evento
1. `seen:<source>/<id>` com `put(ABSENT)`: `working` com prazo. Já `done` = repetido: conta e descarta. `working` vencido = assume.
2. Guarda o cru em `raw/<source>/<dia>/<id>.json` (sem cabeçalho de credencial).
3. Linhas: `rows()` do conector ou o próprio corpo, só das `tables` do nó, depois `clean.item` com `gives` e `add`. Campo `needed` faltando = segura o evento com o motivo.
4. Fonte com `keep`: atualiza as linhas guardadas (abaixo) antes de seguir.
5. Passa pelos nós na ordem: `when` filtra, `code` transforma, `match` junta, `check` separa a linha ruim (vai para "segurada" com o motivo, as boas seguem).
6. Destino: junta com o que já existe em `row:<destino>/<chave>` (veja abaixo), grava em `stage/<destino>/`, tenta descarregar.
7. Marca `seen` como `done`, escreve o `feed`, soma `count`.
Várias mensagens da mesma fonte entram juntas no mesmo passo quando dá. Erro numa não estraga as outras.

**Evento de teste** (`test_event`): o mesmo caminho, sem deixar nada. Usa `State` e `Files` de rascunho por cima dos de verdade: lê o que existe, grava só no rascunho, some no fim.
Sem `seen`, `count`, `feed` nem incidente; nenhum destino é chamado. Dois cliques seguidos dão a mesma resposta.
`sample`: {"headers", "body", "query"?} de um webhook, ou {tabela: [itens]} de um `fetch`. Devolve {"stages": [{"node", "before", "after"}], "rows": {destino: [linhas]}, "texts":
{destino: [texto]}, "alerts": [{"alert", "to", "text", "since", "wrong"?}], "changes": [...], "trouble": {...} | null}: a linha que IRIA para a tabela e o texto que IRIA para o Slack.

## A linha guardada: o que faz "mesma pessoa, uma linha" funcionar
`row:<destino>/<chave>` = `{"row", "from": {coluna: [fonte, hora]}, "v": n, "trace": {fonte: evento}, "deleted"}`. Para cada coluna que chega:
grava se a hora do evento for igual ou mais nova que a guardada PARA AQUELA COLUNA. Coluna que não veio não muda; None apaga o valor. Grava com
`expect` da versão lida e repete em `Conflict`. `v` sobe a cada mudança; nada mudou = não descarrega. Assim evento fora de ordem, repetido ou vindo de
outro app nunca apaga dado bom, em qualquer destino.
`match`: `match:<nó>/<coluna>:<valor>` → id. Nenhum valor conhecido = id novo (`c_` + 16 letras). Um conhecido = usa. Dois ids diferentes na mesma
linha = as duas pessoas são a mesma: fica o mais antigo, o outro vira apelido (`{"same_as": id}`), a linha dele é dobrada para dentro e apagada no
destino. Cada passo repetível; teste com 8 processos ao mesmo tempo.

## Fonte guardada (`keep`)
As linhas atuais, uma por `key`, com a mais nova ganhando pela hora do evento. Moram em ARQUIVO (`keep/<fonte>/`), com uma ficha pequena no `State` que diz qual vale: nunca uma leitura
de `State` por linha, senão uma lista de 10.000 preços custaria dólares por dia. Quem já leu aquela versão usa a memória. `ctx.rows("<fonte>")` devolve todas, em `live` e em `runs`.
Teto: 200.000 linhas ou 100 MB; passou, vira incidente que diz para juntar no banco. Meta: 1.000 eventos por dia contra 10.000 linhas guardadas custa menos de US$ 0,10 por mês.

## Descarregar (`flush`)
Trava `lock/flush:<destino>` com prazo. Lê `stage/<destino>/` na ordem, fica com o maior `_v` de cada chave, `prepare` se surgiu coluna, `write`, soma
`count/dest:<destino>`, manda os nós seguintes (um aviso no Slack só sai do que foi gravado), apaga os arquivos. Morreu depois do `write`: repete, e
`_v` faz a repetição não mudar nada. Destino fora do ar: os eventos continuam entrando, a tela diz "waiting for BigQuery", tenta com espera crescente.
Ritmo: `writes.every` do conector (BigQuery 1 min, crescendo com o tamanho da tabela; Postgres e SQLite na hora).
Quando quem falha é o destino, o que fica segurado é a LINHA para aquele destino, não o evento: `release` manda só o que faltou.

**Destino que fala com gente** (`writes.once`): `_v` protege tabela, não protege pessoa. Antes de enviar, `sent:<destino>/<resumo>` com `put(ABSENT)`, por 90 dias. Resumo = chave e `v` da
linha em `live`; número da corrida ORIGINAL e linha em `runs` (`replay` guarda `origin`). Já existe = não envia. O app recusou = apaga a marca e tenta de novo. Morreu no meio = não
repete, e o feed diz "May not have been sent". Um conector com `writes.once` que estourou o tempo confere ele mesmo se a mensagem saiu antes de mandar de novo, como faz o Slack.
Arquivo com caminho fixo (S3) não usa isto: gravar de novo por cima é o certo.

## Erros
| Tipo (`worker`) | O que o motor faz |
|---|---|
| `retry` | a mensagem volta com espera 30 s, 1, 2, 4, 8, 15 min (ou o que o app pediu). Depois de 8 vezes, segura |
| `sign_in` | a fonte fica `needs_sign_in`; nada se perde: webhook segue guardando, a pergunta para de insistir; volta sozinha depois do login |
| `stop`, `bug` | segura na hora: não adianta repetir |
Segurar = `incident` (um por nó + assinatura do erro: arquivo, linha, tipo) com contagem, primeira e última vez e exemplos; o evento vai para
`held:<incidente>/<chave>`. O resto do pipeline continua. `release(incidente)` devolve todos à fila depois do conserto; `discard(incidente)` joga fora, com registro de quem mandou.
**A fila do lugar nunca desiste antes do motor.** `deliveries` conta as entregas da mensagem INTEIRA, também quando ela é gravada de novo para esperar (vai em `tries` dentro dela), e a
fila morta só recebe depois de 20. O relógio lê `queue.dead`, transforma em incidente, e `release` chama `redrive`.
Uma ficha segurada tem nome próprio por incidente: a mesma página, ou o mesmo pedido, pode esperar por dois motivos, e cada um sai sozinho.

**O app mudou o que manda** (`shape.py`). `shape:<fonte>/<tabela>` conta a presença de cada campo de `gives`, e um que sempre vinha e some vira incidente `shape`, "Shopify stopped sending
total_price", com os campos novos de valor parecido. Nada para: as linhas são gravadas sem ele.
- Quem diz se um campo veio é a LEITURA inteira (um aviso, ou tudo que uma busca trouxe), nunca cada linha: pedido novo não tem data de envio, e enquanto outro da mesma leitura tem, nada
  sumiu. Sumiu = vinha em 98% (de 20 ou mais) e faltou 5 seguidas; ou a lista é a mesma de antes e mais da metade das linhas o tinha; ou veio 5 vezes de um jeito que não dá para ler.
- Só conta registro diferente, na ordem em que chegou. A primeira busca é a história do app: serve para saber que um campo falta às vezes, nunca que vem sempre.
- O aviso que veio sem o campo fica anotado em `held:`. O que uma busca trouxe não precisa: o app é perguntado de novo desde o primeiro que faltou (corrida com `why: "again"` em `runs`).
- O incidente fecha com um conserto aprovado, quando a pessoa diz que o campo pode faltar (`discard`: "It can be empty"), ou quando ele volta. Voltou sozinho = `back`: não há código que traga
  o que não veio, então o app é perguntado de novo; se só ele manda, os avisos continuam anotados para a pessoa saber, e ela só tem "Leave them as they are".
- Um conserto num conector pergunta de novo por TODOS os campos que faltam naquele app, e solta os outros incidentes dele. Em `runs`, a fonte de um destino `append` não é relida:
  dobraria linhas.
- O que uma caixa que saiu do pipeline segurava continua guardado, e as telas não falam mais dele.
Linha, log e erro que saem do `worker` passam por um filtro que troca valor de segredo por pontos. Isso evita acidente; quem segura vazamento é a lista de endereços.

## Corridas (`runs`)
`run/<mais novo primeiro>` = `{"id", "why": schedule|arrival|person|replay|again, "state": running|done|failed|waiting|stopped, "day", "started", "ended", "code", "origin", "nodes": {id: {"state": wait|ready|
running|done|failed|skipped, "tries", "started", "seconds", "rows", "files", "note", "error"}}}`. Número em `meta/runs` com `add`.
Mensagem `node`: marca `running` com `expect`, faz, guarda a saída em `runs/<id>/<nó>/0001.jsonl` (pedaços de até 5 MB), marca `done`, solta os próximos.
Passo de linha roda aos pedaços; passo que pede `rows` recebe tudo. `check` ruim para ANTES do destino. Destino recebe `_v` = a hora dos dados da corrida em
milissegundos (num `replay`, a da original).
`resume`: os nós prontos ficam, o que falhou volta a `ready`. `replay`: corrida nova com os arquivos das fontes daquela. Corrida parada há mais tempo que o
`timeout` do nó: o relógio marca o nó como falho e conta uma tentativa. Fonte com `start` em `runs`: cada chegada (ou lote do mesmo minuto) abre corrida.
**O dia de uma corrida** é o do horário (ou da chegada) que a abriu, no `zone` do pipeline. Chega ao código em `ctx.day`, igual em todos os nós; `resume` e `replay` usam o da original.
`{date}` e colunas como `collected_on` saem dele, então repetir no dia 30 a corrida do 23 corrige o 23. `ctx.now` continua sendo a hora de verdade. Em `live`, `ctx.day` é o dia do evento.
`count day:<data>` e o teto do dia viram à meia-noite do mesmo fuso.
Para consertar uma fonte depois, o motor guarda, sem credencial e até 1 MB cada, as 3 últimas respostas cruas da última corrida boa e da que falhou:
`runs/<id>/<nó>/answers/<1..3>.json` = {"method", "url", "status", "body", "cut"?, "sent"?}, a forma de `samples/calls.json`, sem o que assina o pedido. `runs/<id>/<nó>/evidence/` tem
page.png, page.html e requests.json de uma página que falhou. O `State` diz quais corridas olhar: `answers/<fonte>` = {"good", "bad"}.

## Relógio
Chamado a cada minuto, também em `runs`: é ele que pergunta às fontes com `start`, devolve o que está em espera, descobre job morto, descarrega e cobra horário. Quem decide a hora é
`Timing.slots`, com o fuso do pipeline, nunca o agendador da nuvem. Nada para fazer = no máximo 3 leituras do `State` e volta, sem abrir o código do pipeline.
Cada horário vira `slot/<fonte>@<hora>` com `put(ABSENT)`, então nunca dispara duas vezes, nem com dois relógios. Horários perdidos (Mac fechado, nuvem parada) viram UMA execução, com a
nota "Missed 3 times". Depois: flush pendente, trabalho travado, jobs mortos, fila morta, `tidy`, avisos.
No fim de cada `work` e `tick` que mudou alguma coisa, soma 1 em `meta/now`: é a única ficha que as telas olham de tempos em tempos.

## Avisos (`alerts`)
Nunca varre a tabela. Ao gravar uma linha no destino de `from`, o motor calcula se o aviso já vale ou QUANDO vai valer se nada mudar (`passed`), e guarda `due:<aviso>/<hora>-<chave>`; a
versão nova da linha troca a ficha antiga. O relógio lê só o que venceu, confere a linha de novo e avisa. `alert/<aviso>/<chave>` com `put(ABSENT)` antes de mandar: uma vez por linha, e
volta a poder avisar quando a condição deixar de valer. Aviso que sai por um destino leva chave própria (`<aviso>:<chave>`), nunca a da linha: senão o `once` o tomaria por repetido. Mais de 5 no mesmo minuto = um aviso só com a conta. Cada um entra em `notice` (State), que a tela mostra e o app transforma em
notificação do Mac. Pipeline do Mac com o app fechado: avisa ao abrir, dizendo desde quando.
`notice/<mais novo primeiro>` = {"alert", "node", "text", "count", "at", "since"}, 30 dias. `since` = quando passou a valer, ou null se não se sabe. Mais de uma linha numa mensagem: `count` é
quantas, e o texto é "8 rows in Box: <texto>; <texto>; <texto>; and 5 more".

## Trocar o código com o pipeline no ar
- `meta/code = {"version", "sha256", "commit", "at", "by", "why"}` é a única verdade sobre o código que roda, nos quatro lugares. Quem grava, na criação e num conserto aprovado, é
  `swap.publish`: primeiro `code/<versão>.zip`, por último a ficha. `RACKY_VERSION` só vale se a ficha não existir. Gravada com `expect`: quem chegou depois refaz.
- O motor confere a ficha a cada 20 s e antes de cada corrida, baixa, confere o SHA-256 inteiro e passa em `model.load` antes de valer. Falhou: segue na versão anterior e vira
  incidente; nunca para o pipeline. Cada versão abre na própria pasta, e um arquivo auxiliar (`import helpers`) é sempre o da mesma versão e do mesmo conector.
- Do pacote, a troca usa só `pipeline/`, os conectores do Racky que ele traz e `pipeline/packages/` (os pacotes de `requirements.txt` na plataforma da nuvem). Mudou o motor = plano.
- Mensagem com `code` diferente da sua: relê a ficha ANTES de trabalhar. `fix.approve` grava a ficha e só depois solta os segurados: eles nunca passam de novo pelo código velho.
- Uma corrida usa `run.code` do começo ao fim, mesmo que a versão mude no meio; `resume` passa para a versão atual.

## Mudar de lugar (`racky/engine/move.py`)
`copy(from_place, to_place, say)`: com os dois pausados, leva `row:`, `match:`, `cursor`, `seen:`, `keep/`, `sent:`, `alert`, `due:`, `columns:`, `held:` e os contadores pelos contratos de
`State` e `Files`, de forma repetível. Sem isso todo cliente ganharia id novo e apareceria duas vezes. O novo só começa depois da cópia conferida (contagem por parte); o velho fica pausado até
a pessoa mandar apagar.
Não vão: `run`, `feed`, `trace`, `raw/` (só os arquivos que algo segurado precisa), `logs/` e `answers/`. A fila também não: `copy` recusa enquanto houver mensagem nela ou corrida no meio.
`meta/moved` marca o lugar novo como cópia até alguém ligá-lo; depois disso `copy` recusa. `copy` lança `PlaceError` com uma frase para a pessoa, e `Unavailable` quando é só tentar daqui a
pouco. Um pipeline parado pelo teto do dia muda com o teto dele: no velho a pausa vira a da mudança, senão ele acordaria à meia-noite ao lado do novo.
**O que ainda chega ao endereço antigo** (há app em que só a pessoa troca o endereço): o velho, pausado, guarda; `late(from_place, to_place) -> int` leva para a fila do novo, e `seen:` não deixa
nada contar duas vezes. O serviço chama a cada minuto enquanto houver um lugar antigo, e uma última vez antes de apagá-lo. Se não conseguir levar, não apaga.

## Mapa do estado (`State`)
`meta` (pipeline, code, paused, runs, health, now, schedule, moved) · `source` · `node` · `cursor` · `seen:<fonte>` (ttl 30 dias) · `feed` (ttl 30 dias) · `row:<destino>` · `match:<nó>` ·
`keep` · `columns:<destino>` · `sent:<destino>` (ttl 90 dias) · `count` (`day:<data>`, `total`, `dest:<id>`) · `run` · `incident` · `held:<incidente>` · `fix` · `lock` · `slot` · `job` ·
`shape:<fonte>` · `alert` · `due:<aviso>` · `notice` · `sign-in` · `active` · `inbox:<fonte>` · `batch` · `counted` · `trace` · `answers`
Arquivos: `raw/` (90 dias), `runs/` (90 dias), `logs/<dia>/` (30 dias), `stage/` e `keep/` (enquanto valem), `code/<versão>.zip` (as 10 últimas). Nas nuvens a validade é regra do depósito.
`node/<id>` guarda o que o cartão mostra: linhas, tempo médio, última vez, e `changes` (os últimos antes/depois de cada fonte).
Rastro: cada linha carrega `_trace` = chaves de `trace` com método, endereço sem query, status, segundos, hora e quem coletou. É a tela "Where this row came from".
