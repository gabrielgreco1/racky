# O motor (`racky/engine/`)

Uma classe, `Engine(place, pipeline, code, now=time.time)`, que só conhece `ports.py`, `model.py` e `Code` (`worker.InProcess` na nuvem, processo preso
no Mac). O código da nuvem e do Mac é o mesmo. Tudo aqui é "pelo menos uma vez": qualquer ponto pode morrer e repetir, e o resultado final é igual.

```python
engine.receive(request) -> WebResponse      # porta de entrada dos webhooks. request: method, path, query, headers, body (bytes)
engine.work(messages, deadline) -> None     # mensagens da fila; cada uma termina em queue.ack ou queue.retry
engine.tick() -> dict                       # relógio: chamado a cada minuto (live) ou no horário (runs). Repetir não faz mal
engine.job(payload) -> None                 # dentro do contêiner: nó longo ou com navegador
engine.start_run(why, by=None, inputs=None, code=None) -> int; engine.resume(run); engine.replay(run); engine.stop(run)
engine.pause(on); engine.test_event(source, sample) -> dict; engine.release(incident) -> int
```

## Mensagens da fila
`{"t": "event", "source", "id", "type", "at", "headers", "query", "body", "test"}`, `{"t": "poll", "source", "slot"}`,
`{"t": "rows", "source", "file", "from"}`, `{"t": "flush", "to"}`, `{"t": "node", "run", "node"}`.

## Receber (`receive`)
1. Caminho `/in/<source>/<chave de 32 caracteres>`: fonte desconhecida ou chave errada = 404 sem detalhe. Corpo acima de 1 MB (ou `limit`) = 413.
2. `signatures.hello` responde o aperto de mão. `signatures.verify` recusa com 401; recusas contam em `count` mas não viram incidente.
3. Põe na fila com o corpo inteiro e SÓ ENTÃO responde 200. Se a fila falhar, 503: o app manda de novo.
4. Pausado: continua recebendo e guardando (não perde evento); quem para é o trabalho.

## Trabalhar um evento
1. `seen:<source>/<id>` com `put(ABSENT)`: `working` com prazo. Já `done` = repetido: conta e descarta. `working` vencido = assume.
2. Guarda o cru em `raw/<source>/<dia>/<id>.json` (sem cabeçalho de credencial).
3. Linhas: `rows()` do conector ou o próprio corpo, depois `clean.item` com `gives`. Campo `needed` faltando = segura o evento com o motivo.
4. Passa pelos nós na ordem: `when` filtra, `code` transforma, `match` junta, `check` separa a linha ruim (vai para "segurada" com o motivo, as boas seguem).
5. Destino: junta com o que já existe em `row:<destino>/<chave>` (veja abaixo), grava em `stage/<destino>/`, tenta descarregar.
6. Marca `seen` como `done`, escreve o `feed`, soma `count`.
Várias mensagens da mesma fonte entram juntas no mesmo passo quando dá. Erro numa não estraga as outras.

## A linha guardada: o que faz "mesma pessoa, uma linha" funcionar
`row:<destino>/<chave>` = `{"row", "from": {coluna: [fonte, hora]}, "v": n, "trace": {fonte: evento}, "deleted"}`. Para cada coluna que chega:
grava se a hora do evento for igual ou mais nova que a guardada PARA AQUELA COLUNA. Coluna que não veio não muda; None apaga o valor. Grava com
`expect` da versão lida e repete em `Conflict`. `v` sobe a cada mudança; nada mudou = não descarrega. Assim evento fora de ordem, repetido ou vindo de
outro app nunca apaga dado bom, em qualquer destino.
`match`: `match:<nó>/<coluna>:<valor>` → id. Nenhum valor conhecido = id novo (`c_` + 16 letras). Um conhecido = usa. Dois ids diferentes na mesma
linha = as duas pessoas são a mesma: fica o mais antigo, o outro vira apelido (`{"same_as": id}`), a linha dele é dobrada para dentro e apagada no
destino. Cada passo repetível; teste com 8 processos ao mesmo tempo.

