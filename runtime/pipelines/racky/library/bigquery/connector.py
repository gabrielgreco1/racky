"""BigQuery: grava numa tabela, e lê uma tabela ou uma consulta, pela API REST v2.

O PREÇO MANDA NO DESENHO
O BigQuery cobra pelos bytes que lê: uns US$ 6,25 por TiB, e o primeiro de cada mês é de graça. Um MERGE que troca linhas lê a tabela inteira
(numa dividida por mês, os meses que ele muda): de minuto em minuto, uma tabela de 1 GB leria 40 TiB por mês. Por isso:
- é um MERGE só por gravação, com um teto de bytes (`maximumBytesBilled`): passou dele, o Google recusa sem cobrar;
- quem gastou mais que o ritmo do mês espera (`_paced`), pela conta de verdade das anteriores: o mês cabe no TiB de graça, ou em
  `monthly_usd`. O TiB é um só para a conta inteira: as tabelas em que gravamos num dataset o dividem (`_sharing`);
- as linhas chegam por carga (load job), que é de graça, e não por insertAll, que cobra por linha. Uma tabela só aceita 1.500 cargas por
  dia: a de passagem é nova a cada gravação, e some sozinha em um dia se nós não a apagarmos.

UM MERGE POR VEZ
Dois MERGE ao mesmo tempo que só inserem não brigam entre si, e a mesma chave fica com duas linhas. Basta o nosso processo morrer esperando a
resposta e o motor tentar de novo. Por isso existe a vez (`_turn`): uma tabelinha vazia ao lado guarda, na descrição, o número do último
trabalho. Só entra quem viu esse trabalho terminar e trocou o número antes de qualquer outro (`If-Match`). O trabalho anunciado que nunca
começou tem o número queimado, para que o processo que o anunciou não acorde depois e rode junto.

COMO NENHUMA LINHA SE PERDE NA LEITURA
Com uma coluna que diz o que mudou, lemos sempre de uma semana antes do maior valor já visto: a carga de hoje pode trazer linhas de ontem, e
horas iguais não se perdem. O que está nessa semana é conferido por somas, hora por hora (`_look`), e só volta a hora que mudou. Uma linha
pode chegar duas vezes (o motor descarta a repetida), mas nunca faltar. A que tem a coluna vazia é conferida também. Data no futuro é
entregue, mas não vira ponto de partida. Se nada mais existe do ponto de partida para cima, a tabela foi refeita: começa de novo.
O texto da conferência só muda quando algo mudou, e uma consulta repetida sobre tabelas iguais o BigQuery responde de graça.
Fica de fora a linha antiga que mudou sem mudar a coluna, e a que aparece com mais de uma semana de atraso.

QUEM SÓ LÊ PEDE SÓ PARA LER
Toda leitura vai por `jobs.query` (`_ask`): o Google a aceita com a permissão `bigquery.readonly`, e `jobs.insert`, por onde vai o que grava, não.
"""

import base64
import contextlib
import hashlib
import json
import math
import re
import time
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import NamedTuple

from racky import values
from racky.http import RETRY, HTTPError, Unreachable

API = "https://bigquery.googleapis.com/bigquery/v2"
UPLOAD = "https://bigquery.googleapis.com/upload/bigquery/v2"
TIB, PRICE = 2 ** 40, 6.25              # o primeiro do mês é de graça; cada outro custa isto, em dólares
MONTH, BURST = 30 * 86_400, 7 * 86_400  # segundos; e quanto do mês pode ser gasto de uma vez, para a primeira carga não se arrastar
ROOM = 100 * 2 ** 20                    # folga dos tetos: cada tabela citada conta como 10 MB, por menor que seja
CHEAP = 100 * 2 ** 20                   # até este tamanho, procurar as linhas mais novas custa menos de um décimo de centavo
PAGE = 5000
DAY = 86_400_000_000                    # em microssegundos, como todo número tirado de uma data aqui
LATE, FAR = 7 * DAY, 40 * DAY           # quanto uma linha pode chegar atrasada; o que está além disto no futuro é conferido junto
EPOCH = datetime(1970, 1, 1)
OURS = {"_v", "_row", "_deleted", *values.MARKS}
MADE = {"made_by": "racky"}             # a etiqueta da tabela que nós criamos: só nela trocamos o tipo de uma coluna
TURN = "_racky_turn_"                    # o começo do nome da tabelinha de cada tabela em que gravamos
GUARD = "Racky uses this empty table to write one batch at a time. Do not delete it while a pipeline runs."
SQL = {"text": "STRING", "integer": "INT64", "decimal": "NUMERIC", "boolean": "BOOL", "date": "DATE", "time": "TIMESTAMP", "json": "JSON",
       "bytes": "BYTES"}
OLD = {"INTEGER": "INT64", "FLOAT": "FLOAT64", "BOOLEAN": "BOOL", "RECORD": "STRUCT"}  # como a API ainda chama alguns tipos
NUMBERS = ("INT64", "NUMERIC", "BIGNUMERIC")  # cada um cabe no seguinte, e o ALTER troca um pelo outro
MOST = {"NUMERIC": Decimal("1E+29"), "BIGNUMERIC": Decimal("5.78E+38")}
MOMENTS = ("DATE", "DATETIME", "TIMESTAMP")
WIDER = {"INT64": ("NUMERIC", "BIGNUMERIC", "STRING", "JSON"), "NUMERIC": ("BIGNUMERIC", "STRING", "JSON"), "STRING": ("JSON",),
         "DATE": ("TIMESTAMP", "STRING", "JSON"), **dict.fromkeys(("BIGNUMERIC", "BOOL", "TIMESTAMP", "BYTES"), ("STRING", "JSON"))}
