"""PostgreSQL: lê uma tabela ou uma consulta, e grava numa tabela. O protocolo mora em `racky/connect/pg.py`.

COMO NENHUMA LINHA SE PERDE NA LEITURA
Guardar "a maior updated_at que já vi" perde linha: a transação que começou às 10:00 grava 10:00 e só termina às 10:20, e quem leu às 10:10
já passou. Aqui uma linha pode chegar duas vezes (o motor descarta a repetida), mas nunca faltar.

Tabela (`_changes`): quem manda não é a coluna. O PostgreSQL carimba cada versão de linha com o número da transação que a gravou (`xmin`).
Guardamos `lo`: tudo de transação menor que ele já foi entregue, porque todas já tinham terminado. Cada leitura pega dali para cima, menos
as transações que já entregamos (`seen`). Terminou tarde, hora repetida, relógio errado, `updated_at` que o programa esqueceu de mudar: tudo
chega. (`pg_visible_in_snapshot` não serve: diz que já foi vista a linha gravada dentro de um SAVEPOINT de uma transação ainda aberta.)
A primeira carga anda pelas páginas físicas da tabela (`ctid`), cada pedaço na própria transação: não ordena nada, não impede o banco de se
limpar e continua de onde parou.

Tabela com mais de 1 GB: ler tudo a cada vez pesa no banco da pessoa. Se a coluna escolhida tem índice, só olhamos dela para cima. Se não
tem, a tabela inteira é lida com calma, 1 GB a cada 5 minutos.

Consulta, view e tabela de fora (`_newer`) não têm `xmin`: ali a coluna manda, em ordem. O ponto de partida só avança até um valor que já
tínhamos visto quando anotamos quem estava com transação aberta, e só depois que TODOS esses terminaram (`_ripen`): quem abre depois grava
valor maior. Sobra uma folga para relógio de programa (`_back`). A ordem é (coluna, resumo da linha), então horas iguais não se perdem nem
quando a leitura para no meio delas. O que está nessa folga é conferido por somas (`_sums`) e só volta se mudou. Data no futuro é entregue,
mas não conta como ponto de partida. Se não há mais nada dali para cima, um backup voltou ou a tabela foi refeita: começa de novo.

DESTINO
Tudo numa transação: COPY numa tabela temporária e um INSERT ... ON CONFLICT que só troca a linha se o `_v` que chega for maior. A linha vem
inteira do motor: coluna que ele conhece e que não veio está vazia. Coluna que ele não conhece não é tocada.
"""

import contextlib
import hashlib
import itertools
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from racky import values
from racky.connect import pg

BIG = 1024 ** 3           # bytes: daqui para cima a tabela não é lida inteira a cada vez
SMALL = 100 * 1024 ** 2   # bytes: até aqui criar um índice não trava ninguém por mais que um instante
RANGE = 512               # páginas do banco por pedaço (4 MB)
MOST = 20_000             # transações que a posição guarda: cabe com folga nos 300 KB de um documento do State
PARTS = 256               # em quantas partes `_sums` confere a folga de uma consulta
AGE = 600                 # segundos: a réplica não sabe quem abriu transação no principal e ainda não gravou nada
READ = "ISOLATION LEVEL REPEATABLE READ READ ONLY"  # tudo que se lê dentro é do mesmo instante
OURS = {"_v", "_row", "_deleted", *values.MARKS}
SLOW = "If it happens again, add an index on the column that changes, or read fewer rows."
MADE = "Made by Racky"    # comentário da tabela que nós criamos: só nela trocamos o tipo de uma coluna
GONE = {"42P01", "42703", "42P10", "3F000"}  # sumiu a tabela, a coluna, o índice ou o esquema que o destino esperava
SQL = {"text": "text", "integer": "bigint", "decimal": "numeric", "boolean": "boolean", "date": "date", "time": "timestamptz",
       "json": "jsonb", "bytes": "bytea"}
TYPES = {25: "text", 20: "integer", 1700: "decimal", 16: "boolean", 1082: "date", 1184: "time", 3802: "json", 17: "bytes"}
WIDER = {"integer": ("decimal", "text", "json"), "date": ("time", "text", "json"), "text": ("json",),
         **dict.fromkeys(("decimal", "boolean", "time", "bytes"), ("text", "json"))}
AS_TEXT = {"time": "replace(to_jsonb({0}) #>> '{{}}', '+00:00', 'Z')",  # o mesmo texto que `values.plain` escreve
           "bytes": "replace(encode({0}, 'base64'), E'\\n', '')"}


class Kind(NamedTuple):
    """Um tipo de coluna que serve de cursor, e as folgas dele: a de sempre, e a da primeira carga, quando já havia transação aberta."""

    sql: str
    type: str  # um de `values.TYPES`
    slack: Any
    wide: Any


_NUMBER = Kind("bigint", "integer", 1000, 100_000)
CURSORS = {20: _NUMBER, 21: _NUMBER, 23: _NUMBER, 1700: Kind("numeric", "decimal", 1000, 100_000),
           1082: Kind("date", "date", timedelta(days=1), timedelta(days=2)),
           1114: Kind("timestamp", "time", timedelta(minutes=65), timedelta(days=1)),  # sem fuso: um dia por ano o relógio volta uma hora
           1184: Kind("timestamptz", "time", timedelta(minutes=5), timedelta(days=1))}


