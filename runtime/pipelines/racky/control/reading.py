"""Roda uma função de um conector no processo preso deste Mac, com a rede e o login de verdade ou com respostas guardadas, e devolve o que ela trouxe.

O login sai do cofre aqui, com as mesmas travas do motor, e vai pronto para o processo: quem escreveu o código nunca o vê.
"""

from __future__ import annotations

import ast
import contextlib
import os
import re
import stat
import tempfile
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import clean, http
from racky.connect import auth
from racky.control.parts import Parts
from racky.control.readonly import Readonly
from racky.engine.kit import day
from racky.model import Connector, Node
from racky.places.mac.ports import Secrets
from racky.places.mac.sandbox import Sandboxed
from racky.ports import PlaceError
from racky.repair import replay

ENOUGH, EMPTY = 100, 5   # linhas que bastam para ver um app responder, e páginas sem nenhuma até parar
VISIT = ("page.png", "page.html", "requests.json")   # o que o navegador deixa de uma visita que deu errado
BIGGEST = 5 * 1024 * 1024                            # bytes de cada um

Rows = list[dict[str, Any]]


@dataclass(slots=True)
class Read:
    """O que uma função do conector devolveu."""

    rows: Rows = field(default_factory=list)      # como o app mandou, cada uma com `_table`
    pages: int = 0
    requests: int = 0
    cursor: Any = None
    value: Any = None
    logs: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None
    whole: bool = False                                                   # chegou ao fim sozinha
    answers: list[dict[str, Any]] = field(default_factory=list)           # as últimas respostas cruas, já sem credencial
    last: Rows = field(default_factory=list)                              # as linhas da última página com alguma
    visit: dict[str, bytes] = field(default_factory=dict)