CASTS = {"STRING": "{0}", "BYTES": "FROM_BASE64({0})", "JSON": "PARSE_JSON({0}, wide_number_mode=>'round')",
         "DATETIME": "DATETIME(CAST({0} AS TIMESTAMP), 'UTC')",
         **{one: f"CAST({{0}} AS {one})" for one in (*NUMBERS, "FLOAT64", "BOOL", "DATE", "TIMESTAMP", "TIME")}}
AS_TEXT = {"TIMESTAMP": "FORMAT_TIMESTAMP('%FT%H:%M:%E*SZ', {0}, 'UTC')", "BYTES": "TO_BASE64({0})"}
AGAIN = {"backendError", "internalError", "jobBackendError", "jobInternalError", "rateLimitExceeded", "jobRateLimitExceeded", "quotaExceeded",
         "apiLimitExceeded", "storageUnusable", "tableUnavailable"}
PROJECT = r"([\w.-]+:)?\w[\w-]*"
BUSY = re.compile("concurrent update|conflicting update|too many dml statements|queued for too long", re.IGNORECASE)
CHANGES = re.compile("updat|modif|chang|delet|cancel|expir|birth|born")  # datas ruins para dividir uma tabela por mês


class Place(NamedTuple):
    """Uma tabela, e o projeto em que os trabalhos rodam: é ele que paga."""

    payer: str
    project: str
    dataset: str
    table: str
    location: str = ""

    @property
    def sql(self):
        return f"`{self.project}.{self.dataset}.{self.table}`"

    @property
    def path(self):
        return f"projects/{self.project}/datasets/{self.dataset}/tables/{urllib.parse.quote(self.table, safe='')}"

    @property
    def reference(self):
        return {"projectId": self.project, "datasetId": self.dataset, "tableId": self.table}


def test(ctx):
    found = [ctx.values["project"]] if ctx.values.get("project") else _projects(ctx)
    if not found:
        ctx.stop("This sign-in sees no Google Cloud project. Create one, or ask for the BigQuery User role in the project of your team.")
    return {"account": found[0] if len(found) == 1 else f"{found[0]} and {len(found) - 1} more"}


