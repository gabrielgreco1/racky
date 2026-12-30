"""SQLite: tabelas num arquivo deste Mac. É o destino de quem roda tudo aqui, e também lê o arquivo de outro app.

`config.file` é o caminho inteiro do arquivo. Num destino quem preenche é o motor: um arquivo por pipeline, ao lado do estado dele.

COMO NENHUMA LINHA SE PERDE NA LEITURA
Num arquivo SQLite um programa grava por vez. Uma linha só aparece com hora velha quando o programa olhou o relógio antes de conseguir a
vez, ou quando guarda a hora de outra coisa. Aqui uma linha pode chegar duas vezes (o motor descarta a repetida), mas nunca faltar:
- lemos sempre um pouco antes do maior valor já visto (`_back`);
- numa tabela, linha nova também é achada pelo número dela no arquivo (`rowid`, que quase sempre cresce), com qualquer hora;
- a ordem é (coluna, resumo da linha): horas iguais não se perdem nem quando a leitura para no meio delas;
- o que está na folga é conferido por somas (`_sums`) e só volta se mudou. Data no futuro é entregue, mas não vira ponto de partida;
- se nada mais existe do ponto de partida para cima, um backup voltou ou a tabela foi refeita: começa de novo.
Fica de fora a linha antiga que o programa mudou sem mudar a coluna e, numa consulta, a que aparece com hora mais velha que a folga.

Quem lê um arquivo que não está em modo WAL não deixa ninguém gravar nele. Por isso cada leitura copia de uma vez para o rascunho o que
precisa (`_taken`) e solta o arquivo: o app da pessoa nunca espera pelo motor.

DESTINO
Uma transação por lote, e uma linha só troca se o `_v` que chega for maior. A linha vem inteira do motor: coluna que ele conhece e que não
veio está vazia. Coluna que ele não conhece não é tocada. Ao lado de cada tabela nossa fica uma vista (`orders_view`): sem as nossas colunas
e com todo decimal como número, que é o que os outros programas esperam.
"""

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import urllib.parse
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from racky import values

PAGE, LARGE = 5000, 4 * 1024 * 1024  # linhas e tamanho de uma página: o que vier antes
SLICE = 500_000                      # linhas que vão de uma vez para o rascunho
PARTS = 256                          # em quantas partes `_sums` confere a folga
MADE = "/* Made by Racky */"         # fica no SQL da tabela que nós criamos: só nela trocamos o tipo de uma coluna
OURS = {"_v", "_row", "_deleted", *values.MARKS}
# O SQLite guarda qualquer valor em qualquer coluna; o nome do tipo diz como ele converte o que entra. "BLOB" no nome é "não converta": sem
# isso um decimal de 20 algarismos viraria um número aproximado.
SQL = {"text": "TEXT", "integer": "INTEGER", "decimal": "DECIMAL BLOB", "boolean": "BOOLEAN", "date": "DATE", "time": "TIMESTAMP",
       "json": "JSON TEXT", "bytes": "BLOB"}
KNOWN = {"BOOL": "boolean", "DATETIME": "time", "TIMESTAMPTZ": "time", "NUMERIC": "decimal", "MONEY": "decimal", "JSONB": "json",
         **{name.split()[0]: type for type, name in SQL.items()}}
WIDER = {"integer": ("decimal", "text", "json"), "date": ("time", "text", "json"), "text": ("json",),
         **dict.fromkeys(("decimal", "boolean", "time", "bytes"), ("text", "json"))}


