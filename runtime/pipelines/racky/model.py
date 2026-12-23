"""O desenho de um pipeline (`pipeline.json`) e de um conector (`connector.json`): ler, conferir e dizer o que está errado.

Quem escreve estes arquivos quase sempre é um agente. Por isso `load` junta TODOS os problemas, cada um com o caminho e a dica de como
consertar, em vez de parar no primeiro. O formato completo está em `docs/pipelines/spec/01-modelo.md`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import zoneinfo
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = 1
PLACES = ("aws", "gcp", "azure", "mac")
MODES = ("live", "runs")
KINDS = ("source", "step", "check", "destination")
WORK = ("function", "job", "browser")
HOW = ("merge", "append", "replace")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
LIBRARY = Path(__file__).parent / "library"

_NAME = re.compile(r"[a-z][a-z0-9-]{1,38}[a-z0-9]")
_APP = re.compile(r"[a-z][a-z0-9_]{0,38}")
_COLUMN = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_EVERY = re.compile(r"(\d+)\s*(m|min|h|d)")
_AT = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_HOST = re.compile(r"(\*\.)?[a-z0-9{}_.-]+(:\d+)?")


@dataclass(frozen=True, slots=True)
class Problem:
    path: str     # nodes[2].start.every
    message: str  # em inglês: pode chegar à tela
    hint: str = ""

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
    code: str | None = None                              # step e check: "steps/clean.py"
    function: str | None = None                          # nome da função em `code`; o padrão é o id com _ no lugar de -
    match: Mapping[str, Any] | None = None               # step: junta a mesma pessoa. {"by": ["email", "phone"], "into": "customer_id"}
    rules: tuple[Mapping[str, Any], ...] = ()            # check
    when: tuple[Mapping[str, Any], ...] = ()             # só deixa passar as linhas que cumprem estas regras
    key: tuple[str, ...] = ()                            # destination: o que identifica uma linha
    how: str = "merge"                                   # destination
    runs: str = "function"                               # function (curto), job (longo ou pesado), browser (precisa de navegador)
    tries: int = 3
    timeout: int = 120                                   # segundos
    why: str = ""                                        # por que roda onde roda; o agente escreve, a tela mostra

    @property
    def triggers(self) -> bool:
        return self.webhook or self.timing is not None


@dataclass(frozen=True, slots=True)
class Pipeline:
    name: str
    place: str
    mode: str
    nodes: tuple[Node, ...]
    region: str | None = None
    client: str | None = None
    about: str = ""
    schedule: Timing | None = None                       # só no modo runs
    alerts: Mapping[str, Any] = field(default_factory=dict)
    limits: Mapping[str, Any] = field(default_factory=dict)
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
            self.bad(name, f"must be a whole number from {low} to {high}.")
            return default
        return value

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


def timing(data: Any, path: str, problems: list[Problem]) -> Timing | None:
    """`{"every": "15m"}` ou `{"at": "06:00", "days": "weekdays", "zone": "America/Sao_Paulo"}`."""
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
    zone = read.text("zone", needed=True, hint='The time zone the person lives in, for example "America/Sao_Paulo".') or "UTC"
    try:
        zoneinfo.ZoneInfo(zone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        read.bad("zone", f'"{zone}" is not a time zone.', 'Use a name like "America/Sao_Paulo" or "Europe/Lisbon".')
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


def _inside(folder: Path | None, relative: str) -> Path | None:
    """O arquivo dentro da pasta do pipeline, ou None quando sai dela ou não existe."""
    if folder is None:
        return Path(relative)
    root = folder.resolve()
    target = (root / relative).resolve()
    return target if target.is_file() and root in target.parents else None


_NODE_FIELDS = ("id", "kind", "title", "text", "after", "connector", "connection", "config", "start", "code", "function", "match", "rules",
                "when", "key", "how", "runs", "tries", "timeout", "why")
_CONNECTOR_FIELDS = ("racky", "app", "title", "logo", "kind", "about", "hosts", "auth", "settings", "receives", "asks", "gives", "writes", "says",
                     "docs", "built")
_PIPELINE_FIELDS = ("racky", "name", "client", "about", "place", "region", "mode", "schedule", "nodes", "alerts", "limits", "layout")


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
                inner.bad(f"fields.{column}", "is not a column name.", "Lowercase letters, numbers and _.")
            if not isinstance(how, dict) or not isinstance(how.get("type"), str):
                inner.bad(f"fields.{column}", 'needs a "type".', "Types: see racky.clean.TYPES.")
        for column in inner.items("key", str):
            if fields and column not in fields:
                inner.bad("key", f'"{column}" is not one of the fields.')
    receives, asks, writes = read.data.get("receives"), read.data.get("asks"), read.data.get("writes")
    if receives is not None:
        inner = _Reader(receives, "receives", problems, ("signature", "hello", "id", "type", "time", "events", "register", "limit", "answer_in"))
        if not isinstance(inner.data.get("signature"), dict):
            inner.bad("signature", "is missing.", "Every webhook must prove who sent it. See docs/pipelines/spec/02-conectores.md.")
    if asks is not None:
        _Reader(asks, "asks", problems, ("every", "overlap", "cursor", "about"))
    if writes is not None:
        _Reader(writes, "writes", problems, ("how", "every", "about", "table"))
    if receives is None and asks is None and writes is None:
        read.bad("", 'must do something: "receives", "asks" or "writes".')
    found = Connector(
        app=app, title=read.text("title", app, needed=True, limit=60), logo=read.text("logo", "", needed=True, hint="Every app has its real logo."),
        kind=read.text("kind", "app", one_of=("app", "database", "files", "site", "mail")), about=read.text("about", ""),
        hosts=read.items("hosts", str, _HOST, 'Only the host, like "api.example.com". No https:// and no path.'), auth=read.object("auth"),
        settings=read.items("settings", dict), receives=receives, asks=asks, gives=gives, writes=writes, says=read.object("says"),
        docs=read.items("docs", str), built=read.object("built"), folder=folder)
    if problems:
        raise Invalid("connector.json", problems)
    return found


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


def _node(data: Any, path: str, problems: list[Problem], mode: str, folder: Path | None) -> Node:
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
            when = timing(start, read.at("start"), problems)
    node = Node(
        id=id, kind=kind, title=read.text("title", "", limit=60), text=read.text("text", "", limit=80), after=read.items("after", str),
        connector=read.text("connector", match=_APP), connection=read.text("connection", match=re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")),
        config=read.object("config"), webhook=bool(webhook), timing=when, code=read.text("code"),
        function=read.text("function", match=re.compile(r"[a-z_][a-z0-9_]*")), match=read.data.get("match"), rules=read.items("rules", dict),
        when=read.items("when", dict), key=read.items("key", str, _COLUMN, "A column name."), how=read.text("how", "merge", one_of=HOW),
        runs=read.text("runs", "function", one_of=WORK), tries=read.number("tries", 3, 1, 10), timeout=read.number("timeout", 120, 5, 6 * 3600),
        why=read.text("why", ""))
    if kind == "source":
        if node.after:
            read.bad("after", "must be empty: a source is where data starts.")
        if not node.connector:
            read.bad("connector", "is missing.", "The app this source reads.")
        if mode == "live" and not node.triggers:
            read.bad("start", "is missing.", 'In a live pipeline every source says how it starts: {"webhook": true} or {"every": "15m"}.')
    else:
        if not node.after:
            read.bad("after", "is missing.", "The nodes this one receives rows from.")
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
    if node.code and _inside(folder, node.code) is None:
        read.bad("code", f'"{node.code}" is not a file in the pipeline folder.')
    if node.timeout > 600 and node.runs == "function":
        read.bad("timeout", "is over 10 minutes.", 'Use "runs": "job" for long work.')
    return node


def parse(data: Any, folder: Path | None = None) -> Pipeline:
    problems: list[Problem] = []
    read = _Reader(data, "", problems, _PIPELINE_FIELDS)
    if read.data.get("racky") != VERSION:
        read.bad("racky", f"must be {VERSION}.")
    name = read.text("name", "pipeline", needed=True, match=_NAME, hint="3 to 40 lowercase letters, numbers and -, like customer-360.")
    place = read.text("place", "mac", needed=True, one_of=PLACES)
    mode = read.text("mode", "live", needed=True, one_of=MODES)
    region = read.text("region", needed=place != "mac", hint="The region of the cloud, for example us-east-1.", limit=40)
    if place == "mac" and region:
        read.bad("region", "is only for a cloud.")
    schedule = timing(read.data["schedule"], "schedule", problems) if read.data.get("schedule") is not None else None
    if schedule and mode == "live":
        read.bad("schedule", 'is only for "mode": "runs".', "In a live pipeline each source has its own start.")
    raw = read.data.get("nodes")
    if not isinstance(raw, list) or not raw:
        read.bad("nodes", "is missing.", "The list of sources, steps, checks and destinations.")
        raw = []
    nodes = [_node(item, f"nodes[{i}]", problems, mode, folder) for i, item in enumerate(raw)]
    ids = [node.id for node in nodes]
    connectors: dict[str, Connector] = {}
    for i, node in enumerate(nodes):
        path = f"nodes[{i}]"
        if node.id and ids.count(node.id) > 1 and ids.index(node.id) != i:
            problems.append(Problem(f"{path}.id", f'"{node.id}" is used twice.'))
        for one in node.after:
            if one not in ids:
                problems.append(Problem(f"{path}.after", f'"{one}" is not a node.', f"Nodes: {', '.join(i for i in ids if i)}."))
        if node.connector:
            try:
                found = connectors.get(node.connector) or find_connector(node.connector, folder)
            except Invalid as error:
                problems.extend(Problem(f"connectors/{node.connector}: {p.path}", p.message, p.hint) for p in error.problems)
                continue
            if found is None:
                problems.append(Problem(f"{path}.connector", f'there is no connector "{node.connector}".', "Create connectors/<app>/ or use one from the library."))
                continue
            connectors[node.connector] = found
            if node.webhook and found.receives is None:
                problems.append(Problem(f"{path}.start.webhook", f"{found.title} has no webhook in its connector.", 'Use {"every": "15m"}.'))
            if node.webhook and place == "mac":
                problems.append(Problem(f"{path}.start.webhook", "does not work on this Mac: no app can reach it.", 'Use {"every": "1m"}, or run this pipeline in a cloud.'))
            if node.timing and found.asks is None:
                problems.append(Problem(f"{path}.start", f"{found.title} cannot be asked for data.", 'Use {"webhook": true}.'))
            if node.kind == "source" and not node.triggers and found.asks is None:
                problems.append(Problem(f"{path}.connector", f"{found.title} cannot be asked for data.", 'Use "start": {"webhook": true}.'))
            if node.kind == "destination":
                if found.writes is None:
                    problems.append(Problem(f"{path}.connector", f"{found.title} cannot receive rows."))
                elif node.how not in (found.writes.get("how") or HOW):
                    problems.append(Problem(f"{path}.how", f'{found.title} cannot "{node.how}".', f"Use: {', '.join(found.writes['how'])}."))
                elif node.how == "merge" and not node.key:
                    problems.append(Problem(f"{path}.key", "is missing.", 'The columns that identify one row, for example ["order_id"].'))
            if found.auth and not node.connection:
                problems.append(Problem(f"{path}.connection", "is missing.", f"The name of the {found.title} account, for example {node.connector}-main."))
    if not any(node.kind == "source" for node in nodes) and raw:
        read.bad("nodes", "needs at least one source.")
    if mode == "runs" and schedule is None and not any(node.triggers for node in nodes):
        read.bad("schedule", "is missing.", 'Say when it runs, like {"at": "06:00", "zone": "America/Sao_Paulo"}, or give a source a "start".')
    titled = tuple(node if node.title else _titled(node, connectors) for node in nodes)
    pipeline = Pipeline(name=name, place=place, mode=mode, nodes=titled, region=region, client=read.text("client", limit=60), about=read.text("about", ""),
                        schedule=schedule, alerts=read.object("alerts"), limits=read.object("limits"), layout=read.object("layout"), connectors=connectors,
                        folder=folder)
    if not problems:
        try:
            pipeline.order()
        except ValueError as error:
            problems.append(Problem("nodes", f"{error}.", "Follow the \"after\" of each node: one of them points back."))
    if problems:
        raise Invalid("pipeline.json", problems)
    return pipeline


def _titled(node: Node, connectors: Mapping[str, Connector]) -> Node:
    title = connectors[node.connector].title if node.connector in connectors else node.id.replace("-", " ").capitalize()
    return Node(**{name: getattr(node, name) for name in Node.__slots__ if name != "title"}, title=title)


def load(folder: str | Path) -> Pipeline:
    """Lê `<folder>/pipeline.json` com os conectores. Lança `Invalid` com a lista de problemas."""
    folder = Path(folder)
    file = folder / "pipeline.json"
    if not file.is_file():
        raise Invalid(str(file), [Problem("file", "does not exist.")])
    try:
        data = json.loads(file.read_text("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise Invalid("pipeline.json", [Problem("file", f"is not valid JSON ({error}).")]) from None
    return parse(data, folder)