class Table(NamedTuple):
    name: str               # com esquema e aspas
    oid: int
    kind: str               # relkind: r e p são tabelas; v, m e f só se leem
    ours: bool
    files: dict[str, int]   # cada parte que guarda linhas (ela mesma, ou as partições) e o arquivo dela no disco
    blocks: dict[str, int]
    size: int               # bytes
    plain: bool             # `xmin` e `ctid` valem em todas as partes


class Now(NamedTuple):
    low: int     # a transação mais velha ainda aberta: antes dela, todas terminaram
    next: int    # daqui para cima nenhuma tinha terminado
    top: int     # de onde `age(xmin)` conta para trás
    copy: bool   # isto é uma réplica
    at: int      # o relógio do banco: inteiro, porque na posição um número com vírgula vira texto


def test(ctx):
    with _database(ctx) as db:
        user, database = db.query("SELECT current_user, current_database()").rows[0]
        return {"account": f"{user} in {database}"}


# Fonte ---------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    name, query, column = (str(ctx.config.get(one) or "").strip() for one in ("table", "query", "cursor"))
    if bool(name) == bool(query):
        ctx.stop("Choose a table or write a query: one of them.")
    with _database(ctx) as db:
        table = _find(db, _names(ctx, name)) if name else None
        if name and table is None:
            ctx.stop(f'There is no table "{name}" in this database, or this user cannot see it.')
        source = f"{table.name} AS t" if table else "(\n" + query.rstrip("; \n\t") + "\n) AS t"
        if not column:
            yield from _everything(ctx, db, source)
        elif table and table.plain:
            yield from _changes(ctx, db, table, column)
        else:
            yield from _newer(ctx, db, source, column)


def _everything(ctx, db, source):
    with db.transaction(READ):
        names, asked, _ = _shape(ctx, db, source)
        for page in db.pages(f"SELECT {asked} FROM {source}"):
            yield {"rows": _rows(names, page.rows)}
            if page.more and ctx.hurry():
                ctx.stop('This does not fit in the time of one run. Fill in "What changes", or let this step run as a job.')


# Tabela: pelo número da transação
def _changes(ctx, db, table, column):
    """A posição: `lo` e `seen` (veja o topo), `parts` (as partes já carregadas), `pass` (uma leitura por páginas em andamento) e, em tabela
    grande, `from`, `marks` e `high` (veja `_ripen`) ou `looked` (quando a leitura inteira começou)."""
    with db.transaction(READ):
        names, asked, types = _shape(ctx, db, f"{table.name} AS t")
        now = _now(db)
    column = _column(ctx, types, column)
    kind, about, state, looked = CURSORS.get(types[column]), [table.name, column, _cluster(db)], ctx.cursor, False
    if not isinstance(state, dict) or state.get("about") != about or not about[-1] and now.next < state["lo"]:
        state = {"about": about, "lo": now.low, "seen": [], "parts": []}
        if table.size > BIG and _indexed(db, table, column, kind):
            state |= _beginning(db, f"{table.name} AS t", column, kind)
    while True:
        fresh = {part: file for part, file in table.files.items() if part not in state["parts"]}
        if "pass" not in state and fresh:  # a primeira carga, ou uma partição que já veio cheia
            state = {**state, "pass": {"page": 0, "files": fresh}}
        elif "pass" not in state and not looked:
            looked, state = True, (yield from _look(ctx, db, table, names, asked, column, kind, state))
        if "pass" not in state:
            return
        state = yield from _pass(ctx, db, table, names, asked, state)
        if ctx.hurry():
            return