# Fonte ---------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    name, query, column = (str(ctx.config.get(one) or "").strip() for one in ("table", "query", "cursor"))
    if bool(name) == bool(query):
        ctx.stop("Choose a table or write a query: one of them.")
    with _reading(ctx) as (db, stamp):
        name = name and _name(ctx, name)
        if name and _find(db, name) is None:
            ctx.stop(f'There is no table "{name}" in this file.')
        number = _numbered(db, name) if name else None
        source = _quoted(name) if name else "(\n" + query.rstrip("; \n\t") + "\n)"
        db.execute(f"CREATE TEMP VIEW _racky AS SELECT {f't.{number}' if number else 0} AS _racky_row, t.* FROM {source} AS t")
        types = {one: type for one, type in _has(db, "_racky").items() if one not in OURS and one != "_racky_row"}
        if not types:
            ctx.stop("There are no columns to read.")
        if column:
            yield from _newer(ctx, db, types, _column(ctx, types, column), source, stamp if number else None)
        else:
            yield from _everything(ctx, db, types)


def _everything(ctx, db, types):
    late = False
    for page in _taken(db, f"SELECT {_cells(types)} FROM temp._racky AS t"):
        if late:
            ctx.stop('This does not fit in the time of one run. Fill in "What changes", or let this step run as a job.')
        yield {"rows": _rows(types, page)}
        late = ctx.hurry()


def _newer(ctx, db, types, column, source, stamp):
    """A posição: `from` (o maior valor já visto), `row` (o maior `rowid`), `sums` e `stamp` (veja `_sums` e `_stamp`). No meio de uma
    leitura: `after` (a última linha entregue), `text` (a coluna é texto?), `since`, `parts` e `row` (o que falta ler) e `then` (a posição
    de quando ela terminar)."""
    about = hashlib.sha256(f"{ctx.config.get('file')}\0{source}\0{column}".encode("utf-8", "replace")).hexdigest()[:16]
    state = ctx.cursor if isinstance(ctx.cursor, dict) and ctx.cursor.get("about") == about else {"about": about}
    if stamp and state.get("stamp") == stamp:
        return
    if "then" not in state:
        state = _look(ctx, db, types, column, state, stamp)
    rows = SLICE
    while rows >= SLICE:
        rows = 0
        for page in _taken(db, *_after(types, column, state)):
            rows, value, hash = rows + len(page), *page[-1][-2:]
            ctx.cursor = state = {**state, "after": [_kept(value), hash]}
            yield {"rows": _rows(types, page)}
            if ctx.hurry():
                return
    ctx.cursor = state["then"]
    yield {"rows": []}


def _look(ctx, db, types, column, state, stamp):
    """O começo de uma leitura: o que mudou, e de onde parte a próxima."""
    (high, shortest), last = _highest(ctx, db, column), _given(state.get("from"))
    if last is not None and (high is None or high < _back(last, shortest)):
        state, last = {"about": state["about"]}, None
    again, top = "sums" in state, high if last is None else max(high, last)
    # Na primeira carga vem tudo: só falta saber o que a próxima leitura confere.
    since, text = _back(last if again else top, shortest), shortest is not None
    sums, then = _sums(db, types, column, text, since, _back(top, shortest))
    parts = [int(part) for part, sum in sums.items() if sum != state["sums"].get(part)] if again else None
    row = db.execute("SELECT max(_racky_row) FROM temp._racky").fetchone()[0] or 0
    return {"about": state["about"], "text": text, "since": _kept(since), "parts": parts, "row": state.get("row", row), "after": None,
             "then": {"about": state["about"], "from": _kept(top), "row": row, "sums": then, "stamp": stamp}}


