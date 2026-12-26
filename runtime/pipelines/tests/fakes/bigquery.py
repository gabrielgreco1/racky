"""Um BigQuery de mentira: o pedaço da API REST v2 que o conector usa, com o SQL rodando de verdade no SQLite.

Uma tabela do BigQuery é uma tabela do SQLite sem tipos, com o caminho inteiro no nome (`acme-data.shop.orders`). O tipo mora na `Table`, e
cada valor tem uma forma só: TIMESTAMP é texto de 29 letras, DATETIME de 26, DATE de 10; NUMERIC é número, ou texto quando tem algarismos
demais; JSON é texto começado por `JSON`. É assim que `_fits` percebe um texto gravado sem CAST numa coluna de outro tipo.

O que é traduzido, e só isto (o que ele não conhece vira 400, nunca passa por certo):
- nomes de tabela sem crase (`shop.orders`), literais de data, `CAST(x AS T)`, `X_TRUNC(x, HOUR)` e `TO_JSON_STRING(t)`;
- as funções do BigQuery são funções em Python com o mesmo nome;
- QUALIFY vira uma subconsulta com o número da linha, e `SELECT * REPLACE` a lista das colunas;
- MERGE vira: juntar S com T, escolher uma cláusula por par, calcular tudo sobre a mesma foto e só então mudar (`_plan` e `_apply`).

Como no de verdade: dois MERGE que só inserem não brigam, e os dois inserem; um que troca linha falha se outro trocou antes; a consulta igual
sobre tabelas iguais é de graça; e tabela citada conta como 10 MB no mínimo.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import itertools
import json
import math
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

from tests.helpers import Seen

LEAST = 10 * 2 ** 20
SIZES = {"INT64": 8, "FLOAT64": 8, "NUMERIC": 16, "BIGNUMERIC": 32, "BOOL": 1, "DATE": 8, "DATETIME": 8, "TIMESTAMP": 8}
WIDER = {"INT64": {"NUMERIC", "BIGNUMERIC", "FLOAT64"}, "NUMERIC": {"BIGNUMERIC", "FLOAT64"}}
EXACT = Context(prec=90)
UTC = dt.timezone.utc


class Refused(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status, self.reason, self.message = status, reason, message

    def body(self) -> dict[str, Any]:
        one = {"message": self.message, "domain": "global", "reason": self.reason}
        return {"error": {"code": self.status, "message": self.message, "errors": [one]}}


@dataclass
class Table:
    path: str
    about: dict[str, Any]          # o que a API guarda: schema, labels, description, timePartitioning...
    location: str = "US"
    version: int = 1               # muda quando mudam as linhas
    edits: int = 1                 # muda quando muda o resto
    born: int = 0
    size: int | None = None        # para um teste dizer "esta tabela tem 5 GB"

    @property
    def fields(self) -> list[dict[str, Any]]: return self.about.get("schema", {}).get("fields", [])

    @property
    def types(self) -> dict[str, str]: return {one["name"]: kind(one) for one in self.fields}


@dataclass
class Job:
    id: str
    about: dict[str, Any]
    now: float
    left: int = 0                  # quantas perguntas até terminar
    finish: Callable[[], None] | None = None
    error: Refused | None = None
    statement: str = ""
    billed: int = 0
    cached: bool = False
    fields: list[dict[str, Any]] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)


def kind(one: dict[str, Any]) -> str:
    old = {"INTEGER": "INT64", "FLOAT": "FLOAT64", "BOOLEAN": "BOOL", "RECORD": "STRUCT"}
    return "ARRAY" if one.get("mode") == "REPEATED" else old.get(one["type"], one["type"])


# Valores -------------------------------------------------------------------------------------------------------------------------
def moment(text: str, type: str = "TIMESTAMP") -> str:
    """A forma única de uma data. O BigQuery lê "T" ou espaço, com ou sem fração, e um texto sem fuso é UTC."""
    if type == "DATE":
        if not re.fullmatch(r"\d{4}-\d\d?-\d\d?", text):
            raise Refused(400, "invalidQuery", f"Could not cast literal {text!r} to type DATE")
        return dt.date(*map(int, text.split("-"))).isoformat()
    try:
        found = dt.datetime.fromisoformat(text)
    except ValueError:
        raise Refused(400, "invalidQuery", f"Invalid {type.lower()}: {text!r}") from None
    if type == "DATETIME":
        if found.tzinfo:
            raise Refused(400, "invalidQuery", f"Invalid datetime string {text!r}")
        return found.isoformat(" ", "microseconds")
    return (found.astimezone(UTC) if found.tzinfo else found.replace(tzinfo=UTC)).isoformat(" ", "microseconds")[:-3]


def number(value: Any, places: int, whole: int) -> Any:
    """Arredonda a metade para longe do zero, como o CAST, e recusa o que não cabe."""
    try:
        found = Decimal(repr(value) if isinstance(value, float) else value)
        found = found.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP, EXACT)
    except ArithmeticError:
        raise Refused(400, "invalidQuery", f"Invalid NUMERIC value: {value}") from None
    if abs(found) >= Decimal(10) ** whole:
        raise Refused(400, "invalidQuery", f"numeric overflow: {value}")
    text = format(found, "f").rstrip("0").rstrip(".")
    if "." not in text and abs(int(text)) < 2 ** 63:
        return int(text)
    return float(text) if Decimal(repr(float(text))) == Decimal(text) else text


def cast(value: Any, type: str) -> Any:
    if value is None:
        return None
    if type == "INT64":
        if isinstance(value, float):
            return math.floor(value + 0.5)
        if not re.fullmatch(r"\s*[+-]?\d+\s*", str(value)) or not -2 ** 63 <= int(value) < 2 ** 63:
            raise Refused(400, "invalidQuery", f"Bad int64 value: {value}")
        return int(value)
    if type in ("NUMERIC", "BIGNUMERIC"):
        return number(value, *((9, 29) if type == "NUMERIC" else (38, 38)))
    if type == "FLOAT64":
        return float(value)
    if type == "BOOL":
        if str(value).lower() not in ("true", "false"):
            raise Refused(400, "invalidQuery", f"Bad bool value: {value}")
        return int(str(value).lower() == "true")
    if type in ("DATE", "TIMESTAMP"):
        return moment(value, type)
    if type == "STRING":
        return digits(value) if isinstance(value, (int, float)) else value
    raise Refused(400, "invalidQuery", f"the fake cannot cast to {type}")


def named(column: str) -> None:
    """https://docs.cloud.google.com/bigquery/docs/schemas#flexible-column-names"""
    if len(column) > 300 or re.search(r'[!"$()*,./;?@\[\\\]^`{}~]', column):
        raise Refused(400, "invalid", f'Invalid field name "{column}". Fields must contain the allowed characters, and be at most 300 characters long.')