def _pass(ctx, db, table, names, asked, state):
    """Um pedaço por páginas. Sem `to`, traz tudo que há nas partes de `files`; com ele, só o que mudou, de transação menor que `to`.
    A posição só avança com o pedaço completo."""
    job, held = state["pass"], []
    with db.transaction(READ):
        now, there = _hold(ctx, db, table)
        files = {part: there.files[part] for part in job["files"] if part in there.files}
        moved = any(job["files"][part] != file for part, file in files.items())
        page = 0 if moved else job["page"]  # VACUUM FULL, CLUSTER: as linhas trocaram de página, e o que faltava pode ter ido para trás
        end = page + max(1, RANGE // max(1, len(there.blocks)))
        for rows in _scan(db, table, asked, now, state if "to" in job else None, to=job.get("to"), pages=(page, end), only=[*files]):
            if held:
                yield {"rows": _rows(names, held)}
            held = rows
    if end < max((there.blocks[part] for part in files), default=0):
        state = {**state, "pass": {**job, "files": files, "page": end}}
    else:
        state = {name: value for name, value in state.items() if name != "pass"}
        if "to" in job:
            state |= {"lo": job["to"], "seen": _steps(one for one in itertools.accumulate(state["seen"]) if one >= job["to"])}
        else:
            state["parts"] = [part for part in there.files if part in state["parts"] or part in files]
    ctx.cursor = state
    yield {"rows": _rows(names, held)}
    return state


def _look(ctx, db, table, names, asked, column, kind, state):
    """O que foi gravado desde a última vez, num instante só do banco. Devolve a posição nova; com `pass`, é coisa demais para uma vez."""
    running = _running(db)  # ANTES do instante da leitura: quem terminar entre os dois ainda conta como aberto
    with db.transaction(READ):
        now, there = _hold(ctx, db, table)
        if now.low == now.next == state["lo"]:
            return state  # nenhuma transação terminou desde a última leitura
        low, above, then = max(state["lo"], now.low), None, {}  # max: esta réplica pode estar atrás da que respondeu na última vez
        files = {part: there.files[part] for part in state["parts"] if part in there.files}
        slowly = {**state, "looked": now.at, "pass": {"page": 0, "to": low, "files": files}}
        if there.size > BIG:
            if not _indexed(db, table, column, kind):
                return slowly if _due(ctx, there, column, state, now) else state
            above, then = _window(db, there, column, kind, state, now, running)
        seen = {one for one in itertools.accumulate(state["seen"]) if one >= low}
        for rows in _scan(db, table, asked, now, state, above=above):
            seen.update(now.top - row[-1] for row in rows if now.top - row[-1] >= low)
            if rows:
                yield {"rows": _rows(names, rows)}
            if ctx.hurry():
                ctx.cursor = slowly
                yield {"rows": []}
                return slowly
    if len(seen) > MOST:
        ctx.log(f"A transaction is open in this database for a long time. Until it ends, some rows of {table.name} are read again.", "warn")
    ctx.cursor = state = {**state, **then, "lo": low, "seen": _steps(sorted(seen)[-MOST:])}
    yield {"rows": []}
    return state


def _hold(ctx, db, table):
    """O instante da leitura, com a tabela presa: daqui até o fim da transação ninguém troca o arquivo dela."""
    db.run(f"LOCK TABLE {table.name} IN ACCESS SHARE MODE")
    now, there = _now(db), _find(db, table.oid)
    if there is None:
        ctx.retry(f"{table.name} was replaced while Racky was reading it.")
    return now, there


def _scan(db, table, asked, now, state=None, *, to=None, pages=None, only=None, above=None):
    """As linhas da tabela, com a idade da transação no fim de cada uma. Com `state`, só as que ainda não entregamos."""
    where, params = [], []

    def given(value):
        params.append(value)
        return f"${len(params)}"
    if state:
        seen = list(itertools.accumulate(state["seen"]))
        where += [f"age(t.xmin) BETWEEN 0 AND {given(now.top - state['lo'])}::bigint",
                  f"{now.top}::bigint - age(t.xmin) <> ALL({given(seen)}::bigint[])"]
    if to is not None:
        where.append(f"age(t.xmin) > {given(now.top - to)}::bigint")
    if pages:
        where.append(f"t.ctid >= {given(f'({pages[0]},0)')}::tid AND t.ctid < {given(f'({pages[1]},0)')}::tid")
    if only is not None:
        where.append(f"t.tableoid = ANY({given(only)}::oid[])")
    if above:
        cell, sql, value = above
        where.append(f"({cell} >= {given(value)}::{sql} OR {cell} IS NULL)")
    for page in db.pages(f"SELECT {asked}, age(t.xmin) FROM {table.name} AS t WHERE {' AND '.join(where)}", params):
        yield page.rows


def _indexed(db, table, column, kind):
    """Dá para pedir "desta coluna, daqui para cima" sem ler a tabela inteira?"""
    return kind is not None and bool(db.query(
        "SELECT 1 FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
        "JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am m ON m.oid = c.relam "
        "WHERE i.indrelid = $1 AND i.indisvalid AND i.indpred IS NULL AND m.amname = 'btree' AND a.attname = $2", [table.oid, column]).rows)


def _due(ctx, table, column, state, now):
    """Tabela grande sem índice: quanto maior, mais de vez em quando. Numa corrida com hora marcada a pessoa espera o dado de agora."""
    wait = table.size / BIG * 300
    if ctx.run is None and now.at < state.get("looked", 0) + wait:
        return False
    every = f"{wait / 3600:.0f} hours" if wait >= 7200 else f"{wait / 60:.0f} minutes"
    ctx.log(f"{table.name} has {table.size / BIG:.0f} GB and no index on {column}, so Racky reads all of it, about every {every}. "
            f"To get changes sooner: CREATE INDEX CONCURRENTLY ON {table.name} ({pg.quoted(column)});", "warn")
    return True


def _window(db, table, column, kind, state, now, running):
    """Tabela grande com índice: de onde ler agora, e o que lembrar quando a leitura terminar. A folga é larga: `seen` evita a repetição."""
    high, above = _highest(db, f"{table.name} AS t", column, kind, now), _back(state.get("from"), kind, 12)
    if above is not None and (high is None or high < above):  # a tabela foi refeita: vem o que é novo, com qualquer valor
        return None, {"from": None, "marks": [], "high": values.plain(high)}
    start, marks = _ripen(state, running, now)
    above = None if above is None else (f"t.{pg.quoted(column)}", kind.sql, above)
    return above, {"from": start, "marks": marks, "high": _higher(state.get("high"), high, kind)}


# Consulta: pela coluna
def _newer(ctx, db, source, column):
    """A posição: `from`, `high` e `marks` (veja `_ripen`) e `sums` (veja `_sums`). No meio de uma leitura: `after` (a última linha
    entregue), `parts` (as partes que mudaram; None são todas) e `then` (a posição de quando ela terminar, anotada no começo)."""
    with db.transaction(READ):
        names, asked, types = _shape(ctx, db, source)
    column = _column(ctx, types, column)
    kind, state = CURSORS.get(types[column]), ctx.cursor
    about = hashlib.sha256(f"{source}\0{column}".encode()).hexdigest()[:16]
    if kind is None:
        ctx.stop(f'"{column}" is not a date, a time or a number, so Racky cannot tell what is new by it. Choose one like updated_at or id.')
    if not isinstance(state, dict) or state.get("query") != about:
        state = {"query": about, **_beginning(db, source, column, kind)}
    running = _running(db)  # ANTES do instante da leitura: quem terminar entre os dois ainda conta como aberto
    with db.transaction(READ):
        now, rows = _now(db), []
        if "then" not in state:
            state = _changed(ctx, db, source, column, kind, state, running, now)
        for page in db.pages(*_after(source, asked, column, kind, state)) if state else ():
            if rows:
                ctx.cursor = {**state, "after": [values.plain(rows[-1][-2]), rows[-1][-1]]}
                yield {"rows": _rows(names, rows)}
                if ctx.hurry():
                    return
            rows = page.rows
    ctx.cursor = state and state["then"]
    if state is None:  # nem a linha de onde partimos existe mais
        yield from _newer(ctx, db, source, column)
    else:
        yield {"rows": _rows(names, rows)}


def _changed(ctx, db, source, column, kind, state, running, now):
    """O começo de uma leitura. Sem `sums` é a primeira carga, e vem tudo. None: não há mais nada do ponto de partida para cima."""
    again, (start, marks) = "sums" in state, _ripen(state, running, now)
    bound = _back(state["from"], kind) if again else None
    high, sums, ahead = _sums(ctx, db, source, column, kind, bound, _back(start, kind), now)
    if bound is not None and not sums:
        return None
    parts = [part for part, sum in sums.items() if sum != state["sums"].get(part)] if again else None
    then = {"query": state["query"], "from": start, "marks": marks, "high": _higher(state["high"], high, kind), "sums": ahead}
    return {"query": state["query"], "parts": parts, "after": None if bound is None else [values.plain(bound), -2 ** 63], "then": then}


def _sums(ctx, db, source, column, kind, bound, ahead, now):
    """O maior valor, e o que há de `bound` para cima, em partes: quantas linhas cada uma tem e a soma dos resumos delas. E o mesmo de `ahead`
    para cima, que é o que a próxima leitura confere. Sem isto, um milhão de linhas da mesma hora viria de novo a cada vez."""
    since = f"($2::{kind.sql} IS NULL OR c >= $2::{kind.sql})"
    found = db.query(
        f"SELECT h & {PARTS - 1}, count(*) FILTER (WHERE c IS NULL), "
        f"max(c) FILTER (WHERE $3::{kind.sql} IS NULL OR c <= $3::{kind.sql}), "
        f"count(*), sum(h)::text, count(*) FILTER (WHERE {since}), (sum(h) FILTER (WHERE {since}))::text "
        f"FROM (SELECT t.{pg.quoted(column)} AS c, hashtextextended(t::text, 0) AS h FROM {source}) AS w "
        f"WHERE c >= $1::{kind.sql} OR c IS NULL OR $1::{kind.sql} IS NULL GROUP BY 1", [bound, ahead, _latest(kind, now)]).rows
    if empty := sum(row[1] for row in found):
        ctx.stop(f'"{column}" is empty in {empty} rows, so Racky cannot tell when they changed. In the query, write something like '
                 f"coalesce({column}, created_at) as {column}.")
    high = max((row[2] for row in found if row[2] is not None), default=None)
    return high, {str(row[0]): [*row[3:5]] for row in found}, {str(row[0]): [*row[5:]] for row in found if row[5]}


def _after(source, asked, column, kind, state):
    """As linhas que faltam entregar, em ordem, com a posição de cada uma no fim."""
    order, where, params = f"t.{pg.quoted(column)}, hashtextextended(t::text, 0)", ["true"], []
    if state["after"]:
        where.append(f"({order}) > ($1::{kind.sql}, $2::bigint)")
        params += state["after"]
    if state["parts"] is not None:
        params.append(state["parts"])
        where.append(f"hashtextextended(t::text, 0) & {PARTS - 1} = ANY(${len(params)}::bigint[])")
    return f"SELECT {asked}, {order} FROM {source} WHERE {' AND '.join(where)} ORDER BY {order}", params


def _back(value, kind, times=1, *, wide=False):
    """De onde ler de novo: `value` menos a folga. Um número pode ser uma data em segundos ou em milissegundos, então a folga cresce com
    ele: dá uma hora (um dia, com `wide`) em qualquer unidade."""
    if value is None:
        return None
    value, slack = values.rich(value, kind.type), kind.wide if wide else kind.slack
    if kind.type in ("integer", "decimal"):
        slack = max(slack, abs(value) // (20_000 if wide else 500_000))
    return value - times * slack


def _beginning(db, source, column, kind):
    """Antes da primeira carga: o maior valor de agora e quem está com transação aberta DEPOIS de vê-lo. O que faltar é deles."""
    with db.transaction(READ):
        now = _now(db)
        high = values.plain(_highest(db, source, column, kind, now))
    marks = [] if high is None else [{"high": high, "at": now.at, "next": now.next, "running": _running(db)}]
    return {"from": values.plain(_back(high, kind, wide=True)), "high": high, "marks": marks}


def _ripen(state, running, now):
    """De onde a PRÓXIMA leitura pode começar, e as marcas que ainda esperam.

    Uma marca é um valor que já tínhamos visto MAIS quem estava com transação aberta logo depois. Uma linha menor que ele e que ainda não
    apareceu só pode ser de um desses. Quando todos terminaram antes de uma leitura começar, ela vê tudo deles, e a seguinte parte dali."""
    start, waiting, high, marks = state.get("from"), [], state.get("high"), list(state.get("marks") or ())
    if high is not None and len(marks) < 4 and (not marks or marks[-1]["high"] != high):
        marks.append({"high": high, "at": now.at, "next": now.next, "running": running})
    for mark in marks:
        still = [one for one in mark["running"] if one in running]
        if (now.low >= mark["next"] and now.at - mark["at"] >= AGE) if now.copy else not still:
            start, waiting = mark["high"], []
        else:
            waiting.append({**mark, "running": still})
    return start, waiting


def _running(db):
    """Quem está com uma transação aberta neste banco: pelo número que qualquer usuário pode ver, e as que esperam um COMMIT PREPARED."""
    return [one for one, in db.query(
        "SELECT l.virtualtransaction FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE l.locktype = 'virtualxid' AND l.granted "
        "AND l.mode = 'ExclusiveLock' AND a.datname = current_database() AND a.usesysid IS NOT NULL AND l.pid <> pg_backend_pid() "
        "UNION ALL SELECT transaction::text FROM pg_prepared_xacts WHERE database = current_database()").rows]


def _highest(db, source, column, kind, now):
    cell, latest = f"t.{pg.quoted(column)}", _latest(kind, now)
    where, params = (f" WHERE {cell} <= $1::{kind.sql}", [latest]) if latest else ("", [])
    return db.query(f"SELECT max({cell}) FROM {source}{where}", params).rows[0][0]


def _latest(kind, now):
    """Até onde uma data vale como ponto de partida: uma linha marcada para 2030 não pode esconder as de hoje. Hora sem fuso pode ser de um
    lugar adiantado até 14 horas."""
    if kind.type not in ("time", "date"):
        return None
    latest = datetime.fromtimestamp(now.at, timezone.utc) + timedelta(hours=0 if kind.sql == "timestamptz" else 14)
    return latest if kind.type == "time" else latest.date()


def _higher(known, value, kind):
    known = values.rich(known, kind.type)
    return values.plain(value if known is None or value is not None and value > known else known)


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    with _database(ctx, writes=True) as db:
        _make(ctx, db)


def write(ctx, rows):
    if not rows:
        return
    with _database(ctx, writes=True) as db:
        try:
            _save(ctx, db, rows)
        except pg.Error as error:
            if error.code not in GONE:
                raise
            _make(ctx, db)  # alguém apagou ou trocou a tabela: faz o que falta e tenta mais uma vez
            _save(ctx, db, rows)


def read(ctx, limit):
    """As mais novas. Tabela grande não é ordenada inteira: o que acabou de chegar está quase sempre nas últimas páginas."""
    with _database(ctx) as db, db.transaction(READ):
        table = _find(db, _names(ctx, ctx.table["name"]))
        if table is None:
            return []
        names, asked, _ = _shape(ctx, db, f"{table.name} AS t")
        order = "t._v DESC, t.ctid DESC" if "_v" in _has(db, table) else "t.ctid DESC" if table.plain else "1"
        page = max(0, max(table.blocks.values(), default=0) - RANGE) if table.size > SMALL and table.plain else 0
        where = f"WHERE t.ctid >= '({page},0)'::tid" if page else ""
        return _rows(names, db.query(f"SELECT {asked} FROM {table.name} AS t {where} ORDER BY {order} LIMIT $1", [limit]).rows)


def count(ctx):
    """Exato até 1 GB; dali para cima, a estimativa que o próprio banco mantém."""
    with _database(ctx) as db, db.transaction(READ):
        table = _find(db, _names(ctx, ctx.table["name"]))
        if table is None:
            return 0
        if table.size > BIG:
            about = "SELECT sum(reltuples)::bigint FROM pg_class WHERE oid = ANY($1::oid[]) AND reltuples > 0"
            if rows := db.query(about, [[*table.files]]).rows[0][0]:
                return rows
        return db.query(f"SELECT count(*) FROM {table.name}").rows[0][0]


def _make(ctx, db):
    """Cria a tabela, ou o que falta nela. Dois processos ao mesmo tempo: o segundo espera e encontra pronto."""
    names, key = _names(ctx, ctx.table["name"]), list(ctx.table.get("key") or ())
    merge = ctx.table["how"] == "merge"
    want = {**dict.fromkeys(key if merge else (), "text"), **ctx.table["columns"]}
    unique = key if merge else ["_row"]
    ours = ["_v bigint NOT NULL DEFAULT 0", *([] if merge else ["_row text"])]
    with db.transaction(lock_seconds=5):  # quem espera por uma tabela presa faz fila, e a fila para o programa da pessoa
        db.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", [f"racky:{ctx.table['name'].lower()}"])
        table = _find(db, names)
        if table is None:
            names = names if '"' in ctx.table["name"] else [name.lower() for name in names]  # a mesma regra do PostgreSQL
            name = pg.quoted(*names)
            if len(names) == 2 and not db.query("SELECT to_regnamespace($1)", [pg.quoted(names[0])]).rows[0][0]:
                db.run(f"CREATE SCHEMA {pg.quoted(names[0])}")
            columns = ", ".join([*(f"{_quoted(ctx, column)} {SQL[type]}" for column, type in want.items()), *ours])
            db.run(f"CREATE TABLE {name} ({columns}, PRIMARY KEY ({_listed(unique)}))")
            db.run(f"COMMENT ON TABLE {name} IS '{MADE}'")
            return
        if table.kind not in "rp":
            ctx.stop(f"{table.name} is a view, and rows can only be written to a table. Choose another name.")
        has = _has(db, table)
        changes = [f"ADD COLUMN {_quoted(ctx, column)} {SQL[type]}" for column, type in want.items() if column not in has]
        changes += [f"ADD COLUMN {column}" for column in ours if column.split()[0] not in has]
        if table.ours:
            old = {column: TYPES.get(type, "") for column, type in has.items()}
            changes += [_widened(column, old[column], new) for column, new in want.items() if new in WIDER.get(old.get(column, ""), ())]
        if changes:
            db.run(f"ALTER TABLE {table.name} {', '.join(changes)}")
        if not _unique(db, table, unique):
            if table.ours and db.query("SELECT 1 FROM pg_index WHERE indrelid = $1 AND indisprimary", [table.oid]).rows:
                ctx.stop(f'{table.name} was made with another "key" or "how". Choose another table name, or delete this table and Racky makes it again.')
            command = f"CREATE UNIQUE INDEX ON {table.name} ({_listed(unique)})"
            if table.size > SMALL and not table.ours:
                ctx.stop(f"{table.name} needs a unique index, so the same row is never written twice. Run this once and try again: "
                         f"{command.replace('INDEX', 'INDEX CONCURRENTLY')};")
            db.run(command)


def _widened(column, old, new):
    cell = AS_TEXT.get(old, "{0}").format(pg.quoted(column))
    return f"ALTER COLUMN {pg.quoted(column)} TYPE {SQL[new]} USING {f'to_jsonb({cell})' if new == 'json' else f'({cell})::{SQL[new]}'}"


def _save(ctx, db, rows):
    merge, key, table = ctx.table["how"] == "merge", list(ctx.table.get("key") or ()), None
    names = list(dict.fromkeys([*(key if merge else ()), *ctx.table["columns"]]))
    for column in key if merge else ():
        if any(row.get(column) is None for row in rows):
            ctx.stop(f'"{column}" is empty in a row, and it is what tells one row from another.')
    if not merge:
        names.append("_row")
        rows = [{**row, "_row": id} for row, id in zip(rows, ctx.table.get("ids") or _ids(ctx, rows), strict=True)]
    listed = _listed([*names, "_v"])
    with db.transaction():
        table = _find(db, _names(ctx, ctx.table["name"]))
        if table is None:
            raise pg.Error({"C": "42P01", "M": "the table does not exist"})
        db.run(f"CREATE TEMP TABLE _racky ON COMMIT DROP AS SELECT {listed}, false AS _deleted FROM {table.name} WITH NO DATA")
        types = [type for _, type in db.query("SELECT * FROM _racky").columns]
        db.copy("_racky", [*names, "_v", "_deleted"],
                ([_cell(row.get(name), type) for name, type in zip([*names, "_v", "_deleted"], types)] for row in _whole(rows)))
        insert = f"INSERT INTO {table.name} AS t ({listed}) OVERRIDING SYSTEM VALUE SELECT {listed} FROM"
        if not merge:
            db.run(f"{insert} _racky ON CONFLICT (_row) DO NOTHING")
            return
        newest = f"(SELECT DISTINCT ON ({_listed(key)}) * FROM _racky ORDER BY {_listed(key)}, _v DESC, ctid DESC) AS s"
        if any(row.get("_deleted") for row in rows):
            same = " AND ".join(f"t.{pg.quoted(column)} = s.{pg.quoted(column)}" for column in key)
            db.run(f"DELETE FROM {table.name} AS t USING {newest} WHERE s._deleted AND {same} AND coalesce(t._v, -1) < s._v")
        changed = ", ".join(f"{pg.quoted(name)} = excluded.{pg.quoted(name)}" for name in [*names, "_v"] if name not in key)
        db.run(f"{insert} {newest} WHERE NOT _deleted ON CONFLICT ({_listed(key)}) DO UPDATE SET {changed} WHERE excluded._v > coalesce(t._v, -1)")


def _whole(rows):
    return ({"_v": 0, **row, "_deleted": bool(row.get("_deleted"))} for row in rows)


def _cell(value, type):
    """Numa coluna JSON tudo é JSON, até um texto solto. A lista em volta é só para passar pela mesma limpeza de `pg.written`."""
    return pg.written([value])[1:-1] if type in (114, 3802) and value is not None else value


def _ids(ctx, rows):
    """Quando o motor não diz o id de cada linha: o resumo dela, com a corrida e a vez em que apareceu. Repetir a gravação dá os mesmos."""
    seen = Counter()
    for row in rows:
        text = values.dumps([ctx.run, row])
        seen[text] += 1
        yield hashlib.sha256(f"{seen[text]} {text}".encode("utf-8", "replace")).hexdigest()[:32]


def _has(db, table):
    """As colunas da tabela, com o tipo."""
    asked = "SELECT attname, atttypid FROM pg_attribute WHERE attrelid = $1 AND attnum > 0 AND NOT attisdropped"
    return dict(db.query(asked, [table.oid]).rows)


def _unique(db, table, columns):
    """Um índice único com estas colunas exatas, que é o que o ON CONFLICT exige."""
    return bool(db.query(
        "SELECT 1 FROM pg_index i WHERE i.indrelid = $1 AND i.indisunique AND i.indisvalid AND i.indimmediate AND i.indpred IS NULL "
        "AND i.indexprs IS NULL AND i.indnkeyatts = cardinality($2::text[]) AND i.indnkeyatts = ("
        "SELECT count(*) FROM pg_attribute a WHERE a.attrelid = i.indrelid AND a.attname = ANY($2::text[]) "
        "AND a.attnum = ANY((i.indkey::int2[])[0:i.indnkeyatts - 1]))", [table.oid, columns]).rows)


def _listed(names):
    return ", ".join(map(pg.quoted, names))


def _quoted(ctx, name):
    try:
        return pg.quoted(name)
    except ValueError as error:
        ctx.stop(f"{error}. Give this column a shorter name in the pipeline.")


# Banco ---------------------------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _database(ctx, *, writes=False):
    """A conexão, com cada erro virando uma frase e a decisão certa: tentar de novo, parar ou pedir outro login."""
    known = {name: str(ctx.values.get(name) or "").strip() for name in ("host", "port", "database", "user", "ca")}
    host, _, port = known["host"].lower().partition(":")
    port = port or known["port"] or "5432"
    if not host or not known["user"] or not port.isdigit() or not 0 < int(port) < 65536:
        ctx.sign_in("Fill in the address, the user and the password of the database. The port is a number, like 5432.")
    try:
        with pg.connect(ctx.dial, host, int(port), user=known["user"], password=str(ctx.values.get("password") or ""),
                        database=known["database"], ca=known["ca"], until=ctx.deadline - 2) as db:
            if db.version < 14:
                ctx.stop(f"This database runs PostgreSQL {db.version}. Racky needs 14 or newer.")
            yield db
    except pg.Refused as error:
        if error.why == "password":
            ctx.sign_in(str(error))
        ctx.stop(f"{error} {_certificate(host) if error.why == 'certificate' and not known['ca'] else ''}".strip())
    except (pg.Error, pg.TimedOut) as error:
        _explain(ctx, error, writes)
    except OSError as error:
        ctx.retry(str(error))


def _certificate(host):
    """De onde baixar a autoridade de quem assina com uma própria."""
    supabase = "Supabase shows it in Database Settings, SSL Configuration."
    where = {".rds.amazonaws.com": "Amazon publishes it at https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem.",
             ".supabase.co": supabase, ".supabase.com": supabase}
    known = next((text for end, text in where.items() if host.endswith(end)), "Your provider lets you download it.")
    return f"Paste the CA certificate in the connection. {known}"


def _explain(ctx, error, writes):
    if isinstance(error, pg.TimedOut) or error.code == "57014":  # 57014: o tempo acabou primeiro do lado do servidor
        ctx.retry(f"The database took too long, so Racky cancelled the command. {'' if writes else SLOW}".strip())
    cell = re.search(r"column ([^:]+)", error.where) if error.where.startswith("COPY") else None  # o valor já está na mensagem
    said = f"{cell[1]}: {error.message}" if cell else error.message
    parts = (f"The database answered: {said}", error.detail, error.hint)
    text = " ".join(part.strip().rstrip(".") + "." for part in parts if part.strip())[:600]
    if error.code[:2] == "28" or error.code == "3D000":
        ctx.sign_in(text)
    if error.code == "25006":  # tentou gravar onde só se lê
        if writes:
            ctx.retry("This is a read-only copy of the database. Racky needs the address of the main one to write.")
        ctx.stop("This query changes data, and Racky only reads here. Use a query that starts with select.")
    if error.code[:2] in ("08", "40", "53", "57") or error.code == "55P03":  # conexão, conflito, sem recursos, desligando, tabela presa
        ctx.retry(text)
    if error.code == "42501" and writes:
        text += " This user needs permission to create and change tables here."
    ctx.stop(text)


def _names(ctx, text):
    """`orders`, `sales.orders`, `"Sales"."Orders"`."""
    part = r'"((?:[^"\0]|"")+)"|([^".\0]+)'
    found = re.fullmatch(rf"\s*(?:{part})\s*(?:\.\s*(?:{part})\s*)?", text)
    given = found.groups("") if found else ("",) * 4
    names = [name for name in (given[0].replace('""', '"') or given[1].strip(), given[2].replace('""', '"') or given[3].strip()) if name]
    if not names or any(len(name.encode("utf-8", "replace")) > pg.LONGEST_NAME for name in names):
        ctx.stop(f'"{text[:80]}" is not the name of a table. Write it like orders or sales.orders.')
    return names


def _find(db, what):
    """A tabela pelo nome (como foi escrito; se não existe, em minúsculas) ou pelo número. None quando não é algo que se lê."""
    if not isinstance(what, int):
        names = [pg.quoted(*what), pg.quoted(*map(str.lower, what))]
        what = db.query("SELECT coalesce(to_regclass($1), to_regclass($2))::oid", names).rows[0][0]
    found = db.query(
        "SELECT n.nspname, c.relname, c.relkind::text, coalesce(obj_description(c.oid, 'pg_class') = $2, false) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = $1 AND c.relkind IN ('r', 'p', 'v', 'm', 'f')", [what, MADE]).rows
    if not found:
        return None
    parts = db.query(
        "WITH RECURSIVE part(oid) AS (SELECT $1::oid UNION SELECT i.inhrelid FROM pg_inherits i JOIN part p ON i.inhparent = p.oid) "
        "SELECT c.oid::text, pg_relation_filenode(c.oid)::bigint, coalesce(pg_relation_size(c.oid), 0), "
        "current_setting('block_size')::int, c.relkind = 'r' AND coalesce(m.amname, 'heap') = 'heap' "
        "FROM part JOIN pg_class c USING (oid) LEFT JOIN pg_am m ON m.oid = c.relam WHERE c.relkind <> 'p'", [what]).rows
    schema, name, kind, ours = found[0]
    alone = kind == "p" or len(parts) == 1  # herança que não é partição pode ser de uma extensão, com linhas guardadas noutro lugar
    return Table(pg.quoted(schema, name), what, kind, ours, {part: file for part, file, *_ in parts},
                 {part: -(-size // block) for part, _, size, block, _ in parts}, sum(size for _, _, size, _, _ in parts),
                 alone and all(plain for *_, plain in parts))


def _cluster(db):
    """Muda quando atrás do mesmo endereço há outro banco, ou uma cópia que assumiu: a numeração das transações de lá é outra."""
    try:
        return db.query("SELECT system_identifier || '/' || timeline_id FROM pg_control_system(), pg_control_checkpoint()").rows[0][0]
    except pg.Error:
        return ""  # serviço que não deixa ver


def _now(db):
    snapshot, age, copy, at = db.query("SELECT pg_current_snapshot()::text, age('3'::xid), pg_is_in_recovery(), "
                                       "floor(extract(epoch FROM clock_timestamp()))::bigint").rows[0]
    low, next, _ = snapshot.split(":")
    top = int(next) + (age + 3 - int(next)) % 2 ** 32  # `age` só conhece 32 dos 64 bits
    return Now(int(low), int(next), top, copy, at)


def _shape(ctx, db, source):
    """As colunas e como pedir cada uma. O que o Racky não tem muda no servidor: lista e registro viram JSON, `money` vira número."""
    found = [column for column in db.query(f"SELECT * FROM {source} LIMIT 0").columns if column.name not in OURS]
    if not found:
        ctx.stop("There are no columns to read.")
    known = "SELECT oid, typcategory::text || typtype::text FROM pg_type WHERE oid = ANY($1::oid[])"
    kinds = dict(db.query(known, [[one.type for one in found]]).rows)
    asked = []
    for name, type in found:
        cell, kind = f"t.{pg.quoted(name)}", kinds.get(type, "")
        asked.append(f"{cell}::numeric" if type == 790 else f"to_jsonb({cell})" if kind[:1] == "A" or kind[1:] == "c" else cell)
    return [name for name, _ in found], ", ".join(asked), dict(found)


def _column(ctx, types, column):
    for name in (column.strip('"'), column.lower()):
        if name in types:
            return name
    ctx.stop(f'There is no column "{column}" here. The columns are: {", ".join(list(types)[:30])}.')


def _rows(names, rows):
    return [dict(zip(names, row)) for row in rows]


def _steps(numbers):
    """Números em ordem viram a distância de um para o outro: 20 mil transações cabem em 60 KB. `itertools.accumulate` desfaz."""
    return [one - before for before, one in itertools.pairwise([0, *numbers])]