def _highest(ctx, db, column):
    """O maior valor da coluna, e o tamanho do texto mais curto dela (None quando são números). Data no futuro não conta: uma linha marcada
    para 2030 não pode esconder as de hoje. Uma hora sem fuso pode ser a de um lugar adiantado até 14 horas."""
    cell, latest = f"t.{_quoted(column)}", ctx.now / 86400 + 2440587.5 + 14 / 24
    rows, empty, text, good, shortest, high = db.execute(
        "SELECT count(*), count(*) FILTER (WHERE ifnull(cell, '') = ''), count(*) FILTER (WHERE typeof(cell) = 'text'), count(value), "
        "min(length(cell)), max(value) FILTER (WHERE typeof(cell) <> 'text' OR value <= ?) "
        f"FROM (SELECT {cell} AS cell, CASE WHEN typeof({cell}) IN ('integer', 'real') THEN {cell} "
        f"WHEN substr({cell}, 5, 1) = '-' THEN julianday({cell}) END AS value FROM temp._racky AS t LIMIT -1)", [latest]).fetchone()
    if empty:
        ctx.stop(f'"{column}" is empty in {empty} rows, so Racky cannot tell when they changed. In a query, write something like '
                 f"coalesce({column}, created_at) as {column}.")
    if good < rows:
        ctx.stop(f'"{column}" is not a date, a time or a number in {rows - good} rows, so Racky cannot tell what is new by it. Choose '
                 "one like updated_at or id. Times must be written like 2026-12-24 10:30:00.")
    if 0 < text < rows:
        ctx.stop(f'"{column}" is text in some rows and a number in others, so Racky cannot tell what is new by it.')
    return high, shortest if text else None