def digits(value: Any) -> str:
    text = format(Decimal(repr(value) if isinstance(value, float) else value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def fits(type: str, value: Any) -> bool:
    if value is None:
        return True
    if type == "INT64":
        return isinstance(value, int)
    if type in ("NUMERIC", "BIGNUMERIC", "FLOAT64"):
        return isinstance(value, (int, float)) or isinstance(value, str) and re.fullmatch(r"-?[\d.]{17,}", value) is not None
    if type == "BOOL":
        return value in (0, 1) and not isinstance(value, str)
    if type == "BYTES":
        return isinstance(value, bytes)
    if type in ("JSON", "ARRAY", "STRUCT"):
        return isinstance(value, str) and value.startswith("JSON")
    if type in ("DATE", "DATETIME", "TIMESTAMP"):
        return isinstance(value, str) and re.fullmatch(FORMS[type], value) is not None
    return isinstance(value, str) and not value.startswith("JSON")


FORMS = {"DATE": r"\d{4}-\d\d-\d\d", "DATETIME": r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}", "TIMESTAMP": r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}\+00"}


def sent(one: dict[str, Any], value: Any) -> Any:
    """Uma célula como a API devolve: tudo é texto, e o que é lista ou registro vem em caixinhas."""
    type = kind(one)
    if value is None:
        return [] if type == "ARRAY" else None
    if type in ("ARRAY", "STRUCT") and isinstance(value, str):
        value = json.loads(value[4:])
    if type == "ARRAY":
        return [{"v": sent({**one, "mode": ""}, each)} for each in value]
    if type == "STRUCT":
        return {"f": [{"v": sent(part, value.get(part["name"]))} for part in one["fields"]]}
    if type == "TIMESTAMP":
        return str((dt.datetime.fromisoformat(value) - dt.datetime(1970, 1, 1, tzinfo=UTC)) // dt.timedelta(microseconds=1))
    if type == "DATETIME":
        return value.replace(" ", "T").removesuffix(".000000")
    if type == "BOOL":
        return "true" if value else "false"
    if type == "JSON":
        return value[4:]
    if type == "BYTES":
        return base64.b64encode(value).decode()
    return digits(value) if type in ("NUMERIC", "BIGNUMERIC") else str(value)


# SQL -----------------------------------------------------------------------------------------------------------------------------
class Xor:
    def __init__(self) -> None: self.sum = 0
    def step(self, value: int) -> None: self.sum ^= value
    def finalize(self) -> int: return self.sum


def _trunc(value: str | None, part: str) -> str | None:
    if part != "HOUR":
        raise Refused(400, "invalidQuery", f"the fake cannot truncate to {part}")
    return value and value[:14] + "00:00.000000" + value[26:]


def _json(value: Any) -> str | None:
    """PARSE_JSON e TO_JSON: a mesma forma para o mesmo conteúdo."""
    return None if value is None else "JSON" + json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parsed(text: str | None) -> str | None:
    try:
        return None if text is None else _json(json.loads(text))
    except ValueError:
        raise Refused(400, "invalidQuery", f"syntax error while parsing value: {text[:40]!r}") from None


def _finger(text: str) -> int:
    return int.from_bytes(hashlib.blake2b(text.encode(), digest_size=8).digest(), signed=True)


FUNCTIONS: dict[str, tuple[int, Callable[..., Any]]] = {
    "CASTED": (2, cast), "PARSE_JSON": (1, _parsed), "TO_JSON": (1, lambda value: _json(value)),
    "FROM_BASE64": (1, lambda text: None if text is None else base64.b64decode(text, validate=True)),
    "TO_BASE64": (1, lambda value: None if value is None else base64.b64encode(value).decode()),
    "DATETIME": (2, lambda value, zone: value and moment(value[:26], "DATETIME")), "TIMESTAMP": (2, lambda value, zone: value and moment(value)),
    "FORMAT_TIMESTAMP": (3, lambda form, value, zone: value and re.sub(r"\.?0*\+00$", "", value).replace(" ", "T") + "Z"),
    "TIMESTAMP_TRUNC": (2, _trunc), "DATETIME_TRUNC": (2, _trunc), "FLOOR": (1, lambda value: None if value is None else math.floor(value)),
    "LEAST": (-1, lambda *all: None if None in all else min(all)), "FARM_FINGERPRINT": (1, _finger),
    "ROW_TEXT": (-1, lambda *cells: json.dumps([cell.hex() if isinstance(cell, bytes) else cell for cell in cells])),
}


def _casts(sql: str) -> str:
    """`CAST(x AS T)` → `CASTED(x, 'T')`, de dentro para fora."""
    while (at := sql.rfind("CAST(")) >= 0:
        depth, end = 1, at + 5
        while depth:
            depth += {"(": 1, ")": -1}.get(sql[end], 0)
            end += 1
        inside, type = sql[at + 5:end - 1].rsplit(" AS ", 1)
        sql = f"{sql[:at]}CA\0STED({inside}, '{type.strip()}'){sql[end:]}"
    return sql.replace("\0", "")


class BigQuery:
    """`FakeServer(fake.answer)`. `before(seen)` pode responder no lugar do servidor, e `lost(seen)` faz a resposta se perder depois de feita."""

    def __init__(self, project: str = "acme-data", datasets: dict[str, str] | None = None):
        self.projects, self.datasets = [project], datasets if datasets is not None else {"shop": "US"}
        self.tables: dict[str, Table] = {}
        self.jobs: dict[str, Job] = {}
        self.ran: list[Job] = []            # as consultas que rodaram de verdade, na ordem
        self.now = 1798027200.0
        self.listed = 2                     # tabelas por página de uma lista
        self.only_reads = False             # o login só deu a permissão `bigquery.readonly`
        self.slow = 0                       # quantas perguntas o próximo trabalho que muda linhas leva para terminar
        self.before: Callable[[Seen], tuple | None] = lambda seen: None
        self.lost: Callable[[Seen], bool] = lambda seen: False
        self._cache: dict[Any, tuple[list, list]] = {}
        self._count, self._lock = itertools.count(1), threading.RLock()
        self._db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        for name, (size, function) in FUNCTIONS.items():
            self._db.create_function(name, size, self._kept(function), deterministic=True)
        self._db.create_aggregate("BIT_XOR", 1, Xor)
        self._said: Refused | None = None

    # Para os testes ----------------------------------------------------------------------------------------------------------------
    def table(self, name: str, fields: dict[str, Any] | None = None, rows: list[tuple] = (), **about: Any) -> Table:
        """Uma tabela pronta. `fields`: {coluna: tipo, ou o campo inteiro}. As células já na forma do topo."""
        schema = [{"name": one, "type": type} if isinstance(type, str) else {"name": one, **type} for one, type in (fields or {}).items()]
        self._create(f"acme-data.{name}", {"schema": {"fields": schema}, **about})
        self.insert(name, *rows)
        return self.tables[f"acme-data.{name}"]

    def insert(self, name: str, *rows: tuple) -> None:
        path = f"acme-data.{name}"
        for row in rows:
            for type, cell in zip(self.tables[path].types.values(), row, strict=True):
                assert fits(type, cell), (type, cell)
            self._db.execute(f"INSERT INTO `{path}` VALUES ({', '.join('?' * len(row))})", row)
        self.tables[path].version += bool(rows)

    def do(self, name: str, sql: str, *params: Any) -> None:
        """O que outro programa faz com a tabela, em SQL do SQLite, com `{}` no lugar do nome."""
        self._db.execute(sql.format(f"`acme-data.{name}`"), params)
        self.tables[f"acme-data.{name}"].version += 1

    def rows(self, name: str, columns: str = "*") -> list[tuple]:
        return self._db.execute(f"SELECT {columns} FROM `acme-data.{name}` ORDER BY 1").fetchall()

    def billed(self) -> int:
        return sum(job.billed for job in self.jobs.values())

    # O servidor --------------------------------------------------------------------------------------------------------------------
    def answer(self, seen: Seen) -> tuple:
        with self._lock:
            try:
                found = self.before(seen) or self._answer(seen)
            except Refused as error:
                found = error.status, error.body()
            return (503, {"error": {"code": 503, "message": "lost"}}) if self.lost(seen) else found

    def _answer(self, seen: Seen) -> tuple:
        path = seen.path.removeprefix("/upload").removeprefix("/bigquery/v2/").split("/")
        if self.only_reads and seen.method != "GET" and path[2:] != ["queries"]:
            raise Refused(403, "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "Request had insufficient authentication scopes.")
        match (seen.method, *path):
            case ("GET", "projects"):
                return 200, {"projects": [{"id": one, "projectReference": {"projectId": one}} for one in self.projects]}
            case ("POST", "projects", _, "datasets"):
                body = seen.json()
                self.datasets[body["datasetReference"]["datasetId"]] = body["location"]
                return 200, body
            case ("POST", "projects", project, "datasets", dataset, "tables"):
                body = seen.json()
                name = f"{project}.{dataset}.{body['tableReference']['tableId']}"
                if dataset not in self.datasets:
                    raise Refused(404, "notFound", f"Not found: Dataset {project}:{dataset}")
                if self._find(name):
                    raise Refused(409, "duplicate", f"Already Exists: Table {name}")
                self._create(name, {one: value for one, value in body.items() if one != "tableReference"})
                return 200, self._shown(name)
            case ("GET", "projects", project, "datasets", dataset, "tables"):
                names = [name for name in [*self.tables] if name.startswith(f"{project}.{dataset}.") and self._find(name)]
                at = int(seen.query.get("pageToken", 0))
                end = at + self.listed
                some = [{"tableReference": {"projectId": project, "datasetId": dataset, "tableId": name.rsplit(".", 1)[1]}} for name in names[at:end]]
                return 200, {"tables": some, **({"nextPageToken": str(end)} if end < len(names) else {})}
            case (method, "projects", project, "datasets", dataset, "tables", table, *rest):
                return self._one(method, f"{project}.{dataset}.{table}", rest, seen)
            case ("POST", "projects", project, "jobs"):
                return self._insert(project, seen)
            case ("POST", "projects", project, "queries"):
                return self._asked(project, seen.json())
            case ("GET", "projects", _, "jobs", id):
                job = self._job(id, seen)
                job.left, finish = max(0, job.left - 1), job.finish if job.left == 1 else None
                shown = self._state(job)
                if finish:
                    self._finish(job, finish)
                return 200, shown
            case ("GET", "projects", _, "queries", id):
                return self._page(self._job(id, seen), seen.query)
        raise Refused(404, "notFound", f"the fake does not know {seen.method} {seen.path}")

    def _find(self, name: str) -> Table | None:
        table = self.tables.get(name)
        if table and int(table.about.get("expirationTime") or 1 << 60) <= self.now * 1000:
            del self.tables[name]
            self._db.execute(f"DROP TABLE `{name}`")
            return None
        return table

    def _one(self, method: str, name: str, rest: list[str], seen: Seen) -> tuple:
        table = self._find(name)
        if table is None:
            raise Refused(404, "notFound", f"Not found: Table {name}")
        if rest == ["data"]:
            at, most = int(seen.query.get("startIndex", 0)), int(seen.query["maxResults"])
            rows = self._db.execute(f"SELECT * FROM `{name}` ORDER BY rowid LIMIT ? OFFSET ?", [most, at]).fetchall()
            return 200, {"totalRows": self._shown(name)["numRows"], "rows": self._packed(table.fields, rows)}
        if method == "DELETE":
            self._db.execute(f"DROP TABLE `{name}`")
            del self.tables[name]
            return 204, b""
        if method == "PATCH":
            if seen.headers.get("if-match") not in (None, self._etag(table)):
                raise Refused(412, "conditionNotMet", "Precondition Failed")
            table.about |= seen.json()
            table.edits += 1
        return 200, self._shown(name)

    def _create(self, name: str, about: dict[str, Any]) -> Table:
        for one in about.get("schema", {}).get("fields", []):
            named(one["name"])
        table = self.tables[name] = Table(name, about, self.datasets[name.rsplit(".", 2)[1]], born=int(self.now * 1000) + next(self._count))
        self._db.execute(f"CREATE TABLE `{name}` ({', '.join(f'`{one}`' for one in table.types) or '_nothing'})")
        return table

    def _etag(self, table: Table) -> str:
        return f'"{table.born}.{table.version}.{table.edits}"'

    def _bytes(self, table: Table) -> int:
        if table.size is not None:
            return table.size
        total = 0
        for name, type in table.types.items():
            size = f"count(`{name}`) * {SIZES[type]}" if type in SIZES else f"ifnull(sum(length(`{name}`) + 2), 0)"
            total += self._db.execute(f"SELECT {size} FROM `{table.path}`").fetchone()[0]
        return total

    def _shown(self, name: str) -> dict[str, Any]:
        table = self.tables[name]
        project, dataset, short = name.rsplit(".", 2)
        rows = self._db.execute(f"SELECT count(*) FROM `{name}`").fetchone()[0]
        return {"kind": "bigquery#table", "etag": self._etag(table), "type": "TABLE", "location": table.location, "creationTime": str(table.born),
                "tableReference": {"projectId": project, "datasetId": dataset, "tableId": short}, "numRows": str(rows),
                "numBytes": str(self._bytes(table)), **{one: value for one, value in table.about.items() if value}}

    def _packed(self, fields: list[dict[str, Any]], rows: list[tuple]) -> list[dict[str, Any]]:
        return [{"f": [{"v": sent(one, cell)} for one, cell in zip(fields, row)]} for row in rows]

    # Trabalhos ---------------------------------------------------------------------------------------------------------------------
    def _job(self, id: str, seen: Seen) -> Job:
        if id not in self.jobs:
            raise Refused(404, "notFound", f"Not found: Job acme-data:{seen.query.get('location') or 'US'}.{id}")
        return self.jobs[id]

    def _may(self, project: str) -> None:
        if project not in self.projects:
            raise Refused(403, "accessDenied", f"Access Denied: Project {project}: User does not have bigquery.jobs.create permission in project "
                                               f"{project}.")

    def _asked(self, project: str, what: dict[str, Any]) -> tuple:
        """`jobs.query`: quem escolhe o número do trabalho é ele, e uma consulta recusada é a própria resposta."""
        self._may(project)
        if what.get("dryRun"):
            if ";" in what["query"]:  # vários comandos: ele diz o que é e não mostra colunas
                return 200, {"jobComplete": True, "statementType": "SCRIPT"}
            return 200, {"jobComplete": True, "statementType": "SELECT", "schema": {"fields": self._select(what["query"])[0]}}
        id = "job_" + re.fullmatch(r"[\w-]{1,36}", what["requestId"])[0]
        if id not in self.jobs:
            job = Job(id, {"jobReference": {"projectId": project, "jobId": id}, "configuration": {"query": what}}, self.now)
            self._query(job, what)
            self.jobs[id] = job
        return 200, {"jobReference": {"projectId": project, "jobId": id, "location": "US"}, "jobComplete": False}

    def _insert(self, project: str, seen: Seen) -> tuple:
        self._may(project)
        body, _, data = seen.body.partition(b"\r\n\r\n")[2].partition(b"\r\n--") if seen.path.startswith("/upload") else (seen.body, b"", b"")
        body = json.loads(body)
        what = body["configuration"]
        id = body["jobReference"]["jobId"]
        assert re.fullmatch(r"[\w-]{1,1024}", id)
        if id in self.jobs:
            raise Refused(409, "duplicate", f"Already Exists: Job acme-data:US.{id}")
        job = self.jobs[id] = Job(id, body, self.now)
        try:
            if "load" in what:
                self._load(what["load"], data.partition(b"\r\n\r\n")[2].rpartition(b"\r\n--")[0])
            else:
                self._query(job, what["query"])
        except Refused as error:
            job.error = error
        return 200, self._state(job)

    def _state(self, job: Job) -> dict[str, Any]:
        error = {"errorResult": {"reason": job.error.reason, "message": job.error.message}} if job.error and not job.left else {}
        facts = {"creationTime": str(int(job.now * 1000)), "startTime": str(int(job.now * 1000))}
        if "query" in job.about["configuration"]:
            facts["query"] = {"statementType": job.statement, "totalBytesBilled": str(job.billed), "cacheHit": job.cached}
        return {**job.about, "jobReference": {"location": "US", **job.about["jobReference"]}, "statistics": facts,
                "status": {"state": "RUNNING" if job.left else "DONE", **error}}

    def _page(self, job: Job, query: dict[str, str]) -> tuple:
        if job.error:
            raise job.error
        if job.left:
            job.left -= 1
            return 200, {"jobComplete": False}
        assert query["formatOptions.useInt64Timestamp"] == "true"
        at, most = int(query.get("startIndex", 0)), int(query["maxResults"])
        return 200, {"jobComplete": True, "schema": {"fields": job.fields}, "totalRows": str(len(job.rows)), "cacheHit": job.cached,
                     "rows": self._packed(job.fields, job.rows[at:at + most])}

    def _load(self, what: dict[str, Any], data: bytes) -> None:
        to = what["destinationTable"]
        name = f"{to['projectId']}.{to['datasetId']}.{to['tableId']}"
        table = self._find(name)
        assert table and what["sourceFormat"] == "NEWLINE_DELIMITED_JSON"
        good = {"STRING": str, "INT64": int, "BOOL": bool}
        for n, line in enumerate(data.splitlines()):
            row = json.loads(line)
            for one, value in row.items():
                if one not in table.types or not isinstance(value, good[table.types[one]]) or isinstance(value, bool) != (table.types[one] == "BOOL"):
                    raise Refused(400, "invalid", f"Error while reading data, error message: JSON parsing error in row {n}: field {one}")
            self._db.execute(f"INSERT INTO `{name}` VALUES ({', '.join('?' * len(table.types))})", [row.get(one) for one in table.types])
        table.version += 1

    def _query(self, job: Job, what: dict[str, Any]) -> None:
        sql = what["query"]
        assert what["useLegacySql"] is False
        job.statement = re.match(r"SELECT|MERGE|ALTER|CREATE", sql)[0]
        used = [table for name, table in self.tables.items() if f"`{name}`" in self._named(sql)]
        key = (sql, *((table.path, table.born, table.version) for table in used))
        job.cached = job.statement == "SELECT" and key in self._cache
        if not job.cached and job.statement != "ALTER":
            job.billed = sum(max(LEAST, self._bytes(table) * (2 if n == 0 and "WHEN MATCHED" in sql else 1)) for n, table in enumerate(used))
            most = int(what.get("maximumBytesBilled") or 1 << 62)
            if job.billed > most:
                needed, job.billed = job.billed, 0
                raise Refused(400, "bytesBilledLimitExceeded", f"Query exceeded limit for bytes billed: {most}. {needed} or higher required.")
            self.ran.append(job)
        if job.statement == "SELECT":
            job.fields, job.rows = self._cache[key] if job.cached else self._select(sql)
            self._cache[key] = job.fields, job.rows
            return
        if job.statement == "ALTER":
            return self._alter(sql)
        finish = self._rebuild(sql) if job.statement == "CREATE" else self._plan(sql)
        job.left, self.slow = self.slow, 0
        if job.left:
            job.finish = finish
        else:
            finish()

    def _finish(self, job: Job, finish: Callable[[], None]) -> None:
        try:
            finish()
        except Refused as error:
            job.error = error

    # SQL ---------------------------------------------------------------------------------------------------------------------------
    def _kept(self, function: Callable[..., Any]) -> Callable[..., Any]:
        """O SQLite esconde a exceção de uma função: guardamos a nossa."""
        def run(*given: Any) -> Any:
            try:
                return function(*given)
            except Refused as error:
                self._said = error
                raise
        return run

    def _run(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        try:
            return self._db.execute(sql, params)
        except sqlite3.Error as error:
            said, self._said = self._said, None
            raise said or Refused(400, "invalidQuery", f"{error} in {sql[:300]}") from None

    def _named(self, sql: str) -> str:
        """`shop.orders` sem crase é o nome curto da tabela, no projeto do trabalho."""
        names = "|".join(map(re.escape, self.datasets)) or "$"
        return re.sub(rf"(?<![`.\w-])({names})\.(\w+)(?!`)", rf"`{self.projects[0]}.\1.\2`", sql)

    def _sql(self, sql: str) -> str:
        sql = _casts(self._named(sql).replace(", wide_number_mode=>'round'", ""))
        sql = re.sub(r"\b(TIMESTAMP|DATETIME|DATE) '([^']*)'", lambda found: f"'{moment(found[2], found[1])}'", sql)
        sql = re.sub(r"(_TRUNC\([^,()]+), (\w+)\)", r"\1, '\2')", sql)
        sql = re.sub(r"SELECT \* FROM \((.*)\) WHERE TRUE\s+QUALIFY (ROW_NUMBER\(\) OVER \([^()]*\)) = 1",
                     r"SELECT * FROM (SELECT *, \2 AS _q FROM (\1)) WHERE _q = 1", sql, flags=re.DOTALL)
        if "TO_JSON_STRING(t)" in sql:
            source = re.search(r"FROM (.*) AS t\b", sql, re.DOTALL)[1]
            columns = [one[0] for one in self._run(f"SELECT * FROM {source} AS t LIMIT 0").description]
            sql = sql.replace("TO_JSON_STRING(t)", f"ROW_TEXT({', '.join(f't.`{one}`' for one in columns)})")
        return sql

    def _select(self, sql: str) -> tuple[list[dict[str, Any]], list[tuple]]:
        found = self._run(self._sql(sql))
        try:
            rows = found.fetchall()
        except sqlite3.Error as error:
            said, self._said = self._said, None
            raise said or Refused(400, "invalidQuery", str(error)) from None
        named = self._named(sql)
        known = {one["name"].lower(): one for name, table in self.tables.items() if f"`{name}`" in named for one in table.fields}
        fields = []
        for at, (name, *_) in enumerate(found.description):
            one = known.get(name.lower()) or {"name": name, "type": _guess([row[at] for row in rows])}
            fields.append({**one, "name": name})
        return fields, rows

    def _alter(self, sql: str) -> None:
        name, rest = re.fullmatch(r"ALTER TABLE `([^`]+)` (.*)", sql, re.DOTALL).groups()
        table = self._find(name)
        if table is None:
            raise Refused(404, "notFound", f"Not found: Table {name}")
        if change := re.fullmatch(r"ALTER COLUMN `([^`]+)` SET DATA TYPE (\w+)", rest):
            one = next(one for one in table.fields if one["name"] == change[1])
            if change[2] not in WIDER.get(kind(one), ()):
                raise Refused(400, "invalidQuery", f"ALTER TABLE ALTER COLUMN SET DATA TYPE requires that the existing column type ({kind(one)}) "
                                                   f"is assignable to the new type ({change[2]})")
            one["type"] = change[2]
        else:
            for part in rest.split(", "):
                column, type = re.fullmatch(r"ADD COLUMN IF NOT EXISTS `([^`]+)` (\w+)", part).groups()
                named(column)
                if column.lower() not in map(str.lower, table.types):
                    table.about.setdefault("schema", {"fields": []})["fields"].append({"name": column, "type": type})
                    self._db.execute(f"ALTER TABLE `{name}` ADD COLUMN `{column}`")
        table.edits += 1

    def _rebuild(self, sql: str) -> Callable[[], None]:
        found = re.fullmatch(r"CREATE OR REPLACE TABLE `([^`]+)` (?:PARTITION BY (\w+)_TRUNC\(`(\w+)`, MONTH\) )?(?:CLUSTER BY (.+?) )?"
                             r"OPTIONS \(labels = \[\('(\w+)', '(\w+)'\)\]\) AS SELECT \* REPLACE \((.*)\) FROM `\1`", sql, re.DOTALL)
        name, _, split, by, key, value, cells = found.groups()
        old = self.tables[name]
        parts = {part[2]: part[1] for part in re.finditer(r"(?:^|, )((?:(?!, `).)*?) AS `(\w+)`(?=, |$)", cells)}
        about = {"labels": {key: value}}
        if (old.about.get("timePartitioning") or {}).get("field") != split:
            raise Refused(400, "invalidQuery", "Cannot replace a table with a different partitioning spec. Instead, DROP the table, and then recreate it.")
        if split:
            about["timePartitioning"] = {"type": "MONTH", "field": split}
        if by:
            about["clustering"] = {"fields": by.replace("`", "").split(", ")}
        rows = self._run(self._sql(f"SELECT {', '.join(parts.get(one, f'`{one}`') + f' AS `{one}`' for one in old.types)} FROM `{name}`")).fetchall()
        types = {one: _guess([row[at] for row in rows]) if one in parts else type for at, (one, type) in enumerate(old.types.items())}

        def finish() -> None:
            self._db.execute(f"DROP TABLE `{name}`")
            self._create(name, {**about, "schema": {"fields": [{"name": one, "type": type} for one, type in types.items()]}})
            self._db.executemany(f"INSERT INTO `{name}` VALUES ({', '.join('?' * len(types))})", rows)
        return finish

    def _plan(self, sql: str) -> Callable[[], None]:
        """Um MERGE inteiro sobre a foto de agora. Devolve o que falta: aplicar."""
        found = re.fullmatch(r"MERGE `([^`]+)` AS T\s+USING \((.*)\) AS S\s+ON ([^\n]*)((?:\nWHEN [^\n]*)+)", sql, re.DOTALL)
        name, source, on, clauses = found.groups()
        table = self._find(name)
        if table is None:
            raise Refused(404, "notFound", f"Not found: Table {name}")
        self._run("DROP TABLE IF EXISTS temp.S")
        self._run(f"CREATE TEMP TABLE S AS {self._sql(source)}")
        pairs = self._run(f"SELECT T.rowid, S.rowid FROM temp.S AS S LEFT JOIN `{name}` AS T ON {self._sql(on)}").fetchall()
        gone, changed, new, used = [], [], [], set()
        for clause in clauses.strip().split("\n"):
            matched, test, act = re.fullmatch(r"WHEN (NOT )?MATCHED AND (.*?) THEN (.*)", clause).groups()
            columns, cells = self._act(table, act)
            for here, there in pairs:
                if (here is None) != bool(matched) or (here, there) in used:
                    continue
                look = f"SELECT ({test}) AS _yes{''.join(f', {cell}' for cell in cells)} FROM temp.S AS S LEFT JOIN `{name}` AS T ON T.rowid = ? WHERE S.rowid = ?"
                yes, *row = self._run(look, [here, there]).fetchone()
                if not yes:
                    continue
                for column, cell in zip(columns, row):
                    if not fits(table.types[column], cell):
                        raise Refused(400, "invalidQuery", f"Value {cell!r} cannot be assigned to {column}, which has type {table.types[column]}")
                if here is not None and here in {one for one, _ in used}:
                    raise Refused(400, "invalidQuery", "UPDATE/MERGE must match at most one source row for each target row")
                used.add((here, there))
                (new if here is None else changed if columns else gone).append((here, columns, row))
        before = self._db.execute(f"SELECT group_concat(rowid || ':' || ifnull(_v, '')) FROM `{name}`").fetchone() if gone or changed else None
        return lambda: self._apply(table, gone, changed, new, before)

    def _act(self, table: Table, act: str) -> tuple[list[str], list[str]]:
        """As colunas que uma cláusula grava, com o nome que elas têm na tabela, e a expressão de cada uma."""
        if act == "DELETE":
            return [], []
        if act.startswith("UPDATE SET "):
            columns, cells = zip(*(part.split(" = ") for part in act.removeprefix("UPDATE SET ").split(", ")))
        else:
            columns, cells = (part.split(", ") for part in re.fullmatch(r"INSERT \((.*)\) VALUES \((.*)\)", act).groups())
        real = {one.lower(): one for one in table.types}
        try:
            return [real[one.strip("`").lower()] for one in columns], list(cells)
        except KeyError as error:
            raise Refused(400, "invalidQuery", f"Column {error} is not present in table {table.path}") from None

    def _apply(self, table: Table, gone: list, changed: list, new: list, before: Any) -> None:
        name = table.path
        if before and before != self._db.execute(f"SELECT group_concat(rowid || ':' || ifnull(_v, '')) FROM `{name}`").fetchone():
            raise Refused(400, "invalidQuery", f"Could not serialize access to table {name} due to concurrent update")
        for here, _, _ in gone:
            self._db.execute(f"DELETE FROM `{name}` WHERE rowid = ?", [here])
        for here, columns, row in changed:
            self._db.execute(f"UPDATE `{name}` SET {', '.join(f'`{one}` = ?' for one in columns)} WHERE rowid = ?", [*row, here])
        for _, columns, row in new:
            self._db.execute(f"INSERT INTO `{name}` ({', '.join(f'`{one}`' for one in columns)}) VALUES ({', '.join('?' * len(row))})", row)
        table.version += bool(gone or changed or new)


def _guess(cells: list[Any]) -> str:
    """O tipo de uma coluna calculada, pela forma dos valores dela."""
    kinds = {type for cell in cells if cell is not None for type in ("INT64", "FLOAT64", "BYTES", "JSON", *FORMS, "STRING") if fits(type, cell)}
    order = ("INT64", "FLOAT64", "BYTES", "JSON", *FORMS, "STRING")
    return next((type for type in order if type in kinds and all(fits(type, cell) for cell in cells)), "STRING")