@dataclass(slots=True)
class Reading:
    """Um conector como este nó o usa. `pipeline`: quem a pessoa deixou usar o login."""

    parts: Parts
    node: Node
    connector: Connector
    zone: str
    packages: Path | None = None
    pipeline: str = ""
    guard: Readonly | None = None      # com ele só leitura sai deste Mac: é código que ninguém leu ainda

    def signed(self, live: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        """O acesso pronto deste app e, num banco ou numa caixa de e-mail, o endereço que a PESSOA digitou, que pode ser um da rede dela."""
        if not live:
            return {}, ""
        now = self.parts.now()
        if "id" in live:
            secrets = Secrets(self.parts.vault, self.parts.home / "pipelines" / "locks")   # as mesmas travas do motor: dois não renovam ao mesmo tempo
            doc = auth.fresh(str(live["id"]), secrets, _NoState(), now)
            access = {**auth.access(self.connector, doc, self.pipeline), "agent": doc.get("agent") or ""}
        else:
            doc = dict(live)
            access = auth.access(self.connector, doc, None)
        access = {name: access[name] for name in ("headers", "params", "values", "cookies", "agent", "hide") if name in access}   # o resto não sai daqui
        return access, str(doc.get("dial") or "") if self.connector.kind in ("database", "mail") else ""

    def run(self, do: str, until: float, access: Mapping[str, Any], near: str = "", *, most: int = 0, **more: Any) -> Read:
        """`most`: para com tantas linhas. Parar no meio mata o processo, e quem lê não muda nada no app."""
        [read] = self.each(do, until, access, [more], near, most=most)
        return read

    def each(self, do: str, until: float, access: Mapping[str, Any], several: Iterable[Mapping[str, Any]], near: str = "", *, most: int = 0) -> list[Read]:
        """A mesma função várias vezes, no mesmo processo: uma vez por aviso guardado."""
        connector, done = self.connector, []
        job = {**self._job(do, until), "folder": str(connector.folder), "file": "connector.py", "hosts": list(connector.hosts), "access": dict(access),
               "connection": self.node.connection or ("typed" if access else None)}
        with tempfile.TemporaryDirectory(prefix="racky-read-") as folder:
            if self.node.runs == "browser" and do == "fetch":
                for more in several:
                    done.append(_read(self.parts.computers.run({**job, **more, "scratch": folder, "pipeline": self.pipeline}), most))
                    done[-1].visit = _visit(Path(folder) / "evidence")
                return done
            sandbox = Sandboxed(Path(folder).resolve(), most=1)
            with self.guard.open(job, near) if self.guard else contextlib.nullcontext((job, near)) as (job, near):
                try:
                    return [_read(sandbox.run({**job, **more}, near=near), most) for more in several]
                finally:
                    sandbox.close()

    @contextlib.contextmanager
    def replayed(self, calls: Sequence[Mapping[str, Any]]) -> Iterator[Callable[[str, float], Read]]:
        """Um `run(do, until)` que responde com `calls`, sem rede nenhuma: o processo não tem endereço para onde ir."""
        connector = self.connector
        known = _guessed(connector, calls)
        config = {**{str(one["name"]): known.get(str(one["name"]), "example") for one in connector.settings if one.get("needed")}, **self.node.config}
        try:
            hosts = [http.fill_host(host, {**config, **known}) for host in connector.hosts]
        except ValueError:
            hosts = list(connector.hosts)
        with tempfile.TemporaryDirectory(prefix="racky-try-") as temp:
            root = Path(temp).resolve()
            replay.write(connector.folder or Path(), root / "code", calls, hosts)
            sandbox = Sandboxed(root / "scratch", most=1)

            def run(do: str, until: float) -> Read:
                return _read(sandbox.run({**self._job(do, until), "folder": str(root / "code"), "file": replay.FILE, "function": do, "hosts": [],
                                          "access": {"values": known}, "node": {"id": self.node.id, "config": config}}), 0)
            try:
                yield run
            finally:
                sandbox.close()

    def _job(self, do: str, until: float) -> dict[str, Any]:
        now = self.parts.now()
        return {"do": do, "node": {"id": self.node.id, "config": dict(self.node.config)}, "app": self.connector.app, "gives": dict(self.connector.gives),
                "tables": list(self.node.tables), "zone": self.zone, "now": now, "day": day(now, self.zone), "deadline": until,
                **({"packages": str(self.packages)} if self.packages else {})}

    # As linhas ----------------------------------------------------------------------------------------------------------------------------
    def fields(self, table: str) -> dict[str, Any]:
        return {**((self.connector.gives.get(table) or {}).get("fields") or {}), **self.node.add.get(table, {})}

    def key(self, table: str) -> tuple[str, ...]:
        return self.node.key or tuple((self.connector.gives.get(table) or {}).get("key") or ())

    def name(self, row: Mapping[str, Any]) -> tuple[str, ...] | None:
        """De que registro é esta linha, já limpa: a tabela e a chave. None quando falta um pedaço dela."""
        key = [row.get(column) for column in self.key(row["_table"])]
        return (row["_table"], *map(str, key)) if key and all(one not in (None, "") for one in key) else None

    def cleaned(self, rows: Rows) -> Rows:
        """Com os nomes e os tipos de `gives`. Uma coluna que não veio aparece vazia: é o que se quer ver."""
        done = []
        for raw in rows:
            known = self.fields(raw["_table"])
            given = {name: value for name, value in raw.items() if name != "_table"}
            row = clean.item(given, known)[0] if known else given
            done.append({"_table": raw["_table"], **{name: None for name in known}, **row, **({"_deleted": True} if raw.get("_deleted") else {})})
        return done


def _read(messages: Any, most: int) -> Read:
    read, empty = Read(), 0
    with contextlib.closing(messages) if hasattr(messages, "close") else contextlib.nullcontext(messages) as lines:
        try:
            for message in lines:
                if "log" in message:
                    read.logs.append(str(message["log"]))
                elif "value" in message:
                    read.value = message["value"]
                    if isinstance(read.value, dict) and all(isinstance(one, dict) and "rows" in one for one in read.value.values()):
                        read.rows += [{**row, "_table": table} for table, given in read.value.items() for row in given["rows"]]
                elif "page" in message:
                    page = message["page"]
                    new = [{**row, "_table": table} for table, given in page["tables"].items() for row in given["rows"]]
                    read.pages, read.cursor, read.requests = read.pages + 1, page["cursor"], read.requests + len(page.get("requests") or ())
                    read.rows, read.last, empty = read.rows + new, new or read.last, 0 if new else empty + 1
                    if most and (len(read.rows) >= most or empty >= EMPTY):
                        break
                elif end := message.get("done") or message.get("error"):
                    read.error, read.whole, read.answers = message.get("error"), "done" in message, end.get("answers") or []
        except PlaceError as error:
            read.error = {"kind": "retry", "text": str(error)}
    return read


def _visit(folder: Path) -> dict[str, bytes]:
    """A foto, o HTML e os pedidos. Quem escreveu ali pode ter sido o código: um link não é seguido."""
    found = {}
    with contextlib.suppress(OSError):
        inside = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in VISIT:
                with contextlib.suppress(OSError), open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=inside), "rb") as file:
                    if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                        found[name] = file.read(BIGGEST)
        finally:
            os.close(inside)
    return found


def functions(connector: Connector) -> set[str]:
    """As funções do conector, lidas sem rodar."""
    try:
        tree = ast.parse(((connector.folder or Path()) / "connector.py").read_bytes())
    except (OSError, SyntaxError, ValueError):
        return {"fetch"}   # quem roda dá o erro inteiro, com a linha
    return {one.name for one in tree.body if isinstance(one, ast.FunctionDef)}


class _NoState:
    """`auth.fresh` só usa o State onde o cofre não sabe dar a vez; o deste Mac sabe."""

    def __getattr__(self, name: str) -> Any:
        raise PlaceError("This Mac keeps the turn of a sign-in in the vault.")


def _guessed(connector: Connector, calls: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Os campos da conexão antes do login: os que completam um endereço (`{shop}.example.com`) saem dos endereços das amostras, os outros são "example"."""
    known: dict[str, str] = {}
    for host in connector.hosts:
        pattern = re.sub(r"\\\{([a-z_][a-z0-9_]*)\\\}", r"(?P<\1>[a-z0-9.:-]+)", re.escape(host))
        for call in calls if "(?P<" in pattern else ():
            if found := re.fullmatch(pattern, urllib.parse.urlsplit(str(call.get("url"))).netloc.lower()):
                known = {**found.groupdict(), **known}
    asked = [one for one in connector.settings if one.get("on") == "connection"] + [one for one in connector.auth.get("fields") or () if not one.get("secret")]
    return {**{str(one["name"]): "example" for one in asked}, **known}