def _back(value, shortest):
    """De onde ler de novo: um pouco antes de `value`. Uma hora volta 65 minutos, porque um dia por ano o relógio volta uma hora; uma data
    sem hora volta um dia. Um número pode ser uma data em segundos ou em milissegundos: a folga cresce com ele, e dá uma hora em qualquer
    unidade."""
    if value is None:
        return None
    if shortest is None:
        return value - max(1000, abs(value) // 500_000)
    return value - (1 if shortest < len("2026-12-24 10:30") else 65 / 1440)


def _order(column, text):
    """A coluna como número, e a condição de estar de `:since` para cima. `julianday` entende fuso e os dois jeitos de escrever, com "T" ou
    com espaço; comparado como texto, um esconderia o outro. A comparação com `date` é folgada, só para o SQLite poder usar um índice."""
    cell = f"t.{_quoted(column)}"
    if not text:
        return cell, f"{cell} >= :since"
    return f"julianday({cell})", f"{cell} >= date(:since - 2) AND julianday({cell}) >= :since"


def _sums(db, types, column, text, since, ahead):
    """O que há de `since` para cima, em partes: quantas linhas cada uma tem e a soma dos resumos delas. E o mesmo de `ahead` para cima, que
    é o que a próxima leitura confere. Sem isto, um milhão de linhas da mesma hora viria de novo a cada vez."""
    now, later, (order, recent) = {}, {}, _order(column, text)
    where = "" if since is None else f" WHERE {recent}"
    for value, hash in db.execute(f"SELECT {order}, {_hash(types)} FROM temp._racky AS t{where}", {"since": since}):
        for sums in (now, later) if ahead is None or value >= ahead else (now,):
            one = sums.setdefault(str(hash % PARTS), [0, 0])
            one[:] = one[0] + 1, (one[1] + hash) % 2 ** 53
    return now, later


def _after(types, column, state):
    """As linhas que faltam entregar, em ordem, com a posição de cada uma no fim."""
    (order, recent), hash, where = _order(column, state["text"]), _hash(types), ["true"]
    given = {"since": _given(state["since"]), "row": state["row"]}
    if state["after"]:
        given |= {"value": _given(state["after"][0]), "hash": state["after"][1]}
        where.append(f"{order} >= :value AND ({order}, {hash}) > (:value, :hash)")
    if state["parts"] is not None:
        changed = f"{hash} % {PARTS} IN ({', '.join(str(int(part)) for part in state['parts'])})"
        where.append(f"({changed if given['since'] is None else f'{recent} AND {changed}'} OR t._racky_row > :row)")
    return f"SELECT {_cells(types)}, {order} AS _racky_c, {hash} AS _racky_h FROM temp._racky AS t WHERE {' AND '.join(where)} " \
           f"ORDER BY _racky_c, _racky_h LIMIT {SLICE}", given


def _taken(db, sql, params=()):
    """Copia o resultado para o rascunho, de uma vez, e entrega em páginas. O arquivo da pessoa fica livre enquanto o motor trabalha."""
    db.execute("DROP TABLE IF EXISTS temp._page")
    db.execute(f"CREATE TEMP TABLE _page AS {sql}", params)
    page, size = [], 0
    for row in db.execute("SELECT * FROM temp._page ORDER BY rowid"):
        page.append(row)
        size += sum(len(cell) for cell in row if isinstance(cell, (str, bytes)))
        if len(page) == PAGE or size > LARGE:
            yield page
            page, size = [], 0
    if page:
        yield page


def _hash(types):
    """O resumo de uma linha, do jeito que o SQLite a escreve. Vai em bytes: há arquivo com texto que não é UTF-8. Em grupos, porque ele não
    aceita uma conta com mais de mil partes."""
    cells = [f"quote(t.{_quoted(name)})" for name in types]
    while len(cells) > 1:
        cells = [f"({' || char(44) || '.join(cells[at:at + 50])})" for at in range(0, len(cells), 50)]
    return f"racky_hash(CAST({cells[0]} AS BLOB))"


def _kept(value):
    """Na posição um número com vírgula viraria texto: vai marcado, numa lista."""
    return [repr(value)] if isinstance(value, float) else value


def _given(value):
    return float(value[0]) if isinstance(value, list) else value


def _stamp(path):
    """Se o arquivo é o mesmo da última leitura, não há o que ler. Só vale depois de uns segundos sem gravação: há disco que anota a hora de
    2 em 2 segundos, e uma gravação nesse meio não apareceria."""
    found = [one.stat() for one in (path, *_unfinished(path))]
    if time.time() - max(one.st_mtime for one in found) < 5:
        return None
    return [[one.st_ino, one.st_size, one.st_mtime_ns] for one in found]


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    with _writing(ctx) as db:
        _make(ctx, db)


def write(ctx, rows):
    if rows:
        with _writing(ctx) as db:
            _make(ctx, db)  # alguém pode ter apagado a tabela; conferir custa menos de um milissegundo
            _save(ctx, db, rows)


def read(ctx, limit):
    if not _path(ctx).exists():
        return []
    with _reading(ctx) as (db, _):
        name = _name(ctx, ctx.table["name"])
        if _find(db, name) is None:
            return []
        has = _has(db, name)
        order = [f"{one} DESC" for one in ("_v" if "_v" in has else None, _numbered(db, name)) if one] or ["1"]
        types = {one: type for one, type in has.items() if one not in OURS}
        found = db.execute(f"SELECT {_cells(types)} FROM {_quoted(name)} AS t ORDER BY {', '.join(order)} LIMIT ?", [limit])
        return _rows(types, found.fetchall())


def count(ctx):
    if not _path(ctx).exists():
        return 0
    with _reading(ctx) as (db, _):
        name = _name(ctx, ctx.table["name"])
        return db.execute(f"SELECT count(*) FROM {_quoted(name)}").fetchone()[0] if _find(db, name) else 0


def _make(ctx, db):
    """Cria a tabela, ou o que falta nela."""
    name, key, merge = _name(ctx, ctx.table["name"]), list(ctx.table.get("key") or ()), ctx.table["how"] == "merge"
    want, unique = {**dict.fromkeys(key if merge else (), "text"), **ctx.table["columns"]}, key if merge else ["_row"]
    new = {column: SQL[type] for column, type in want.items()} | {"_v": "INTEGER NOT NULL DEFAULT 0"} | ({} if merge else {"_row": "TEXT"})
    names = {}
    for column in new:
        if names.setdefault(_folded(column), column) != column:
            ctx.stop(f'SQLite sees "{names[_folded(column)]}" and "{column}" as the same column. Rename one of them in the pipeline.')
    sql = _find(db, name)
    if sql is None:
        columns = ", ".join(f"{_quoted(column)} {type}" for column, type in new.items())
        db.execute(f"CREATE TABLE {_quoted(name)} ({MADE} {columns}, PRIMARY KEY ({_listed(unique)}))")
    elif not re.match(r"CREATE TABLE\b", sql, re.IGNORECASE):
        ctx.stop(f'"{name}" is not a plain table, and rows can only be written to one. Choose another name.')
    else:
        has = {_folded(one): (one, type) for one, type in _has(db, name).items()}
        for column, type in new.items():
            if _folded(column) not in has:
                db.execute(f"ALTER TABLE {_quoted(name)} ADD COLUMN {_quoted(column)} {type}")
        there = [(*has.get(_folded(column), ("", "")), type) for column, type in want.items()]
        wider = {column: (old, type) for column, old, type in there if type in WIDER.get(old, ())}
        if MADE in sql:
            _rebuild(db, name, wider)
        if not _unique(db, name, unique):
            if MADE in sql:
                ctx.stop(f'"{name}" was made with another "key" or "how". Choose another table name, or delete this table and Racky makes it again.')
            index, taken = "_".join([name, "by", *unique]), {_folded(one) for one, in db.execute("SELECT name FROM sqlite_schema")}
            while _folded(index) in taken:
                index += "_"
            db.execute(f"CREATE UNIQUE INDEX {_quoted(index)} ON {_quoted(name)} ({_listed(unique)})")
    if sql is None or MADE in sql:
        _view(db, name)


def _rebuild(db, name, wider):
    """O SQLite não troca o tipo de uma coluna: a tabela é refeita com o mesmo SQL e o tipo novo, na mesma transação. O que a pessoa
    acrescentou nela (colunas, valores padrão, índices) continua, e coluna que não foi escrita por nós não muda de tipo."""
    sql, asked = _find(db, name), "SELECT sql FROM sqlite_schema WHERE tbl_name = ? COLLATE NOCASE AND type IN ('index', 'trigger')"
    wider = {column: (old, new) for column, (old, new) in wider.items() if f"{_quoted(column)} {SQL[old]}" in sql}
    if not wider:
        return
    others = [other for other, in db.execute(asked, [name]) if other]
    for column, (old, new) in wider.items():
        sql = sql.replace(f"{_quoted(column)} {SQL[old]}", f"{_quoted(column)} {SQL[new]}", 1)
    db.create_function("racky_cell", 3, lambda old, new, value: _cell(_rich(value, old), new), deterministic=True)
    names = [*_has(db, name)]
    cells = [f"racky_cell('{wider[one][0]}', '{wider[one][1]}', {_quoted(one)})" if one in wider else _quoted(one) for one in names]
    db.execute(f"CREATE TEMP TABLE _old AS SELECT * FROM {_quoted(name)} ORDER BY rowid")
    db.execute(f"DROP TABLE {_quoted(name)}")
    db.execute(sql)
    db.execute(f"INSERT INTO {_quoted(name)} ({_listed(names)}) SELECT {', '.join(cells)} FROM temp._old ORDER BY rowid")
    db.execute("DROP TABLE temp._old")
    for other in others:
        db.execute(other)


def _view(db, name):
    view, cells = _quoted(f"{name}_view"), []
    for column, type in _has(db, name).items():
        if column not in OURS:
            cells.append(f"CAST({_quoted(column)} AS REAL) AS {_quoted(column)}" if type == "decimal" else _quoted(column))
    start, old = f"CREATE VIEW {view} AS SELECT {MADE} ", _find(db, f"{name}_view")
    sql = f"{start}{', '.join(cells)} FROM {_quoted(name)}"
    if not cells or old == sql or old is not None and not old.startswith(start):
        return  # nada mudou, ou alguém já usa este nome
    if old:
        db.execute(f"DROP VIEW {view}")
    db.execute(sql)


def _save(ctx, db, rows):
    name, key, merge = _name(ctx, ctx.table["name"]), list(ctx.table.get("key") or ()), ctx.table["how"] == "merge"
    has = {_folded(one): type for one, type in _has(db, name).items()}
    names = list(dict.fromkeys([*(key if merge else ()), *ctx.table["columns"]]))

    def cells(row, columns):
        for column in columns:
            try:
                yield _cell(row.get(column), has[_folded(column)])
            except OverflowError:
                ctx.stop(f'"{column}" has a number too big for SQLite. Keep it as text.')
    insert = f"INSERT INTO {_quoted(name)} AS t ({_listed([*names, '_v'])}{'' if merge else ', _row'}) " \
             f"VALUES ({', '.join('?' * (len(names) + (1 if merge else 2)))})"
    if not merge:
        given = zip(rows, ctx.table.get("ids") or _ids(ctx, rows), strict=True)
        db.executemany(f"{insert} ON CONFLICT (_row) DO NOTHING", ([*cells(row, names), row.get("_v") or 0, id] for row, id in given))
        return
    newest = {}
    for row in rows:
        own = tuple(cells(row, key))
        if None in own:
            ctx.stop(f'"{key[own.index(None)]}" is empty in a row, and it is what tells one row from another.')
        if own not in newest or (row.get("_v") or 0) >= (newest[own].get("_v") or 0):
            newest[own] = row
    same = " AND ".join(f"{_quoted(column)} = ?" for column in key)
    changed = ", ".join(f"{_quoted(column)} = excluded.{_quoted(column)}" for column in [*names, "_v"] if column not in key)
    db.executemany(f"DELETE FROM {_quoted(name)} WHERE {same} AND coalesce(_v, -1) < ?",
                   ([*own, row.get("_v") or 0] for own, row in newest.items() if row.get("_deleted")))
    db.executemany(f"{insert} ON CONFLICT ({_listed(key)}) DO UPDATE SET {changed} WHERE excluded._v > coalesce(t._v, -1)",
                   ([*cells(row, names), row.get("_v") or 0] for row in newest.values() if not row.get("_deleted")))


def _folded(name):
    """Como o SQLite compara dois nomes: só as letras sem acento perdem a maiúscula."""
    return re.sub("[A-Z]+", lambda found: found[0].lower(), name)


def _ids(ctx, rows):
    """Quando o motor não diz o id de cada linha: o resumo dela, com a corrida e a vez em que apareceu. Repetir a gravação dá os mesmos."""
    seen = Counter()
    for row in rows:
        text = values.dumps([ctx.run, row])
        seen[text] += 1
        yield hashlib.sha256(f"{seen[text]} {text}".encode("utf-8", "replace")).hexdigest()[:32]


def _unique(db, name, columns):
    """Uma chave ou um índice único com estas colunas exatas, que é o que o ON CONFLICT exige."""
    wanted = {column.lower() for column in columns}
    if {one.lower() for one, in db.execute("SELECT name FROM pragma_table_info(?) WHERE pk", [name])} == wanted:
        return True
    indexes = db.execute('SELECT name FROM pragma_index_list(?) WHERE "unique" AND NOT partial', [name]).fetchall()
    return any({(one or "").lower() for one, in db.execute("SELECT name FROM pragma_index_info(?)", index)} == wanted for index in indexes)


# Células -------------------------------------------------------------------------------------------------------------------------
def _cell(value, type):
    """Um valor nosso como fica no arquivo. Um decimal vira número quando o SQLite o guarda exato, que é quase todo dinheiro; senão fica em
    texto, sem perder algarismo. Hora vai no formato das funções de data dele, sempre em UTC."""
    if value is None:
        return None
    if type == "json":
        return _clean(values.dumps(values.plain(value)))
    if type == "text" and not isinstance(value, str):
        value = values.plain(value)
        return value if value is None or isinstance(value, str) else values.dumps(value)
    if isinstance(value, (Decimal, float)):
        return _number(Decimal(repr(value)) if isinstance(value, float) else value)
    if isinstance(value, datetime):
        return values.plain(value).replace("T", " ").removesuffix("Z")
    if isinstance(value, int) and not -2 ** 63 <= value < 2 ** 63:
        if type != "decimal":
            raise OverflowError
        return str(value)
    if isinstance(value, (dict, list)):
        return _clean(values.dumps(value))
    return _clean(value) if isinstance(value, str) else value if isinstance(value, (int, bytes)) else values.plain(value)


def _number(value):
    if not value.is_finite():
        return None
    if Decimal(repr(float(value))) == value:
        return float(value)
    return int(value) if value == value.to_integral_value() and abs(value) < 2 ** 63 else format(value, "f")


def _clean(text):
    return text.replace("\0", "").encode("utf-8", "replace").decode()  # meio emoji não cabe em UTF-8


def _rich(value, type):
    """O contrário de `_cell`. Num arquivo da pessoa qualquer coluna pode ter qualquer coisa: o que não combina com o tipo vem como está."""
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    if type == "boolean" and value in (0, 1):
        return bool(value)
    if type == "decimal" and isinstance(value, int):
        return Decimal(value)
    if type == "json" and isinstance(value, str):
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(value, parse_float=Decimal)
    return values.rich(value, type) if type in ("decimal", "date", "time") and isinstance(value, str) else value


def _rows(types, rows):
    return [{name: _rich(cell, type) for (name, type), cell in zip(types.items(), row)} for row in rows]


def _cells(types):
    return ", ".join(f"t.{_quoted(name)}" for name in types)


# Arquivo -------------------------------------------------------------------------------------------------------------------------
def _path(ctx):
    path = Path(str(ctx.config.get("file") or "").strip())
    if not path.is_absolute():
        ctx.stop("Choose the SQLite file, with its full path, like /Users/ana/shop.sqlite3." if path.name else
                 "There is no file for these tables here. SQLite only works in a pipeline that runs on this Mac.")
    return path


def _beside(path, end):
    return path.with_name(path.name + end)


def _unfinished(path):
    """O que outro programa ainda não levou para o arquivo principal. Vazio não conta: é só o que o SQLite deixou para trás."""
    return [one for one in (_beside(path, "-wal"), _beside(path, "-journal")) if one.exists() and one.stat().st_size]


@contextlib.contextmanager
def _reading(ctx):
    path = _path(ctx)
    slow = f"Reading {path.name} took too long. If it happens again, add an index on the column that changes, or read fewer rows."
    with _explained(ctx, path, slow), tempfile.TemporaryDirectory(dir=ctx.scratch) as folder:
        stamp = _stamp(path)  # ANTES de abrir: o que for gravado daqui em diante muda o carimbo, e a próxima leitura vê
        if not path.is_file():
            ctx.stop(f"{path} is a folder. Choose the SQLite file itself.")
        with contextlib.closing(_opened(ctx, path, Path(folder, "copy"))) as db:
            _set_up(ctx, db)
            yield db, stamp


def _opened(ctx, path, copy):
    """Para ler um arquivo em modo WAL que ninguém está usando, o SQLite cria dois arquivos ao lado dele. Onde isso não é permitido, lemos
    uma cópia nossa."""
    db = None
    try:
        db = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True, timeout=10, isolation_level=None)
        db.execute("SELECT 1 FROM sqlite_schema").fetchone()
        return db
    except sqlite3.Error as error:
        if db:
            db.close()
        if _code(error) not in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):
            raise
    before = path.stat()
    with path.open("rb") as source, copy.open("wb") as target:
        while piece := source.read(LARGE):
            target.write(piece)
    after = path.stat()
    if _unfinished(path) or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        ctx.retry(f"Another program is in the middle of a change in {path.name}. If it goes on, open that program once so it can finish.")
    return sqlite3.connect(copy, isolation_level=None)


