"""O desenho de um pipeline (`pipeline.json`) e de um conector (`connector.json`): ler, conferir e dizer o que está errado.

Quem escreve estes arquivos quase sempre é um agente. Por isso `load` junta TODOS os problemas, cada um com o caminho e a dica de como
consertar, em vez de parar no primeiro, e `draft` devolve o que já dá para desenhar enquanto ele ainda constrói. O formato completo está em
`docs/pipelines/spec/01-modelo.md`.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import zoneinfo
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import checks, clean

VERSION = 1
PLACES = ("aws", "gcp", "azure", "mac")
MODES = ("live", "runs")
KINDS = ("source", "step", "check", "destination")
WORK = ("function", "job", "browser")
HOW = ("merge", "append", "replace")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
NOTICE = "notice"        # em `alerts.to`: a tela e a notificação do Mac
EVENTS_PER_DAY = 20_000  # execuções da função por dia, quando `limits` não diz
# Caminhos da página, e as pastas que o Racky tem ao lado das dos pipelines
TAKEN = ("api", "assets", "computers", "connections", "data", "library", "locks", "new", "runtime", "sessions", "start", "tmp")
LIBRARY = Path(__file__).parent / "library"

_NAME = re.compile(r"[a-z][a-z0-9-]{1,38}[a-z0-9]")
_APP = re.compile(r"[a-z][a-z0-9_]{0,38}")
_COLUMN = re.compile(r"[a-z][a-z0-9_]{0,62}")  # `_id` não: o motor tira da linha tudo que começa com `_`
_COLUMN_HINT = "Lowercase letters, numbers and _, starting with a letter. Names that start with _ belong to Racky."
_EVERY = re.compile(r"(\d+)\s*(m|min|h|d)")
_AT = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_HOST = re.compile(r"(\*\.)?[a-z0-9{}_.-]+(:\d+)?")
_SINCE = re.compile(r"\d{1,5}\s*d?|\d{4}-\d\d-\d\d")


@dataclass(frozen=True, slots=True)
class Problem:
    path: str     # nodes[2].start.every
    message: str  # em inglês: pode chegar à tela
    hint: str = ""
    node: str = ""       # o id do nó, quando o problema é de um
    kind: str = "wrong"  # wrong (está errado, conserte), build (ainda falta construir: normal no meio do trabalho) ou note (só avisa)

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" + (f" {self.hint}" if self.hint else "")


class Invalid(Exception):
    """O arquivo não serve. `problems` tem a lista inteira."""

    def __init__(self, file: str, problems: list[Problem]):
        self.file = file
        self.problems = problems
        super().__init__(f"{file} has {len(problems)} problem{'s' if len(problems) > 1 else ''}:\n" + "\n".join(f"- {p}" for p in problems))


@dataclass(frozen=True, slots=True)
class Timing:
    """De quanto em quanto tempo, ou a que horas. Um dos dois."""

    every: int | None = None             # segundos
    at: str | None = None                # "06:00"
    days: tuple[int, ...] | None = None  # 0 = segunda; None = todo dia
    zone: str = "UTC"

    def words(self) -> str:
        """Como a tela diz: "Every 5 minutes", "Every day, 06:00", "Mondays, 03:00"."""
        if self.every:
            for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
                if self.every % size == 0:
                    many = self.every // size
                    return f"Every {name}" if many == 1 else f"Every {many} {name}s"
        names = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")
        if self.days is None or len(self.days) == 7:
            when = "Every day"
        elif self.days == (0, 1, 2, 3, 4):
            when = "Weekdays"
        elif len(self.days) == 1:
            when = names[self.days[0]]
        else:
            when = ", ".join(names[d][:3] for d in self.days)
        return f"{when}, {self.at}"

    def slots(self, after: float, now: float, limit: int = 1000) -> list[int]:
        """Todo horário marcado em (after, now], em segundos desde 1970. No horário de verão nenhum some nem repete."""
        if self.every:
            first = (int(after) // self.every + 1) * self.every
            count = (int(now) - first) // self.every + 1
            first += max(0, count - limit) * self.every
            return list(range(first, int(now) + 1, self.every))
        zone = zoneinfo.ZoneInfo(self.zone)
        hour, minute = (int(part) for part in (self.at or "00:00").split(":"))
        day = dt.datetime.fromtimestamp(after, zone).date()
        last = dt.datetime.fromtimestamp(now, zone).date()
        found = []
        while day <= last:
            if self.days is None or day.weekday() in self.days:
                at = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)  # fold=0: a primeira 01:30 quando o relógio volta
                stamp = int(at.astimezone(dt.timezone.utc).timestamp())                    # hora que não existe cai uma hora depois
                if after < stamp <= now:
                    found.append(stamp)
            day += dt.timedelta(days=1)
        return found[-limit:]

    def next(self, now: float) -> int:
        """O próximo horário depois de `now`."""
        if self.every:
            return (int(now) // self.every + 1) * self.every
        for days in (2, 9):
            found = self.slots(now, now + days * 86400)
            if found:
                return found[0]
        raise ValueError("this schedule never happens")

    def json(self) -> dict[str, Any]:
        if self.every:
            size, letter = next((s, n) for s, n in ((86400, "d"), (3600, "h"), (60, "m")) if self.every % s == 0)
            return {"every": f"{self.every // size}{letter}"}
        days = "every" if self.days is None else [DAYS[d] for d in self.days]
        return {"at": self.at, "days": days, "zone": self.zone}


@dataclass(frozen=True, slots=True)
class Connector:
    """Um app: como entra, o que entrega, para onde pode falar. `folder` tem `connector.json`, `connector.py` e `samples/`."""

    app: str
    title: str
    logo: str
    short: str = ""    # o nome embaixo do app na tela ao vivo, quando `title` passa de 10 letras
    kind: str = "app"  # app, database, files, site, mail
    about: str = ""
    hosts: tuple[str, ...] = ()
    auth: Mapping[str, Any] = field(default_factory=dict)
    settings: tuple[Mapping[str, Any], ...] = ()
    receives: Mapping[str, Any] | None = None
    asks: Mapping[str, Any] | None = None
    gives: Mapping[str, Any] = field(default_factory=dict)
    writes: Mapping[str, Any] | None = None
    says: Mapping[str, str] = field(default_factory=dict)
    docs: tuple[str, ...] = ()
    built: Mapping[str, Any] = field(default_factory=dict)
    folder: Path | None = None

    @property
    def optional(self) -> bool:
        """Funciona sem uma conexão."""
        return not self.auth or bool(self.auth.get("optional"))

    @property
    def ours(self) -> bool:
        """Veio com o Racky (não foi escrito para este pipeline)."""
        return self.folder is not None and LIBRARY in self.folder.parents


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    kind: str
    title: str
    text: str = ""                                       # a linha de baixo na tela
    after: tuple[str, ...] = ()
    connector: str | None = None
    connection: str | None = None                        # nome da credencial no cofre; None = o conector não pede login
    config: Mapping[str, Any] = field(default_factory=dict)
    webhook: bool = False                                # source: recebe eventos do app
    timing: Timing | None = None                         # source: de quanto em quanto tempo o Racky pergunta
    tables: tuple[str, ...] = ()                         # source: as tabelas do conector que vêm. `load` preenche quando só há uma
    add: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # source: {tabela: {coluna: como em `gives`}}, a mais
    keep: bool = False                                   # source: o motor guarda a linha atual de cada chave para `ctx.rows("<id>")`
    code: str | None = None                              # step e check: "steps/clean.py"
    function: str | None = None                          # nome da função em `code`; o padrão é o id com _ no lugar de -
    match: Mapping[str, Any] | None = None               # step: junta a mesma pessoa. {"by": ["email", "phone"], "into": "customer_id"}
    rules: tuple[Mapping[str, Any], ...] = ()            # check
    when: tuple[Mapping[str, Any], ...] = ()             # só deixa passar as linhas que cumprem estas regras
    key: tuple[str, ...] = ()                            # destination, e source com `keep`: o que identifica uma linha
    how: str = "merge"                                   # destination
    runs: str = "function"                               # function (curto), job (longo ou pesado), browser (precisa de navegador)
    tries: int = 3
    timeout: int = 120                                   # segundos
    why: str = ""                                        # por que roda onde roda; o agente escreve, a tela mostra

    @property
    def triggers(self) -> bool:
        return self.webhook or self.timing is not None


@dataclass(frozen=True, slots=True)
class Alert:
    """Um aviso sobre uma linha que já está num destino: "o pedido 1042 está atrasado"."""

    id: str
    node: str                             # `from`: o destino cujas linhas ele olha
    when: tuple[Mapping[str, Any], ...]   # todas têm de valer. Ver `checks.due`
    text: str                             # "Order {order_id} is late since {promised_date:date}"
    to: tuple[str, ...] = (NOTICE,)       # NOTICE ou o id de um destino que escreve para gente
    every: int = 3600                     # segundos: de quanto em quanto tempo os que valem são juntados e mandados


@dataclass(frozen=True, slots=True)
class Pipeline:
    name: str
    place: str
    mode: str
    nodes: tuple[Node, ...]
    region: str | None = None
    zone: str = "UTC"                                    # o fuso de "hoje", de `{date}`, do dia de uma corrida e do teto por dia
    client: str | None = None
    about: str = ""
    schedule: Timing | None = None                       # só no modo runs
    alerts: tuple[Alert, ...] = ()
    limits: Mapping[str, Any] = field(default_factory=dict)  # events_per_day, repair_usd_per_day
    layout: Mapping[str, Any] = field(default_factory=dict)  # posição que a pessoa arrastou: {"steps": {"clean": [x, y]}}
    connectors: Mapping[str, Connector] = field(default_factory=dict)
    folder: Path | None = None

    def node(self, id: str) -> Node:
        for node in self.nodes:
            if node.id == id:
                return node
        raise KeyError(id)

    def of(self, kind: str) -> list[Node]:
        return [node for node in self.nodes if node.kind == kind]

    def next(self, id: str) -> list[Node]:
        """Quem vem logo depois."""
        return [node for node in self.nodes if id in node.after]

    def order(self) -> list[Node]:
        """Do começo para o fim. `load` já garantiu que não há volta."""
        done: dict[str, Node] = {}
        waiting = list(self.nodes)
        while waiting:
            ready = [n for n in waiting if all(a in done for a in n.after)]
            if not ready:
                raise ValueError("the nodes go around in a circle")
            for node in ready:
                done[node.id] = node
            waiting = [n for n in waiting if n.id not in done]
        return list(done.values())

    def upstream(self, id: str) -> set[str]:
        """Todos que vêm antes, até a origem."""
        found: set[str] = set()
        waiting = list(self.node(id).after)
        while waiting:
            one = waiting.pop()
            if one not in found:
                found.add(one)
                waiting.extend(self.node(one).after)
        return found


# Leitura -------------------------------------------------------------------------------------------------------------------------
class _Reader:
    """Lê um dicionário vindo de fora sem confiar em nada: cada campo com tipo, padrão e problema com endereço."""

    def __init__(self, data: Any, path: str, problems: list[Problem], known: Iterable[str]):
        self.problems = problems
        self.path = path
        self.data: dict[str, Any] = data if isinstance(data, dict) else {}
        if not isinstance(data, dict):
            self.bad("", "must be an object.")
        else:
            known = tuple(known)
            for name in data:
                if name not in known:
                    self.bad(name, "is not a field Racky knows.", f"Fields here: {', '.join(known)}.")

    def at(self, name: str) -> str:
        return f"{self.path}.{name}" if self.path and name else self.path or name

    def bad(self, name: str, message: str, hint: str = "") -> None:
        self.problems.append(Problem(self.at(name) or "file", message, hint))

    def text(self, name: str, default: str | None = None, *, needed: bool = False, match: re.Pattern[str] | None = None,
             one_of: tuple[str, ...] | None = None, hint: str = "", limit: int = 500) -> Any:
        value = self.data.get(name)
        if value is None:
            if needed:
                self.bad(name, "is missing.", hint)
            return default
        if not isinstance(value, str) or len(value) > limit:
            self.bad(name, f"must be text of up to {limit} characters.", hint)
            return default
        if one_of and value not in one_of:
            self.bad(name, f'"{value}" is not valid.', f"Use one of: {', '.join(one_of)}.")
            return default
        if match and not match.fullmatch(value):
            self.bad(name, f'"{value}" is not valid.', hint)
            return default
        return value

    def number(self, name: str, default: int, low: int, high: int) -> int:
        value = self.data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            self.bad(name, f"must be a whole number from {low:,} to {high:,}.")
            return default
        return value

    def zone(self, name: str) -> str | None:
        found = self.text(name)
        try:
            return found and zoneinfo.ZoneInfo(found).key
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
            self.bad(name, f'"{found}" is not a time zone.', 'Use a name like "America/Sao_Paulo" or "Europe/Lisbon".')
            return None

    def rules(self, name: str, *, live: bool, alert: bool = False) -> tuple[Mapping[str, Any], ...]:
        found = self.items(name, dict)
        self.problems += [Problem(self.at(name) + where, message, hint) for where, message, hint in checks.problems(found, live, alert)]
        return found

    def flag(self, name: str) -> bool:
        value = self.data.get(name, False)
        if not isinstance(value, bool):
            self.bad(name, "must be true or false.")
            return False
        return value

    def object(self, name: str) -> dict[str, Any]:
        value = self.data.get(name)
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.bad(name, "must be an object.")
            return {}
        return value

    def items(self, name: str, kind: type, match: re.Pattern[str] | None = None, hint: str = "") -> tuple[Any, ...]:
        value = self.data.get(name)
        if value is None:
            return ()
        if isinstance(value, str) and kind is str:
            value = [value]
        if not isinstance(value, list) or not all(isinstance(item, kind) for item in value):
            self.bad(name, "must be a list.", hint)
            return ()
        for item in value:
            if match and not match.fullmatch(item):
                self.bad(name, f'"{item}" is not valid.', hint)
                return ()
        return tuple(value)


def timing(data: Any, path: str, problems: list[Problem], zone: str | None = None) -> Timing | None:
    """`{"every": "15m"}` ou `{"at": "06:00", "days": "weekdays"}`, com `"zone"` só quando não é o do pipeline."""
    read = _Reader(data, path, problems, ("every", "at", "days", "zone"))
    every, at = read.data.get("every"), read.data.get("at")
    if (every is None) == (at is None):
        read.bad("", 'needs "every" or "at", one of them.', 'For example {"every": "15m"} or {"at": "06:00", "zone": "America/Sao_Paulo"}.')
        return None
    if every is not None:
        found = _EVERY.fullmatch(every) if isinstance(every, str) else None
        seconds = int(found[1]) * {"m": 60, "min": 60, "h": 3600, "d": 86400}[found[2]] if found else 0
        if not 60 <= seconds <= 31 * 86400:
            read.bad("every", "must be from 1 minute to 31 days.", 'Write it like "5m", "2h" or "1d".')
            return None
        if "days" in read.data or "zone" in read.data:
            read.bad("every", 'does not go together with "days" or "zone".')
        return Timing(every=seconds)
    if not isinstance(at, str) or not _AT.fullmatch(at):
        read.bad("at", "must be a time of day.", 'Write it like "06:00" or "18:30".')
        return None
    known = len(problems)
    zone = read.zone("zone") or zone
    if zone is None:
        if len(problems) == known:
            read.bad("zone", "is missing.", 'Write "zone" in the pipeline: the time zone the person lives in, for example "America/Sao_Paulo".')
        return None
    days = read.data.get("days", "every")
    if days == "every":
        return Timing(at=at, zone=zone)
    if days == "weekdays":
        return Timing(at=at, days=(0, 1, 2, 3, 4), zone=zone)
    if isinstance(days, list) and days and all(day in DAYS for day in days):
        return Timing(at=at, days=tuple(sorted({DAYS.index(day) for day in days})), zone=zone)
    read.bad("days", "is not valid.", 'Use "every", "weekdays" or a list like ["mon", "thu"].')
    return None


def inside(folder: Path | None, relative: str) -> Path | None:
    """O arquivo dentro da pasta do pipeline, ou None quando sai dela ou não existe."""
    if folder is None:
        return Path(relative)
    root = folder.resolve()
    target = (root / relative).resolve()
    return target if target.is_file() and root in target.parents else None


_NODE_FIELDS = ("id", "kind", "title", "text", "after", "connector", "connection", "config", "start", "tables", "add", "keep", "code", "function",
                "match", "rules", "when", "key", "how", "runs", "tries", "timeout", "why")
_CONNECTOR_FIELDS = ("racky", "app", "title", "short", "logo", "kind", "about", "hosts", "auth", "settings", "receives", "asks", "gives", "writes", "says",
                     "docs", "built")
_PIPELINE_FIELDS = ("racky", "name", "client", "about", "place", "region", "zone", "mode", "schedule", "nodes", "alerts", "limits", "layout")


def connector(data: Any, folder: Path | None = None) -> Connector:
    problems: list[Problem] = []
    read = _Reader(data, "", problems, _CONNECTOR_FIELDS)
    if read.data.get("racky") != VERSION:
        read.bad("racky", f"must be {VERSION}.")
    app = read.text("app", "app", needed=True, match=_APP, hint="Lowercase letters, numbers and _, like google_sheets.")
    if folder is not None and app != folder.name:
        read.bad("app", f'must be "{folder.name}", the name of its folder.')
    gives = read.object("gives")
    for table, what in gives.items():
        if not _COLUMN.fullmatch(table) or not isinstance(what, dict):
            read.bad(f"gives.{table}", "must be a table name with an object.", '{"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id"}}}')
            continue
        inner = _Reader(what, f"gives.{table}", problems, ("key", "fields", "events", "about"))
        fields = inner.object("fields")
        for column, how in fields.items():
            if not _COLUMN.fullmatch(column):
                inner.bad(f"fields.{column}", "is not a column name.", _COLUMN_HINT)
            if not isinstance(how, dict) or not isinstance(how.get("type"), str):
                inner.bad(f"fields.{column}", 'needs a "type".', "Types: see racky.clean.TYPES.")
        for column in inner.items("key", str):
            if fields and column not in fields:
                inner.bad("key", f'"{column}" is not one of the fields.')
    receives, asks, writes = read.data.get("receives"), read.data.get("asks"), read.data.get("writes")
    if receives is not None:
        inner = _Reader(receives, "receives", problems, ("signature", "hello", "id", "type", "time", "events", "register", "where", "limit", "answer_in"))
        if not isinstance(inner.data.get("signature"), dict):
            inner.bad("signature", "is missing.", "Every webhook must prove who sent it. See docs/pipelines/spec/02-conectores.md.")
    if asks is not None:
        _Reader(asks, "asks", problems, ("every", "overlap", "cursor", "about"))
    if writes is not None:
        _Reader(writes, "writes", problems, ("how", "every", "about", "table", "once"))
    if receives is None and asks is None and writes is None:
        read.bad("", 'must do something: "receives", "asks" or "writes".')
    found = Connector(
        app=app, title=read.text("title", app, needed=True, limit=60), short=read.text("short", "", limit=10),
        logo=_logo(read),
        kind=read.text("kind", "app", one_of=("app", "database", "files", "site", "mail")), about=read.text("about", ""),
        hosts=read.items("hosts", str, _HOST, 'Only the host, like "api.example.com". No https:// and no path.'), auth=read.object("auth"),
        settings=read.items("settings", dict), receives=receives, asks=asks, gives=gives, writes=writes, says=read.object("says"),
        docs=read.items("docs", str), built=read.object("built"), folder=folder)
    if problems:
        raise Invalid("connector.json", problems)
    return found


def _logo(read: _Reader) -> str:
    """O id de uma marca que o Racky tem, ou o arquivo oficial que `racky pipeline logo` guardou: {"file", "from", "sha256"}. Vazio: a tela mostra
    as iniciais, e `connector check` avisa."""
    if not isinstance(read.data.get("logo"), dict):
        return read.text("logo", "")
    inner = _Reader(read.data["logo"], read.at("logo"), read.problems, ("file", "from", "sha256"))
    inner.text("from", needed=True)
    inner.text("sha256", needed=True)
    return inner.text("file", "", needed=True, one_of=("logo.svg", "logo.png")) or ""


def find_connector(app: str, folder: Path | None) -> Connector | None:
    """O conector do pipeline tem prioridade sobre o que vem com o Racky."""
    places = ([folder / "connectors" / app] if folder else []) + [LIBRARY / app]
    for place in places:
        file = place / "connector.json"
        if file.is_file():
            try:
                data = json.loads(file.read_text("utf-8"))
            except ValueError as error:
                raise Invalid(f"{app}/connector.json", [Problem("file", f"is not valid JSON ({error}).")]) from None
            return connector(data, place)
    return None


def _node(data: Any, path: str, problems: list[Problem], mode: str, folder: Path | None, zone: str | None, called: set[str]) -> Node:
    """`called`: os destinos que algum aviso usa. Esses podem existir só para ele, sem `after`."""
    read = _Reader(data, path, problems, _NODE_FIELDS)
    id = read.text("id", "", needed=True, match=_NAME, hint="3 to 40 lowercase letters, numbers and -, like clean-orders.")
    kind = read.text("kind", "step", needed=True, one_of=KINDS)
    webhook, when = False, None
    if "start" in read.data:
        start = dict(read.object("start"))
        if kind != "source":
            read.bad("start", "is only for a source.")
        webhook = start.pop("webhook", False)
        if not isinstance(webhook, bool):
            read.bad("start.webhook", "must be true or false.")
        if start:
            when = timing(start, read.at("start"), problems, zone)
    node = Node(
        id=id, kind=kind, title=read.text("title", "", limit=60), text=read.text("text", "", limit=80), after=read.items("after", str),
        connector=read.text("connector", match=_APP), connection=read.text("connection", match=re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")),
        config=read.object("config"), webhook=bool(webhook), timing=when, tables=read.items("tables", str), add=read.object("add"),
        keep=read.flag("keep"), code=read.text("code"), function=read.text("function", match=re.compile(r"[a-z_][a-z0-9_]*")),
        match=read.data.get("match"), rules=read.rules("rules", live=mode == "live"), when=read.rules("when", live=True),
        key=read.items("key", str, _COLUMN, _COLUMN_HINT), how=read.text("how", "merge", one_of=HOW),
        runs=read.text("runs", "function", one_of=WORK), tries=read.number("tries", 3, 1, 10), timeout=read.number("timeout", 120, 5, 6 * 3600),
        why=read.text("why", ""))
    if kind == "source":
        if node.after:
            read.bad("after", "must be empty: a source is where data starts.")
        if not node.connector:
            read.bad("connector", "is missing.", "The app this source reads.")
        if mode == "live" and not node.triggers and not read.data.get("start"):
            read.bad("start", "is missing.", 'In a live pipeline every source says how it starts: {"webhook": true} or {"every": "15m"}.')
    else:
        if not node.after and id not in called:
            read.bad("after", "is missing.", "The nodes this one receives rows from.")
        for name in ("tables", "add", "keep"):
            if name in read.data:
                read.bad(name, "is only for a source.")
    if id == NOTICE:
        read.bad("id", f'"{NOTICE}" is a name Racky uses.', "Choose another one.")
    if kind in ("step", "check") and node.connector:
        read.bad("connector", "is only for a source or a destination.")
    if kind == "step" and not node.code and node.match is None and not node.when:
        read.bad("code", 'is missing. A step has "code", "match" or "when".')
    if kind == "check" and not node.rules and not node.code:
        read.bad("rules", "is missing.", '[{"rule": "above", "field": "price", "value": 0}]')
    if kind == "destination":
        if not node.connector:
            read.bad("connector", "is missing.", "The app or database that receives the rows.")
    if node.match is not None:
        inner = _Reader(node.match, read.at("match"), problems, ("by", "into"))
        inner.items("by", str, _COLUMN) or inner.bad("by", "is missing.", '["email", "phone"]')
        inner.text("into", needed=True, match=_COLUMN, hint="The column that receives the id of the person.")
    if node.code and inside(folder, node.code) is None:
        leaves = node.code.startswith("/") or ".." in Path(node.code).parts
        problems.append(Problem(read.at("code"), f'"{node.code}" is not a file in the pipeline folder.', kind="wrong" if leaves else "build"))
    if node.timeout > 600 and node.runs == "function":
        read.bad("timeout", "is over 10 minutes.", 'Use "runs": "job" for long work.')
    return node


def parse(data: Any, folder: Path | None = None) -> Pipeline:
    pipeline, problems = _read(data, folder)
    if problems:
        raise Invalid("pipeline.json", problems)
    return pipeline


def _read(data: Any, folder: Path | None) -> tuple[Pipeline, list[Problem]]:
    """O pipeline com tudo que deu para ler, e os problemas. Com problema, só serve para desenhar."""
    problems: list[Problem] = []
    read = _Reader(data, "", problems, _PIPELINE_FIELDS)
    if read.data.get("racky") != VERSION:
        read.bad("racky", f"must be {VERSION}.")
    name = read.text("name", folder.name if folder else "pipeline", needed=True, match=_NAME, hint="3 to 40 lowercase letters, numbers and -, like customer-360.")
    if name in TAKEN:
        read.bad("name", f'"{name}" is a name Racky uses.', "Choose another one.")
    place = read.text("place", "mac", needed=True, one_of=PLACES)
    mode = read.text("mode", "live", needed=True, one_of=MODES)
    region = read.text("region", needed=place != "mac", hint="The region of the cloud, for example us-east-1.", limit=40)
    if place == "mac" and region:
        read.bad("region", "is only for a cloud.")
    zone = read.zone("zone") or ("UTC" if "zone" in read.data else None)  # escrito errado já é um problema: não repete em cada horário
    schedule = timing(read.data["schedule"], "schedule", problems, zone) if read.data.get("schedule") is not None else None
    if schedule and mode == "live":
        read.bad("schedule", 'is only for "mode": "runs".', "In a live pipeline each source has its own start.")
    raw = read.data.get("nodes")
    if not isinstance(raw, list) or not raw:
        read.bad("nodes", "is missing.", "The list of sources, steps, checks and destinations.")
        raw = []
    called = {to for one in read.object("alerts").values() if isinstance(one, dict) and isinstance(one.get("to"), list) for to in one["to"] if isinstance(to, str)}
    nodes: dict[str, Node] = {}
    connectors: dict[str, Connector] = {}
    for i, item in enumerate(raw):
        path, before = f"nodes[{i}]", len(problems)
        node = _node(item, path, problems, mode, folder, zone, called)
        if node.id in nodes:
            problems.append(Problem(f"{path}.id", f'"{node.id}" is used twice.'))
        node = _connected(node, path, problems, place, folder, connectors)
        problems[before:] = [dataclasses.replace(one, node=node.id) for one in problems[before:]]
        if node.id:
            nodes.setdefault(node.id, node)
    for i, item in enumerate(raw):
        after = item.get("after") if isinstance(item, dict) else None
        for one in [after] if isinstance(after, str) else after if isinstance(after, list) else ():
            if isinstance(one, str) and one not in nodes:
                problems.append(Problem(f"nodes[{i}].after", f'"{one}" is not a node.', f"Nodes: {', '.join(nodes)}.", node=str(item.get("id") or "")))
    if not any(node.kind == "source" for node in nodes.values()) and raw:
        read.bad("nodes", "needs at least one source.")
    if mode == "runs" and schedule is None and not any(node.triggers for node in nodes.values()) and "schedule" not in read.data:
        read.bad("schedule", "is missing.", 'Say when it runs, like {"at": "06:00"}, or give a source a "start".')
    alerts = _alerts(read.object("alerts"), problems, nodes, connectors)
    if alerts and "zone" not in read.data:
        read.bad("zone", "is missing.", 'An alert counts the days of the person: write it like "America/Sao_Paulo".')
    limits = _Reader(read.object("limits"), "limits", problems, ("events_per_day", "repair_usd_per_day"))
    limits.number("events_per_day", EVENTS_PER_DAY, 1, 10_000_000)
    limits.number("repair_usd_per_day", 0, 0, 100)
    pipeline = Pipeline(name=name, place=place, mode=mode, nodes=tuple(nodes.values()), region=region, zone=zone or "UTC", client=read.text("client", limit=60),
                        about=read.text("about", ""), schedule=schedule, alerts=alerts, limits=read.object("limits"), layout=read.object("layout"),
                        connectors=connectors, folder=folder)
    return _straight(pipeline, problems), problems


def _straight(pipeline: Pipeline, problems: list[Problem]) -> Pipeline:
    """Sem setas para o nada nem em círculo, para que `order` e `upstream` sirvam até a um rascunho."""
    known = {node.id for node in pipeline.nodes}
    nodes = {node.id: dataclasses.replace(node, after=tuple(one for one in node.after if one in known)) for node in pipeline.nodes}
    done: set[str] = set()
    while ready := [id for id, node in nodes.items() if id not in done and done.issuperset(node.after)]:
        done.update(ready)
    if len(done) < len(nodes):
        lost = [id for id in nodes if id not in done]
        problems.append(Problem("nodes", "the nodes go around in a circle.", f'Follow the "after" of {", ".join(lost)}: one of them points back.'))
        nodes |= {id: dataclasses.replace(nodes[id], after=tuple(one for one in nodes[id].after if one in done)) for id in lost}
    return dataclasses.replace(pipeline, nodes=tuple(nodes.values()))


def _connected(node: Node, path: str, problems: list[Problem], place: str, folder: Path | None, connectors: dict[str, Connector]) -> Node:
    """O nó conferido contra o conector dele. Um conector que ainda não existe vira um vazio, para a tela já ter o que desenhar."""
    def bad(name: str, message: str, hint: str = "", kind: str = "wrong") -> None:
        problems.append(Problem(f"{path}.{name}" if name else path, message, hint, kind=kind))

    if not node.connector:
        return node if node.title else dataclasses.replace(node, title=node.id.replace("-", " ").capitalize())
    found = connectors.get(node.connector)
    if found is None:
        try:
            found = find_connector(node.connector, folder)
            if found is None:
                bad("connector", f'there is no connector "{node.connector}".', "Create connectors/<app>/ or use one from the library.", "build")
        except Invalid as error:
            problems.extend(Problem(f"connectors/{node.connector}: {p.path}", p.message, p.hint) for p in error.problems)
    if found is None:
        found = Connector(app=node.connector, title=node.connector.replace("_", " ").capitalize(), logo="app")
        connectors.setdefault(node.connector, found)
        return dataclasses.replace(node, title=node.title or found.title)
    connectors[node.connector] = found
    if node.webhook and found.receives is None:
        bad("start.webhook", f"{found.title} has no webhook in its connector.", 'Use {"every": "15m"}.')
    elif node.webhook and place == "mac":
        bad("start.webhook", "does not work on this Mac: no app can reach it.", 'Use {"every": "1m"}, or run this pipeline in a cloud.')
    elif node.webhook and node.timing is None and found.asks is not None:
        bad("start.every", "is missing.", f'{found.title} can also be asked, and that brings what came before today and what a webhook lost: "every": "6h".')
    if node.timing and found.asks is None:
        bad("start", f"{found.title} cannot be asked for data.", 'Use {"webhook": true}.')
    if node.kind == "source" and not node.triggers and found.asks is None:
        bad("connector", f"{found.title} cannot be asked for data.", 'Use "start": {"webhook": true}.')
    if node.kind == "destination":
        if found.writes is None:
            bad("connector", f"{found.title} cannot receive rows.")
        elif node.how not in (found.writes.get("how") or HOW):
            bad("how", f'{found.title} cannot "{node.how}".', f"Use: {', '.join(found.writes['how'])}.")
        elif node.how == "merge" and not node.key:
            bad("key", "is missing.", 'The columns that identify one row, for example ["order_id"].')
    if not found.optional and not node.connection:
        bad("connection", "is missing.", f"The name of the {found.title} account, for example {node.connector.replace('_', '-')}-main.")
    for name, message, hint in _config(node, found):
        bad(f"config.{name}", message, hint)
    return dataclasses.replace(node, title=node.title or found.title, tables=_tables(node, found, bad))


def _tables(node: Node, connector: Connector, bad: Any) -> tuple[str, ...]:
    if node.kind != "source":
        return ()
    gives = list(connector.gives)
    for name in {*node.tables, *node.add}.difference(gives):
        bad("tables" if name in node.tables else f"add.{name}", f'{connector.title} does not give "{name}".', f"It gives: {', '.join(gives)}.")
    tables = tuple(dict.fromkeys(name for name in node.tables if name in gives))
    if not node.tables:
        if len(gives) > 1:
            bad("tables", "is missing.", f"{connector.title} gives {', '.join(gives)}. Say which of them this pipeline uses, or all of them would fall in the same place.")
        tables = tuple(gives)
    for table, columns in node.add.items():
        for column, how in columns.items() if isinstance(columns, dict) else (("", None),):
            if not _COLUMN.fullmatch(column) or not isinstance(how, dict) or how.get("type") not in clean.TYPES:
                bad(f"add.{table}.{column}", "is not a column.", f'Write {{"sku": {{"from": "data.sku", "type": "id"}}}}. Types: {", ".join(clean.TYPES)}.')
    if node.keep:
        for table in tables:
            if not (node.key or connector.gives[table].get("key")):
                bad("key", "is missing.", f'What identifies one row of "{table}", so Racky keeps only the newest of each.')
    return tables


def _config(node: Node, connector: Connector) -> list[tuple[str, str, str]]:
    """O que está escrito em `config` contra o que o conector pede em `settings`. Com uma conexão, o que completa um endereço vem dela: é a pessoa,
    e não quem escreve o pipeline, que diz para onde a credencial vai."""
    known, found = {one.get("name"): one for one in connector.settings}, []
    theirs = {name for name, one in known.items() if one.get("on") == "connection" or f"{{{name}}}" in " ".join(connector.hosts)} if node.connection else set()
    for name, value in node.config.items():
        asked = known.get(name)
        if asked is None:
            found.append((name, f"is not a setting of {connector.title}.", f"Settings: {', '.join(map(str, known)) or 'none'}."))
        elif name in theirs:
            found.append((name, "comes from the connection, not from here.", "The person fills it when signing in. Take it out."))
        elif name == "start_from" and not (isinstance(value, str) and _SINCE.fullmatch(value.strip())):
            found.append((name, "is not valid.", 'Use days, like "60d", or a date, like "2026-01-31".'))
        elif wrong := _misfit(value, asked):
            found.append((name, *wrong))
    for name, asked in known.items():
        if asked.get("needed") and node.config.get(name) in (None, "", []) and name not in theirs:
            found.append((name, "is missing.", str(asked.get("hint") or asked.get("title") or "")))
    return found


def _misfit(value: Any, asked: Mapping[str, Any]) -> tuple[str, str] | None:
    options = asked.get("options") or ()
    match asked.get("type"):
        case "number" if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "must be a number.", ""
        case "switch" if not isinstance(value, bool):
            return "must be true or false.", ""
        case "object" if not isinstance(value, dict):
            return "must be an object.", ""
        case "list" if not isinstance(value, (str, list)):
            return "must be a list.", ""
        case "time" if not (isinstance(value, str) and _AT.fullmatch(value)):
            return "must be a time of day.", 'Write it like "06:00".'
        case "choice" if value not in options:
            return f'"{str(value)[:40]}" is not valid.', f"Use one of: {', '.join(map(str, options))}."
    return None


def _alerts(data: Mapping[str, Any], problems: list[Problem], nodes: Mapping[str, Node], connectors: Mapping[str, Connector]) -> tuple[Alert, ...]:
    found = []
    for id, one in data.items():
        read = _Reader(one, f"alerts.{id}", problems, ("from", "when", "every", "to", "text"))
        if not _NAME.fullmatch(id):
            read.bad("", f'"{id}" is not valid.', "3 to 40 lowercase letters, numbers and -, like late-orders.")
        node, when = read.text("from", "", needed=True), read.rules("when", live=True, alert=True)
        if node and (node not in nodes or nodes[node].kind != "destination"):
            read.bad("from", f'"{node}" is not a destination.', "An alert looks at the rows that are already in a destination.")
        if not when:
            read.bad("when", "is missing.", '[{"rule": "passed", "field": "promised_date"}, {"rule": "empty", "field": "delivered_at"}]')
        every = timing({"every": read.data["every"]}, read.path, problems) if "every" in read.data else None
        if every and every.every < 900:
            read.bad("every", "must be 15 minutes or more.")
        to = read.items("to", str) or (NOTICE,)
        for name in to:
            target = nodes.get(name)
            if name != NOTICE and (target is None or target.kind != "destination" or target.how != "append"
                                   or all(setting.get("name") != "text" for setting in connectors[target.connector or ""].settings)):
                read.bad("to", f'"{name}" cannot carry a message.', f'Use "{NOTICE}", or a destination that writes to people, like Slack, with "how": "append".')
        found.append(Alert(id, node, when, read.text("text", "", needed=True, limit=300), to, every.every if every and every.every else 3600))
    return tuple(found)


def _json(folder: Path) -> Any:
    file = folder / "pipeline.json"
    if not file.is_file():
        raise Invalid(str(file), [Problem("file", "does not exist.")])
    try:
        return json.loads(file.read_text("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise Invalid("pipeline.json", [Problem("file", f"is not valid JSON ({error}).")]) from None


def load(folder: str | Path) -> Pipeline:
    """Lê `<folder>/pipeline.json` com os conectores. Lança `Invalid` com a lista de problemas."""
    folder = Path(folder)
    return parse(_json(folder), folder)


def draft(folder: str | Path) -> tuple[Pipeline, list[Problem]]:
    """O que já dá para desenhar e o que falta. Nunca lança: um agente grava o arquivo várias vezes antes de ele estar pronto."""
    folder = Path(folder)
    try:
        return _read(_json(folder), folder)
    except Invalid as error:
        return Pipeline(name=folder.name, place="mac", mode="live", nodes=(), folder=folder), error.problems