## Descarregar (`flush`)
Trava `lock/flush:<destino>` com prazo. Lê `stage/<destino>/` na ordem, fica com o maior `_v` de cada chave, `prepare` se surgiu coluna, `write`, soma
`count/dest:<destino>`, manda os nós seguintes (um aviso no Slack só sai do que foi gravado), apaga os arquivos. Morreu depois do `write`: repete, e
`_v` faz a repetição não mudar nada. Destino fora do ar: os eventos continuam entrando, a tela diz "waiting for BigQuery", tenta com espera crescente.
Ritmo: `writes.every` do conector (BigQuery 1 min, crescendo com o tamanho da tabela; Postgres e SQLite na hora).

## Erros
| Tipo (`worker`) | O que o motor faz |
|---|---|
| `retry` | a mensagem volta com espera 30 s, 1, 2, 4, 8, 15 min (ou o que o app pediu). Depois de 8 vezes, segura |
| `sign_in` | a fonte fica `needs_sign_in`; nada se perde: webhook segue guardando, a pergunta para de insistir; volta sozinha depois do login |
| `stop`, `bug` | segura na hora: não adianta repetir |
Segurar = `incident` (um por nó + assinatura do erro: arquivo, linha, tipo) com contagem, primeira e última vez e exemplos; o evento vai para
`held:<incidente>/<chave>`. O resto do pipeline continua. `release(incidente)` devolve todos à fila depois do conserto.
Mudança no app: `shape:<fonte>` conta presença de cada campo de `gives`; campo que vinha em 98% (de 20 ou mais) e faltou em 5 seguidos vira incidente
"Shopify stopped sending total_price", com os campos novos de valor parecido.

## Corridas (`runs`)
`run/<mais novo primeiro>` = `{"id", "why", "state": running|done|failed|waiting|stopped, "started", "ended", "code", "nodes": {id: {"state": wait|ready|
running|done|failed|skipped, "tries", "started", "seconds", "rows", "files", "note", "error"}}}`. Número em `meta/runs` com `add`.
Mensagem `node`: marca `running` com `expect`, faz, guarda a saída em `runs/<id>/<nó>/0001.jsonl` (pedaços de até 5 MB), marca `done`, solta os próximos.
Passo de linha roda aos pedaços; passo que pede `rows` recebe tudo. `check` ruim para ANTES do destino. Destino recebe `_v` = número da corrida.
`resume`: os nós prontos ficam, o que falhou volta a `ready`. `replay`: corrida nova com os arquivos das fontes daquela. Corrida parada há mais tempo que o
`timeout` do nó: o relógio marca o nó como falho e conta uma tentativa. Fonte com `start` em `runs`: cada chegada (ou lote do mesmo minuto) abre corrida.

## Relógio
`Timing.slots(último, agora)`: cada horário vira `slot/<fonte>@<hora>` com `put(ABSENT)`, então nunca dispara duas vezes, nem com dois relógios. Horários
perdidos (Mac fechado, nuvem parada) viram UMA execução, com a nota "Missed 3 times". Depois: flush pendente, trabalho travado, jobs mortos, `tidy`, alertas.

## Mapa do estado (`State`)
`meta` (pipeline, paused, runs, health) · `source` · `node` · `cursor` · `seen:<fonte>` (ttl 30 dias) · `feed` (ttl 30 dias) · `row:<destino>` ·
`match:<nó>` · `columns:<destino>` · `count` (`day:<data>`, `total`, `dest:<id>`) · `run` · `incident` · `held:<incidente>` · `fix` · `lock` · `slot` ·
`job` · `shape:<fonte>` · `alert`
Arquivos: `raw/`, `stage/`, `runs/`, `logs/<dia>/<mais novo primeiro>.jsonl`, `code/<versão>.zip`.
`node/<id>` guarda o que o cartão mostra: linhas, tempo médio, última vez, e `changes` (os últimos antes/depois de cada fonte).
Rastro: cada linha carrega `_trace` = chaves de `trace` com método, endereço sem query, status, segundos, hora e quem coletou. É a tela "Where this row came from".