@contextlib.contextmanager
def _writing(ctx):
    """O arquivo só para nós, numa transação. Até o SQLite 3.51.2, duas conexões que gravam no mesmo instante em modo WAL podem estragar o
    arquivo (sqlite.org/wal.html, seção 11), e o do macOS e o de vários Pythons ainda são dessas. O macOS solta a trava se o processo
    morrer."""
    path = _path(ctx)
    with _explained(ctx, path, f"Writing to {path.name} took too long."):
        for one in (path, _beside(path, ".turn")):
            if not one.exists():
                one.touch(mode=0o600)
        with _beside(path, ".turn").open("ab") as turn:
            _wait(ctx, turn)
            with contextlib.closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as db:
                _set_up(ctx, db)
                if path.stat().st_size == 0:
                    db.execute("PRAGMA journal_mode = WAL")  # quem lê não espera quem grava
                db.execute("PRAGMA synchronous = FULL")
                db.execute("PRAGMA fullfsync = ON")  # no macOS só isto esvazia a memória do disco
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                    db.execute("COMMIT")
                finally:
                    if db.in_transaction:
                        db.execute("ROLLBACK")


def _wait(ctx, turn):
    while True:
        try:
            return fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.time() > ctx.deadline - 5:
                ctx.retry("Another step is writing to this file.")
            time.sleep(0.02)