# Fonte ---------------------------------------------------------------------------------------------------------------------------
class Cursor(NamedTuple):
    """A coluna que diz o que mudou. Todo valor dela vira um inteiro: microssegundos, quando é data ou hora."""

    name: str
    type: str

    @property
    def sql(self):
        return f"t.{_quoted(self.name)}"

    def number(self, cell):
        if self.type in ("DATE", "DATETIME"):
            return (datetime.fromisoformat(cell) - EPOCH) // timedelta(microseconds=1)
        return math.floor(Decimal(cell))

    def literal(self, number):
        if self.type not in MOMENTS:
            return str(number)
        text = str(EPOCH + timedelta(microseconds=number))
        return f"DATE '{text[:10]}'" if self.type == "DATE" else f"{self.type} '{text}{'+00' if self.type == 'TIMESTAMP' else ''}'"

    def since(self, number):
        """De onde ler de novo. Um número pode ser uma data em segundos ou em milissegundos: a folga cresce com ele, e dá uma semana em
        qualquer unidade. Numa data ela começa à meia-noite: o texto da consulta fica igual o dia todo."""
        if self.type in MOMENTS:
            return max((number - LATE) // DAY * DAY, (datetime.min - EPOCH) // timedelta(microseconds=1))
        return number - max(1000, abs(number) // 2900)

    def part(self, since):
        """Em que hora, dia ou faixa de números uma linha cai."""
        if self.type in MOMENTS:
            start = self.sql if self.type == "DATE" else f"{self.type}_TRUNC({self.sql}, HOUR)"
            return f"LEAST({start}, {self.literal(since + FAR)})"
        size = 2 ** (max(1000, abs(since) // 2900).bit_length() - 8)
        return f"LEAST(CAST(FLOOR({self.sql} / {size}) AS INT64), {since // size + 1000})"


def fetch(ctx):
    """A posição: `from` (o maior valor já visto) e `seen` (as somas de cada parte da folga). No meio de uma leitura: `job` e `place` (a
    consulta, que o BigQuery guarda por um dia), `at` (a próxima linha dela), `top` (o maior valor até aqui) e `next` (as somas novas)."""
    name, query, column = (str(ctx.config.get(one) or "").strip() for one in ("table", "query", "cursor"))
    if bool(name) == bool(query):
        ctx.stop("Choose a table or write a query: one of them.")
    payer = _project(ctx)
    source = _place(ctx, name, payer).sql if name else "(\n" + query.rstrip("; \n\t") + "\n)"
    shape = _shape(ctx, payer, source) if query or column else ()
    cursor = _cursor(ctx, shape, column) if column else None
    about = hashlib.sha256(f"{payer}\0{source}\0{cursor}".encode("utf-8", "replace")).hexdigest()[:16]
    state = ctx.cursor if isinstance(ctx.cursor, dict) and ctx.cursor.get("about") == about else {"about": about}
    if "job" not in state:
        where, seen = _look(ctx, payer, source, cursor, state) if "from" in state else ("", {})
        if where is None:
            return
        job = _ask(ctx, payer, f"SELECT * FROM {source} AS t{where}", _most(ctx))
        state = {**state, "job": job["jobId"], "place": job.get("location") or "", "at": 0, "top": None, "next": seen}
    yield from _pages(ctx, payer, cursor, state)


def _look(ctx, payer, source, cursor, state):
    """O que mudou do ponto de partida para cima: (a condição para ler só isso, as somas de agora). None quando nada mudou."""
    since = cursor.since(state["from"])
    part, start = cursor.part(since), f"{cursor.sql} >= {cursor.literal(since)}"
    _, rows = _all(ctx, payer, f"SELECT {part} AS part, COUNT(*) AS n, BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(t))) AS mark "
                               f"FROM {source} AS t WHERE {start} OR {cursor.sql} IS NULL GROUP BY part", _most(ctx))
    seen = {}
    for cell, count, mark in rows:
        seen["" if cell is None else str(cursor.number(cell))] = f"{count} {mark}"
    if not any(seen):
        return "", {}  # nem as linhas que já vimos estão mais lá
    changed = [one for one in seen if seen[one] != state["seen"].get(one)]
    numbers, where = sorted(int(one) for one in changed if one), []
    if numbers:
        first = numbers[0] if cursor.type in MOMENTS else since  # numa tabela dividida por data, só os dias que mudaram são lidos
        where.append(f"({cursor.sql} >= {cursor.literal(first)} AND {part} IN ({', '.join(map(cursor.literal, numbers))}))")
    if "" in changed:
        where.append(f"{cursor.sql} IS NULL")
    return (" WHERE " + " OR ".join(where) if where else None), seen


def _pages(ctx, payer, cursor, state):
    """O resultado não muda enquanto é lido, então a posição nele é o número da linha. Cada página é entregue com a posição de depois dela."""
    latest = (ctx.now + 14 * 3600) * 1_000_000  # uma hora sem fuso pode ser a de um lugar adiantado até 14 horas
    while True:
        page = _results(ctx, payer, state, state["at"])
        if page is None:  # passou de um dia: a consulta roda de novo na próxima vez
            ctx.cursor = {one: state[one] for one in ("about", "from", "seen") if one in state}
            yield {"rows": []}
            return
        rows, fields = _cells(page), (page.get("schema") or {}).get("fields") or []
        if cursor and rows:
            spot = [field["name"] for field in fields].index(cursor.name)
            numbers = [cursor.number(row[spot]) for row in rows if row[spot] is not None]
            seen = [one for one in (state["top"], *numbers) if one is not None and (cursor.type not in MOMENTS or one <= latest)]
            state = {**state, "top": max(seen, default=None)}
        state = {**state, "at": state["at"] + len(rows)}
        done = page.get("jobComplete") and (not rows or state["at"] >= int(page["totalRows"]))
        ctx.cursor = _after(state, cursor) if done else state
        if rows or done or ctx.hurry():
            yield {"rows": _rows(fields, rows)}
        if done or ctx.hurry():
            return


def _after(state, cursor):
    if cursor is None:
        return None  # sem coluna, a próxima vez lê tudo
    known = [one for one in (state.get("from"), state["top"]) if one is not None]
    return {"about": state["about"], **({"from": max(known), "seen": state["next"]} if known else {})}


def _shape(ctx, payer, source):
    """As colunas, sem gastar nada: com `dryRun` o BigQuery confere a consulta e não a roda."""
    query = {"query": f"SELECT * FROM {source} AS t", "useLegacySql": False, "dryRun": True}
    found = _call(ctx, "POST", f"projects/{payer}/queries", json=query, repeat=True).json()
    if found.get("statementType", "SELECT") != "SELECT" or "schema" not in found:  # um ")" no meio dela fecharia o nosso SELECT
        ctx.stop("This query does more than read. Use one query that starts with select.")
    return found["schema"]["fields"]


def _cursor(ctx, fields, column):
    found = next((field for field in fields if field["name"].lower() == column.strip("`").lower()), None)
    if found is None:
        ctx.stop(f'There is no column "{column}" here. The columns are: {", ".join(field["name"] for field in fields[:30])}.')
    if _type(found) not in (*MOMENTS, *NUMBERS):
        ctx.stop(f'"{column}" is {_type(found)}, so Racky cannot tell what is new by it. Choose a date, a time or a whole number. In a query, '
                 f"write something like timestamp({column}) as {column}.")
    return Cursor(found["name"], _type(found))


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    _ready(ctx, _place(ctx, ctx.table["name"]))


def write(ctx, rows):
    if not rows:
        return
    place = _place(ctx, ctx.table["name"])
    table = _ready(ctx, place, rows)
    place = place._replace(location=table["location"])
    keys, columns, lines = _lines(ctx, table, rows)
    data = b"".join(json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode() + b"\n" for line in lines)
    # O mesmo lote numa tabela que alguém apagou e nós refizemos é outro lote.
    mark = hashlib.sha256(f"{table['creationTime']} {keys} {columns} ".encode() + data).hexdigest()[:32]
    staging = _load(ctx, place, len(columns), data)
    try:
        _change(ctx, place, _merge(ctx, place, staging, keys, columns, _span(ctx, table, keys, columns, lines)), mark)
    finally:
        with contextlib.suppress(HTTPError, Unreachable):
            ctx.http.delete(f"{API}/{staging.path}", tries=2)


def read(ctx, limit):
    """As linhas mais novas. Numa tabela grande, procurá-las leria a tabela inteira: dela vêm as do fim, que o BigQuery lista de graça."""
    place = _place(ctx, ctx.table["name"])
    table = _get(ctx, place)
    if table is None:
        return []
    fields = (table.get("schema") or {}).get("fields") or []
    if int(table["numBytes"]) <= CHEAP and "_v" in _has(table):
        sql = f"SELECT * FROM {place.sql} ORDER BY _v DESC LIMIT {int(limit)}"
        fields, rows = _all(ctx, place.payer, sql, 2 * CHEAP, table["location"])
    else:
        params = {"maxResults": limit, "startIndex": max(0, int(table["numRows"]) - limit), "formatOptions.useInt64Timestamp": "true"}
        rows = _cells(_call(ctx, "GET", f"{place.path}/data", params=params).json())[::-1]
    return [{name: value for name, value in row.items() if name not in OURS} for row in _rows(fields, rows)]


def count(ctx):
    table = _get(ctx, _place(ctx, ctx.table["name"]))
    return int(table["numRows"]) if table else 0


def _ready(ctx, place, rows=()):
    """A tabela como está, depois de criada ou de ganhar o que falta."""
    want = _wanted(ctx, rows)
    table = _get(ctx, place) or _create(ctx, place, want)
    if table.get("type", "TABLE") != "TABLE":
        ctx.stop(f'"{place.table}" is not a plain table in BigQuery, and rows can only be written to one. Choose another name.')
    place, has = place._replace(location=table["location"]), _has(table)
    missing = [f"ADD COLUMN IF NOT EXISTS {_quoted(column)} {type}" for column, type in want.items() if column.lower() not in has]
    ours = MADE.items() <= (table.get("labels") or {}).items()
    there = [(*has.get(column.lower(), ("", "")), type) for column, type in want.items() if ours]
    wider = {column.lower(): type for column, old, type in there if type in WIDER.get(old, ())}
    if missing:
        _run(ctx, place, f"ALTER TABLE {place.sql} {', '.join(missing)}")
    for column in [one for one in wider if {wider[one], has[one][1]} <= {*NUMBERS}]:
        _run(ctx, place, f"ALTER TABLE {place.sql} ALTER COLUMN {_quoted(has[column][0])} SET DATA TYPE {wider.pop(column)}")
        missing.append(column)
    if wider:
        _rebuild(ctx, place, table, wider)
    return _get(ctx, place) if missing or wider else table


def _wanted(ctx, rows):
    """O tipo de cada coluna. Um número vai para o menor tipo que guarda todos os algarismos dele: NUMERIC tem 9 casas, BIGNUMERIC tem 38."""
    want = {**dict.fromkeys(_keys(ctx), "STRING"), **{column: SQL[type] for column, type in ctx.table["columns"].items()}, "_v": "INT64"}
    names = {}
    for column, type in want.items():
        if names.setdefault(column.lower(), column) != column:
            ctx.stop(f'BigQuery sees "{names[column.lower()]}" and "{column}" as the same column. Rename one of them in the pipeline.')
        if type in NUMBERS:
            sizes = (_size(row.get(column)) for row in rows)
            want[column] = NUMBERS[max(sizes, default=0) if type == "INT64" else max([1, *sizes])]
    return want


def _create(ctx, place, want):
    split, keys = _split(ctx, want), [one for one in _keys(ctx) if ctx.table["how"] == "merge"][:4]
    body = {"tableReference": place.reference, "labels": MADE, "schema": {"fields": [{"name": one, "type": type} for one, type in want.items()]},
            **({"timePartitioning": {"type": "MONTH", "field": split}} if split else {}),
            **({"clustering": {"fields": keys}} if keys and "BYTES" not in {want[one] for one in keys} else {})}
    if _call(ctx, "POST", _beside(place), json=body, also=(404, 409), repeat=True).status == 404:
        where = str(ctx.config.get("location") or "").strip()
        if not where:
            ctx.stop(f'There is no dataset "{place.dataset}" in {place.project}. Create it in BigQuery, or fill in "Location" and Racky creates '
                     "it there. The location cannot be changed later.")
        dataset = {"datasetReference": {"projectId": place.project, "datasetId": place.dataset}, "location": where, "labels": MADE}
        _call(ctx, "POST", f"projects/{place.project}/datasets", json=dataset, also=(409,), repeat=True)
        _call(ctx, "POST", _beside(place), json=body, also=(409,), repeat=True)
    return _get(ctx, place) or ctx.retry("BigQuery has not finished creating the table.")


def _split(ctx, want):
    """A data que divide a tabela em meses. Por mês, porque uma gravação pode mexer em no máximo 4.000 partes. Melhor a que não muda depois:
    quando ela muda, a linha troca de mês, e os dois são cobrados."""
    chosen, keys = str(ctx.config.get("partition") or "").strip(), _keys(ctx)
    if chosen and want.get(chosen) not in MOMENTS:
        ctx.stop(f'"{chosen}" is not a column with a date or a time, so the table cannot be split by it.')
    dates = [column for column, type in want.items() if type in MOMENTS]
    return chosen or min(dates, key=lambda one: (one not in keys, bool(CHANGES.search(one)), want[one] == "DATE"), default="")


def _rebuild(ctx, place, table, wider):
    """O que o ALTER não troca, como um número que virou texto: a tabela é refeita de uma vez só, igual ao que era. Só as que nós criamos."""
    has, split = _has(table), (table.get("timePartitioning") or {}).get("field", "")
    if split.lower() in wider:
        ctx.stop(f'"{split}" splits this table by month in BigQuery, so it has to stay {has[split.lower()][1]}, and now it came as '
                 f"{wider[split.lower()]}. Keep its type in the pipeline, or choose another table.")
    cells = []
    for column, type in wider.items():
        name, old = has[column]
        how = AS_TEXT.get(old, "CAST({0} AS STRING)") if type == "STRING" else "TO_JSON({0})" if type == "JSON" else "TIMESTAMP({0}, 'UTC')"
        cells.append(f"{how.format(_quoted(name))} AS {_quoted(name)}")
    by = ", ".join(map(_quoted, (table.get("clustering") or {}).get("fields") or ()))
    _change(ctx, place, f"CREATE OR REPLACE TABLE {place.sql} "
                        + (f"PARTITION BY {has[split.lower()][1]}_TRUNC({_quoted(split)}, MONTH) " if split else "")
                        + (f"CLUSTER BY {by} " if by else "")
                        + f"OPTIONS (labels = [('made_by', 'racky')]) AS SELECT * REPLACE ({', '.join(cells)}) FROM {place.sql}")


def _lines(ctx, table, rows):
    """(a chave, as colunas com o tipo delas, uma linha de passagem por linha). Na tabela de passagem tudo é texto, em c0, c1...: quem dá o
    tipo é o MERGE, pelo da coluna de destino. Assim a carga nunca falha por uma linha, e uma tabela da pessoa serve como está."""
    has, keys, append = _has(table), _keys(ctx), ctx.table["how"] != "merge"
    names = list(dict.fromkeys([*keys, *ctx.table["columns"]]))
    columns, lines = [has[name.lower()] for name in names], []
    for name, type in columns:
        if type not in CASTS:
            ctx.stop(f'"{name}" is {type} in BigQuery, and Racky cannot write to it. Use another name for this column.')
    for n, (row, id) in enumerate(zip(rows, ctx.table.get("ids") or _ids(ctx, rows) if append else rows, strict=True)):
        cells = [_cell(ctx, name, id if append and name == "_row" else row.get(name), type) for name, (_, type) in zip(names, columns)]
        if None in cells[:len(keys)]:
            ctx.stop(f'"{keys[cells.index(None)]}" is empty in a row, and it is what tells one row from another.')
        line = {f"c{at}": cell for at, cell in enumerate(cells) if cell is not None}
        lines.append({**line, "v": row.get("_v") or 0, "n": n, "gone": bool(row.get("_deleted"))})
    return keys, columns, lines


def _ids(ctx, rows):
    """Quando o motor não diz o id de cada linha: o resumo dela, com a corrida e a vez em que apareceu. Repetir a gravação dá os mesmos."""
    seen = {}
    for row in rows:
        text = values.dumps([ctx.run, row])
        seen[text] = seen.get(text, 0) + 1
        yield hashlib.sha256(f"{seen[text]} {text}".encode("utf-8", "replace")).hexdigest()[:32]


def _load(ctx, place, width, data):
    """Uma tabela de passagem nova, já com as linhas."""
    token = uuid.uuid4().hex
    staging = place._replace(table=f"_racky_in_{token}")
    fields = [*({"name": f"c{n}", "type": "STRING"} for n in range(width)), {"name": "v", "type": "INT64"}, {"name": "n", "type": "INT64"},
              {"name": "gone", "type": "BOOL"}]
    body = {"tableReference": staging.reference, "schema": {"fields": fields}, "expirationTime": str(int(ctx.now + 86_400) * 1000)}
    _call(ctx, "POST", _beside(staging), json=body, also=(409,), repeat=True)
    load = {"destinationTable": staging.reference, "sourceFormat": "NEWLINE_DELIMITED_JSON", "writeDisposition": "WRITE_TRUNCATE"}
    job = {"jobReference": {"projectId": place.payer, "jobId": f"racky_{token}", "location": place.location},
           "configuration": {"load": load, "labels": MADE}}
    edge = f"--{token}".encode()
    body = b"\r\n".join([edge, b"Content-Type: application/json; charset=UTF-8", b"", json.dumps(job).encode(),
                         edge, b"Content-Type: application/octet-stream", b"", data, edge + b"--", b""])
    _call(ctx, "POST", f"projects/{place.payer}/jobs", root=UPLOAD, params={"uploadType": "multipart"}, data=body, also=(409,), repeat=True,
          headers={"content-type": f"multipart/related; boundary={token}"}, timeout=60 + len(body) / 100_000)
    _checked(ctx, _ended(ctx, place, f"racky_{token}"))
    return staging


def _merge(ctx, place, staging, keys, columns, span):
    """De cada chave, a mais nova do lote. Ela só entra no lugar da que está lá se o `_v` for maior: repetir a gravação não muda nada."""
    cells = ", ".join(f"{CASTS[type].format(f'c{n}')} AS c{n}" for n, (_, type) in enumerate(columns))
    spot = {_quoted(name): f"S.c{n}" for n, (name, _) in enumerate(columns)} | {"_v": "S.v"}
    same = " AND ".join(f"T.{name} = {cell}" for name, cell in list(spot.items())[:len(keys)])
    changed = ", ".join(f"{name} = {cell}" for name, cell in list(spot.items())[len(keys):])
    lines = [f"MERGE {place.sql} AS T",
             f"USING (SELECT * FROM (SELECT {cells}, v, n, gone FROM {staging.sql}) WHERE TRUE",
             f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(f'c{n}' for n in range(len(keys)))} ORDER BY v DESC, n DESC) = 1) AS S",
             f"ON {same}{span}"]
    if ctx.table["how"] == "merge":  # sem estas duas, o BigQuery só cobra a coluna da chave
        lines += ["WHEN MATCHED AND S.v > IFNULL(T._v, -1) AND S.gone THEN DELETE",
                  f"WHEN MATCHED AND S.v > IFNULL(T._v, -1) THEN UPDATE SET {changed}"]
    lines.append(f"WHEN NOT MATCHED AND NOT S.gone THEN INSERT ({', '.join(spot)}) VALUES ({', '.join(spot.values())})")
    return "\n".join(lines)


def _span(ctx, table, keys, columns, lines):
    """Os dias deste lote, para o MERGE não ler os outros meses. Só quando a data faz parte da chave, ou quando só acrescentamos: se ela pode
    mudar, a linha antiga está em outro mês e viraria duas."""
    split = (table.get("timePartitioning") or {}).get("field", "")
    n = next((n for n, (name, _) in enumerate(columns) if name.lower() == split.lower()), None)
    if n is None or n >= len(keys) and ctx.table["how"] == "merge" or not all(f"c{n}" in line for line in lines):
        return ""
    name, type = columns[n]
    days = [line[f"c{n}"][:10] for line in lines]
    if type == "DATE":
        return f" AND T.{_quoted(name)} BETWEEN DATE '{min(days)}' AND DATE '{max(days)}'"
    zone = "+00" if type == "TIMESTAMP" else ""
    return f" AND T.{_quoted(name)} BETWEEN {type} '{min(days)} 00:00:00{zone}' AND {type} '{max(days)} 23:59:59.999999{zone}'"


# A vez ---------------------------------------------------------------------------------------------------------------------------
def _change(ctx, place, sql, mark=""):
    """Roda um trabalho que muda as linhas da tabela, um de cada vez. Um só nunca gasta mais que uma semana do que o mês permite."""
    id = _turn(ctx, place, mark)
    if id:
        _start(ctx, place.payer, sql, int(_rate(ctx) * BURST), place.location, id)
        if not _worked(_checked(ctx, _ended(ctx, place, id))):
            ctx.retry("Another process was writing to this table.", after=5)


def _turn(ctx, place, mark):
    """O número que o próximo trabalho deve ter. None quando este mesmo lote já foi gravado, e só a resposta se perdeu."""
    guard = _guard(place)
    while True:
        now = _get(ctx, guard)
        if now is None:
            _call(ctx, "POST", _beside(guard), json={"tableReference": guard.reference, "description": GUARD}, also=(409,), repeat=True)
            continue
        last, owed = _noted(now), 0
        if last:
            job = _ended(ctx, place, last["job"])
            if mark and mark == last["mark"] and _worked(job):
                return None
            rate = _rate(ctx, _sharing(ctx, place))
            owed = _owed(ctx, last, job, rate)
            _paced(ctx, owed, _billed(job), rate)
        mine = {"job": f"racky_{uuid.uuid4().hex}", "mark": mark, "owed": owed}
        body = {"description": f"{GUARD} {json.dumps(mine)}", "expirationTime": str(int(ctx.now + 60 * 86_400) * 1000)}
        if _call(ctx, "PATCH", guard.path, json=body, headers={"if-match": now["etag"]}, also=(404, 412)).status == 200:
            return mine["job"]


def _guard(place):
    return place._replace(table=TURN + place.table)


def _noted(guard):
    text = guard.get("description") or ""
    return json.loads(text[text.index("{"):]) if "{" in text else {}


def _worked(job):
    """Terminou bem, e não é a consulta vazia com que `_ended` queima um número."""
    return "errorResult" not in job["status"] and job["statistics"].get("query", {}).get("statementType") != "SELECT"


def _billed(job):
    """Quem reserva capacidade não paga por byte."""
    facts = job["statistics"]
    return 0 if "reservation_id" in facts else int((facts.get("query") or {}).get("totalBytesBilled") or 0)


def _owed(ctx, last, job, rate):
    """Os bytes lidos adiante do ritmo do mês, que os paga com o passar do tempo."""
    return max(0, round(last["owed"] + _billed(job) - max(0, ctx.now - int(job["statistics"]["creationTime"]) / 1000) * rate))


def _paced(ctx, owed, likely, rate):
    """Até uma semana adiante, nada muda: é o que deixa a primeira carga andar. Daí em diante, cada gravação espera o que a anterior custou:
    1% do mês em bytes, 1% do mês em tempo. A próxima deve custar o mesmo (`likely`), e é ela que não pode passar da semana."""
    wait = round((owed + min(likely, rate * BURST)) / rate - BURST)
    if wait > 0:
        ctx.retry("This table already used its share of the month in BigQuery, so the new rows wait. To write sooner, raise \"Monthly budget\".",
                  after=wait)


def _sharing(ctx, place):
    """Em quantas tabelas deste dataset nós gravamos: a vez de cada uma some sozinha depois de dois meses parada."""
    found, params = 0, {"maxResults": 1000}
    while True:
        page = _call(ctx, "GET", _beside(place), params=params).json()
        found += sum(one["tableReference"]["tableId"].startswith(TURN) for one in page.get("tables") or ())
        if not page.get("nextPageToken"):
            return max(found, 1)
        params["pageToken"] = page["nextPageToken"]


def _rate(ctx, tables=1):
    """Bytes por segundo que cabem no mês, já contando a semana que pode ser gasta de uma vez."""
    return TIB * (1 / tables + _amount(ctx, "monthly_usd", 0) / PRICE) / (MONTH + BURST)


# Trabalhos -----------------------------------------------------------------------------------------------------------------------
def _start(ctx, payer, sql, most=0, location="", id=""):
    """Manda uma consulta rodar. O número é nosso: pedir de novo, quando a resposta se perde, não roda duas vezes."""
    job = {"projectId": payer, "jobId": id or f"racky_{uuid.uuid4().hex}", **({"location": location} if location else {})}
    query = {"query": sql, "useLegacySql": False, **({"maximumBytesBilled": str(most)} if most else {})}
    body = {"jobReference": job, "configuration": {"query": query, "labels": MADE}}
    answer = _call(ctx, "POST", f"projects/{payer}/jobs", json=body, also=(409,), repeat=True)
    return answer.json()["jobReference"] if answer.status == 200 else job


def _ask(ctx, payer, sql, most, location=""):
    """O mesmo para o que só lê. As linhas vêm por `_results`; `requestId` faz o pedido repetido achar a consulta que já roda."""
    query = {"query": sql, "useLegacySql": False, "maximumBytesBilled": str(most), "labels": MADE, "maxResults": 1, "requestId": str(uuid.uuid4()),
             **({"location": location} if location else {})}
    return _call(ctx, "POST", f"projects/{payer}/queries", json=query, repeat=True, timeout=60).json()["jobReference"]


def _run(ctx, place, sql):
    _checked(ctx, _ended(ctx, place, _start(ctx, place.payer, sql, location=place.location)["jobId"]))


def _job(ctx, place, id):
    answer = _call(ctx, "GET", f"projects/{place.payer}/jobs/{id}", params={"location": place.location}, also=(404,))
    return answer.json() if answer.status == 200 else None


def _ended(ctx, place, id):
    """Espera um trabalho acabar: ele roda no Google, e continua mesmo que nós paremos. O que nunca começou tem o número queimado com uma
    consulta que não lê nada: se quem o anunciou ainda for tentar, o Google recusa."""
    pause = 0.25
    while True:
        job = _job(ctx, place, id)
        if job is None:
            _start(ctx, place.payer, "SELECT 1", location=place.location, id=id)
        elif job["status"]["state"] == "DONE":
            return job
        if time.time() + pause > ctx.deadline - 5:
            ctx.retry("BigQuery is still writing the last batch.", after=15)
        time.sleep(pause)
        pause = min(pause * 1.5, 5)


def _checked(ctx, job):
    error = job["status"].get("errorResult")
    if error:
        _refused(ctx, {error.get("reason")}, error.get("message") or "")
    return job


def _results(ctx, payer, job, at):
    """Uma página do resultado de uma consulta, ou nada se ela ainda roda (o BigQuery segura a resposta por uns segundos). None: já venceu."""
    params = {"location": job["place"] or None, "startIndex": at, "maxResults": PAGE, "timeoutMs": 10_000, "formatOptions.useInt64Timestamp": "true"}
    answer = _call(ctx, "GET", f"projects/{payer}/queries/{job['job']}", params=params, also=(404,), timeout=60)
    return answer.json() if answer.status == 200 else None


def _all(ctx, payer, sql, most, location=""):
    """(as colunas, as linhas) de uma consulta com pouco resultado."""
    job, rows = _ask(ctx, payer, sql, most, location), []
    while True:
        page = _results(ctx, payer, {"job": job["jobId"], "place": job.get("location")}, len(rows))
        if page and page.get("jobComplete"):
            rows += _cells(page)
            if len(rows) >= int(page["totalRows"]):
                return page["schema"]["fields"], rows
        elif time.time() > ctx.deadline - 15:
            ctx.retry("BigQuery is taking too long to answer.")


def _get(ctx, place):
    answer = _call(ctx, "GET", place.path, also=(404,))
    return answer.json() if answer.status == 200 else None


def _call(ctx, method, path, *, also=(), root=API, **options):
    """Um pedido. Os status de `also` são com quem chamou; qualquer outro erro vira uma frase e a decisão certa."""
    try:
        return ctx.http.request(method, f"{root}/{path}", ok={200, *also}, **options)
    except HTTPError as error:
        found = error.json()
        said = found["error"] if isinstance(found, dict) and isinstance(found.get("error"), dict) else {}
        reasons = {one.get("reason") for one in (*(said.get("errors") or ()), *(said.get("details") or ()))}
        _refused(ctx, reasons, said.get("message") or str(error), error.status, error.retry_after)


def _refused(ctx, reasons, text, status=0, after=None):
    text = text.strip().rstrip(".")[:500]
    if status == 401:
        ctx.sign_in()
    if "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in reasons:
        ctx.sign_in("Google did not give Racky access to BigQuery. Sign in again and leave that box checked.")
    if reasons & {"SERVICE_DISABLED", "accessNotConfigured"}:
        ctx.stop("BigQuery is off in the Google Cloud project of this sign-in. Turn it on there and try again.")
    if "billingNotEnabled" in reasons:
        ctx.stop("Google only lets a project with billing on write to its tables. Turn billing on for this project in Google Cloud. The first "
                 "1 TB of each month stays free.")
    if "bytesBilledLimitExceeded" in reasons:
        needed = max(map(int, re.findall(r"\d+", text)), default=0)
        size = f"{needed / 2 ** 30:,.1f} GB, about ${needed / TIB * PRICE:,.2f} each time"
        ctx.stop(f'Writing to this table reads {size}, more than the budget allows. Raise "Monthly budget".' if ctx.table else
                 f'This reads {size}. Raise "Most to read" to allow it, or read fewer columns.')
    if "streaming buffer" in text:
        ctx.retry("BigQuery does not let anyone change rows that another program streamed in the last minutes.", after=1800)
    if reasons & AGAIN or status in RETRY or BUSY.search(text):
        ctx.retry(f"BigQuery answered: {text}.", after=after)
    ctx.stop(f"BigQuery answered: {text}.")


# Nomes e células -----------------------------------------------------------------------------------------------------------------
def _projects(ctx):
    found = _call(ctx, "GET", "projects", params={"maxResults": 50}).json().get("projects") or ()
    return [one["projectReference"]["projectId"] for one in found]


def _project(ctx):
    """O projeto que paga. Um login pode ver vários; com um só, não é preciso dizer."""
    chosen = str(ctx.config.get("project") or ctx.values.get("project") or "").strip()
    found = [chosen] if chosen else _projects(ctx)
    if len(found) == 1 and re.fullmatch(PROJECT, found[0], re.ASCII):
        return found[0]
    ctx.stop(f'Fill in "Project". This sign-in can use {", ".join(found[:10])}.' if len(found) > 1 else
             f'"{chosen}" is not the ID of a project. It looks like acme-data.' if chosen else "This sign-in sees no Google Cloud project.")


def _place(ctx, text, payer=""):
    """`orders`, `shop.orders` ou `acme-data.shop.orders`, como o console do Google copia."""
    parts = str(text).replace("`", "").strip().rsplit(".", 2)  # o projeto antigo de uma empresa tem ponto: example.com:acme
    payer = payer or _project(ctx)
    parts = [*[payer, str(ctx.config.get("dataset") or "").strip()][:max(0, 3 - len(parts))], *parts]
    if parts[1] and not re.fullmatch(r"\w+", parts[1], re.ASCII):
        ctx.stop(f'"{parts[1][:80]}" is not the name of a dataset. It has only letters, numbers and _, like shop.')
    if not parts[1] or not re.fullmatch(PROJECT, parts[0], re.ASCII) or not re.fullmatch(r"[\w-][\w -]*", parts[2]):
        ctx.stop(f'"{str(text)[:80]}" is not a table. Write it like orders, with the dataset in its own field, or like shop.orders.')
    return Place(payer, *parts)


def _beside(place):
    """Onde se criam tabelas no dataset desta."""
    return f"projects/{place.project}/datasets/{place.dataset}/tables"


def _amount(ctx, name, empty):
    found = ctx.config.get(name) or empty
    if not 0 <= found < 10 ** 9:
        ctx.stop(f'"{name}" must be a number like 10, not {found}.')
    return found


def _most(ctx):
    return int(_amount(ctx, "max_gb", 1) * 2 ** 30)


def _keys(ctx):
    return list(ctx.table["key"]) if ctx.table["how"] == "merge" else ["_row"]


def _type(field):
    return "ARRAY" if field.get("mode") == "REPEATED" else OLD.get(field["type"], field["type"])


def _has(table):
    """As colunas da tabela, pelo nome em minúsculas, que é como o BigQuery as compara: (nome, tipo)."""
    return {field["name"].lower(): (field["name"], _type(field)) for field in (table.get("schema") or {}).get("fields") or ()}


def _quoted(name):
    return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"


def _digits(value):
    """Um número escrito por extenso, sem zeros à toa no fim."""
    text = format(Decimal(repr(value) if isinstance(value, float) else value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _size(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)) or value is None or not math.isfinite(value):
        return 0
    whole, _, rest = _digits(value).lstrip("-").partition(".")
    return 0 if not rest and -2 ** 63 <= value < 2 ** 63 else 1 if len(whole) <= 29 and len(rest) <= 9 else 2


def _cell(ctx, name, value, type):
    """Um valor nosso em texto, como `CASTS` espera. O que a coluna não aceita para aqui, antes de custar um MERGE."""
    plain = values.plain(value)
    if plain is None:
        return None
    try:
        text = _fits(value, plain, type)
    except (ValueError, ArithmeticError):
        ctx.stop(f'"{name}" is {type} in BigQuery, and a row has {values.dumps(plain)[:60]} in it.')
    return text.replace("\0", "").encode("utf-8", "replace").decode()  # meio emoji não cabe em UTF-8


def _fits(value, plain, type):
    if type == "JSON":
        return values.dumps(plain)
    if type in ("STRING", "TIME"):
        return plain if isinstance(plain, str) else values.dumps(plain)
    if type == "BYTES":
        return plain if isinstance(value, (bytes, bytearray)) else base64.b64encode(str(plain).encode("utf-8", "replace")).decode()
    if type == "BOOL":
        return {"true": "true", "false": "false", "1": "true", "0": "false"}.get(str(plain).lower()) or _wrong()
    if type in MOMENTS:
        moment = value if isinstance(value, date) else datetime.fromisoformat(str(plain))
        moment = moment if isinstance(moment, datetime) else datetime(moment.year, moment.month, moment.day)
        text = values.plain(moment)
        return text[:10] if type == "DATE" else text
    text = _digits(plain if isinstance(plain, (int, str)) else _wrong())
    if type == "INT64" and not -2 ** 63 <= Decimal(text) < 2 ** 63 or "." in text and type == "INT64" or len(text) > 80:
        _wrong()
    if abs(Decimal(text)) >= MOST.get(type, math.inf):
        _wrong()
    return text


def _wrong():
    raise ValueError


def _value(field, cell):
    """Uma célula, no tipo que ela tem. A API devolve tudo como texto, e o que é lista ou registro, em caixinhas."""
    if cell is None:
        return None
    if field.get("mode") == "REPEATED":
        return [_value({**field, "mode": ""}, one["v"]) for one in cell]
    type = _type(field)
    if type == "STRUCT":
        return {one["name"]: _value(one, part["v"]) for one, part in zip(field["fields"], cell["f"])}
    if type == "TIMESTAMP":
        return (EPOCH + timedelta(microseconds=int(cell))).replace(tzinfo=timezone.utc)
    if type == "DATETIME":
        return datetime.fromisoformat(cell).replace(tzinfo=timezone.utc)
    reader = {"INT64": int, "BOOL": lambda text: text == "true", "NUMERIC": Decimal, "BIGNUMERIC": Decimal, "FLOAT64": float,
              "DATE": date.fromisoformat, "BYTES": base64.b64decode, "JSON": lambda text: json.loads(text, parse_float=Decimal)}
    return reader.get(type, str)(cell)


def _cells(page):
    return [[one["v"] for one in row["f"]] for row in page.get("rows") or ()]


def _rows(fields, rows):
    return [{field["name"]: _value(field, cell) for field, cell in zip(fields, row)} for row in rows]