def _set_up(ctx, db):
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    db.create_function("racky_hash", 1, lambda text: int.from_bytes(hashlib.blake2b(text, digest_size=8).digest()) >> 1, deterministic=True)
    db.set_progress_handler(lambda: time.time() > ctx.deadline - 2, 100_000)


def _code(error):
    return getattr(error, "sqlite_errorcode", 0) & 0xFF


@contextlib.contextmanager
def _explained(ctx, path, slow):
    """Cada erro vira uma frase e a decisão certa: tentar de novo ou parar."""
    try:
        yield
    except sqlite3.Error as error:
        code = _code(error)
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            ctx.retry(f"Another program is using {path.name}.")
        if code == sqlite3.SQLITE_INTERRUPT:
            ctx.retry(slow)
        if code == sqlite3.SQLITE_FULL:
            ctx.retry("This Mac has no free space left.")
        if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            ctx.stop(f"{path.name} is damaged or is not a SQLite file.")
        ctx.stop(f"SQLite answered: {str(error).rstrip('.')}.")
    except PermissionError:
        ctx.stop(f"macOS does not let Racky use {path}. If it belongs to another app, allow Racky in System Settings, Privacy & Security, "
                 "Full Disk Access.")
    except OSError as error:
        ctx.stop(f"Racky could not use {path}: {error.strerror or error}.")


def _find(db, name):
    """O SQL que criou a tabela ou a vista; None quando não existe."""
    found = db.execute("SELECT sql FROM sqlite_schema WHERE name = ? COLLATE NOCASE AND type IN ('table', 'view')", [name]).fetchone()
    return found and (found[0] or "")


def _has(db, name):
    """As colunas, com o tipo nosso que o nome do tipo delas diz; "" quando não diz nenhum."""
    return {one: KNOWN.get(re.split(r"\W", type.upper(), maxsplit=1)[0], "text" if re.search("CHAR|CLOB|TEXT", type.upper()) else "")
            for one, type in db.execute("SELECT name, type FROM pragma_table_xinfo(?) WHERE hidden <> 1", [name])}


def _numbered(db, name):
    """Como pedir o número de cada linha; None quando a tabela não tem (uma vista, ou WITHOUT ROWID)."""
    asked = "SELECT 1 FROM pragma_table_list WHERE schema = 'main' AND name = ? COLLATE NOCASE AND type = 'table' AND NOT wr"
    found, has = db.execute(asked, [name]), {one.lower() for one in _has(db, name)}
    return next((one for one in ("rowid", "_rowid_", "oid") if one not in has), None) if found.fetchone() else None


def _name(ctx, text):
    name = str(text).strip()
    name = name[1:-1].replace('""', '"') if len(name) > 2 and name[0] == name[-1] == '"' else name
    if not name or "\0" in name or name.lower().startswith("sqlite_"):
        ctx.stop(f'"{name[:80]}" is not a name for a table. Write one like orders.')
    return name


def _column(ctx, types, column):
    for name in types:
        if name.lower() == column.strip('"').lower():
            return name
    ctx.stop(f'There is no column "{column}" here. The columns are: {", ".join(list(types)[:30])}.')


def _quoted(name):
    return '"' + name.replace('"', '""') + '"'


def _listed(names):
    return ", ".join(map(_quoted, names))
