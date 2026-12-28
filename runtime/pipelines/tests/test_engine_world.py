"""O mundo dos testes do motor: um pipeline inteiro na memória, com apps de mentira, e um destino em SQLite que obedece `_v` como um banco obedece.

    world = World(self, LIVE)
    world.send("shop", {"id": 1, "email": "ana@x.com"})
    world.settle()
    world.box.rows("people")

Os testes deste arquivo são o caminho feliz, ponta a ponta. Cada promessa do motor tem o arquivo dela: `test_engine_*.py`.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from racky import model, values
from racky.connect import auth
from racky.engine.core import STOPPED, Engine, WebRequest, WebResponse
from racky.engine.worker import InProcess
from racky.ports import Unavailable
from tests.memory_place import Faults, memory_place

AT = 2_000_001_600  # 18 de maio de 2033, 04:00 UTC: sempre depois do relógio de verdade, que é o que `ctx.hurry` olha
KEY, TOKEN = "k" * 32, "a shared secret"
LEASE = 90  # segundos que a fila espera por quem levou uma mensagem

_ID, _TEXT = {"type": "id", "needed": True}, {"type": "text"}
_HOOK = {"signature": {"scheme": "token", "header": "x-token"}, "id": "header:x-id", "type": "header:x-type", "time": "header:x-time"}


def _app(name: str, **what: Any) -> str:
    return json.dumps({"racky": 1, "app": name, "title": name.capitalize(), "logo": name, **what})


FILES = {
    # Uma loja: clientes e pedidos por aviso. O aviso de "apagado" só traz o número.
    "connectors/shop/connector.json": _app("shop", receives=_HOOK, gives={
        "customers": {"key": ["shop_id"], "events": ["customers/update"], "fields": {
            "shop_id": {**_ID, "from": "id"}, "email": {"type": "email"}, "phone": {"type": "phone"}, "name": _TEXT,
            "total": {"from": "total_spent", "type": "money", "decimal": "."}}},
        "orders": {"key": ["order_id"], "events": ["orders/create", "orders/updated"], "fields": {
            "order_id": {**_ID, "from": "id"}, "status": _TEXT, "note": _TEXT, "amount": {"type": "money", "decimal": "."}}}},
        says={"customers/update": "{name} spent {total:money}"}),
    "connectors/shop/connector.py": '''
def rows(ctx, event):
    table = event.type.split("/")[0]
    if event.type.endswith("/delete"):
        return {table: [{"id": event.body["id"], "_deleted": True}]}
    return {table: event.body if isinstance(event.body, list) else [event.body]} if table in ("customers", "orders") else {}
''',
    # Um bate-papo: só conhece o telefone.
    "connectors/chat/connector.json": _app("chat", receives=_HOOK, gives={"contacts": {"key": ["phone"], "fields": {
        "phone": {"type": "phone", "needed": True}, "name": _TEXT, "last_message": {"from": "text", "type": "text"}}}}),
    "connectors/chat/connector.py": "",
    # Uma planilha: a cada pergunta traz tudo de novo. `pages` no arquivo = uma lista de páginas, e o cursor é quantas já foram.
    "connectors/sheet/connector.json": _app("sheet", settings=[{"name": "sheet", "title": "File"}], asks={"every": "5m"}, gives={"rows": {
        "key": ["email"], "fields": {"email": {"type": "email", "needed": True}, "phone": {"type": "phone"}, "plan": _TEXT}}}),
    "connectors/sheet/connector.py": '''
import json
from pathlib import Path

def fetch(ctx):
    given = json.loads(Path(ctx.config["sheet"]).read_text())
    if isinstance(given, list):
        yield {"rows": given}
        return
    for number, page in enumerate(given["pages"][ctx.cursor or 0:], (ctx.cursor or 0) + 1):
        ctx.cursor = number
        yield {"rows": page}
''',
    # O destino. Como um banco: grava tudo ou nada, só troca a linha por uma versão maior, não toca coluna que não veio, e esquece o que apagou.
    "connectors/box/connector.json": _app("box", settings=[{"name": "box", "title": "File"}], writes={"how": ["merge", "append", "replace"]}),
    "connectors/box/connector.py": '''
import contextlib
import json
import sqlite3

from racky import values

@contextlib.contextmanager
def _open(ctx):
    with contextlib.closing(sqlite3.connect(ctx.config["box"], isolation_level=None)) as db:
        db.execute("PRAGMA synchronous = OFF")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.execute("COMMIT")

def prepare(ctx):
    with _open(ctx) as db:
        db.execute("CREATE TABLE IF NOT EXISTS rows (name, key, v, row, PRIMARY KEY (name, key))")
        db.execute("CREATE TABLE IF NOT EXISTS seen (name, columns)")
        db.execute("INSERT INTO seen VALUES (?, ?)", (ctx.table["name"], json.dumps(ctx.table["columns"], sort_keys=True)))

def write(ctx, rows):
    table, columns = ctx.table, ctx.table["columns"]
    with _open(ctx) as db:
        if table["how"] == "replace":
            db.execute("DELETE FROM rows WHERE name = ? AND v < ?", (table["name"], min((row["_v"] for row in rows), default=float("inf"))))
        for id, row in zip(table["ids"], values.plain(rows)):
            v, gone = row.pop("_v"), row.pop("_deleted", False)
            key = values.dumps([row[name] for name in table["key"]]) if table["how"] == "merge" else id
            if table["how"] == "merge" and not all(row.get(name) for name in table["key"]):
                raise ValueError(f"a row without its key: {row}")
            old = db.execute("SELECT v, row FROM rows WHERE name = ? AND key = ?", (table["name"], key)).fetchone()
            if old and old[0] >= v:
                continue
            if gone:
                db.execute("DELETE FROM rows WHERE name = ? AND key = ?", (table["name"], key))
                continue
            if not set(row) <= set(columns):
                raise ValueError(f"columns nobody prepared: {set(row) - set(columns)}")
            merged = {**(json.loads(old[1]) if old else {}), **{name: row.get(name) for name in columns}}
            db.execute("INSERT OR REPLACE INTO rows VALUES (?, ?, ?, ?)", (table["name"], key, v, json.dumps(merged)))

def count(ctx):
    with _open(ctx) as db:
        return db.execute("SELECT count(*) FROM rows WHERE name = ?", (ctx.table["name"],)).fetchone()[0]
''',
    "steps.py": '''
def clean(row):
    return {**row, "name": row["name"].strip().title()} if row.get("name") else row
''',
}


def source(id: str, app: str | None = None, **more: Any) -> dict[str, Any]:
    tables = {"tables": ["customers", "orders"]} if (app or id) == "shop" else {}  # quem dá mais de uma tabela diz quais vêm
    return {"id": id, "kind": "source", "connector": app or id, "start": {"webhook": True}, **tables, **more}


def step(id: str, *after: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "step", "after": list(after), **({} if "match" in more or "when" in more else {"code": "steps.py"}), **more}


def check(id: str, *after: str, rules: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "check", "after": list(after), "rules": rules, **more}


def box(id: str, *after: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "destination", "after": list(after), "connector": "box", **more}


ORDERS = [source("shop"), box("orders", "shop", key=["order_id"])]
PEOPLE = [source("shop"), source("chat"), source("sheet", start={"every": "5m"}), step("clean", "shop", "chat", "sheet"),
          step("match", "clean", match={"by": ["email", "phone"], "into": "customer_id"}), box("people", "match", key=["customer_id"])]


class Outside(InProcess):
    """O código de fora, que também pode dar errado: `wrong(job)` devolve o erro no lugar de rodar."""

    def __init__(self, faults: Faults):
        self.jobs: list[dict[str, Any]] = []
        self.wrong: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda job: None
        self._faults = faults

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        self.jobs.append(dict(job))
        error = self.wrong(self.jobs[-1])
        if error:
            yield {"error": {"text": "wrong on purpose", "after": None, **error}}
        elif job["do"] == "fetch":
            yield from super().run(job)
        else:
            try:
                yield from self._faults.run(f"code.{job['do']}", lambda: list(super(Outside, self).run(job)), write=job["do"] == "write")
            except Unavailable as error:
                yield {"error": {"kind": "retry", "text": str(error), "after": None}}

    def did(self, what: str, node: str) -> list[dict[str, Any]]:
        return [job for job in self.jobs if job["do"] == what and job["node"]["id"] == node]


class Box:
    """O que está gravado no destino."""

    def __init__(self, path: Path):
        self.path = path

    def _ask(self, query: str, *values: Any) -> list[tuple]:
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            try:
                return db.execute(query, values).fetchall()
            except sqlite3.OperationalError:
                return []  # ninguém preparou nada ainda

    def rows(self, table: str) -> list[dict[str, Any]]:
        return [json.loads(row) for (row,) in self._ask("SELECT row FROM rows WHERE name = ? ORDER BY key", table)]

    def columns(self, table: str) -> dict[str, str]:
        """As da última vez que o motor mandou preparar."""
        found = self._ask("SELECT columns FROM seen WHERE name = ? ORDER BY rowid DESC LIMIT 1", table)
        return json.loads(found[0][0]) if found else {}

    def clear(self) -> None:
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM rows")


class World:
    def __init__(self, test: unittest.TestCase, nodes: list[dict[str, Any]], *, files: Mapping[str, str] | None = None, at: float = AT,
                 parallel: int = 1, jobs: bool = False, name: str = "aws", secrets: Mapping[str, Any] | None = None, **pipeline: Any):
        self.folder = Path(tempfile.mkdtemp(prefix="racky-test-"))
        self.rough = False  # verdadeiro: o teste estraga o lugar de propósito, e o motor pode parar no meio
        self.sent = 0  # avisos que o motor aceitou
        self._test = test
        test.addCleanup(self.close)
        for path, text in {**FILES, **(files or {})}.items():
            (self.folder / path).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / path).write_text(text)
        self.box, self.sheet = Box(self.folder / "box.db"), self.folder / "sheet.json"
        self.nodes, self._more, self._secrets = nodes, {"mode": "live", **pipeline}, secrets or {}
        self._place = lambda: memory_place(name, at=at, parallel=parallel, jobs=jobs)
        self._engines: list[Engine] = []
        self.begin()

    def begin(self) -> None:
        """Tudo do zero, na mesma pasta: nada guardado no lugar, nada no destino."""
        self.place = self._place()
        self.clock, self.faults, self.state = self.place.clock, self.place.faults, self.place.state
        self.box.path.unlink(missing_ok=True)
        self.fill([])
        for node in self.nodes:
            if node["kind"] == "source":
                self.place.secrets.all[f"webhook-{node['id']}"] = json.dumps({"key": KEY, "address": f"https://x.test/in/{node['id']}/{KEY}", "secret": [TOKEN]})
        for connection, doc in self._secrets.items():
            self.sign_in(connection, doc)
        self.code = Outside(self.faults)
        self.engine = self.restart()

    def pipeline(self) -> model.Pipeline:
        """A pasta como está agora."""
        nodes = [{**node, "config": {**self._config(node["connector"]), **node.get("config", {})}} if "connector" in node else node for node in self.nodes]
        about = {"racky": 1, "name": "test-pipeline", "place": "aws", "region": "us-east-1", **self._more, "nodes": nodes}
        (self.folder / "pipeline.json").write_text(json.dumps(about))
        return model.load(self.folder)

    def _config(self, app: str) -> dict[str, str]:
        """Onde estão os arquivos deste teste, só para o conector que pede."""
        known, places = json.loads((self.folder / f"connectors/{app}/connector.json").read_text()), {"box": str(self.box.path), "sheet": str(self.sheet)}
        return {one["name"]: places[one["name"]] for one in known.get("settings", ()) if one["name"] in places}

    def restart(self) -> Engine:
        """Outro processo, com o mesmo estado guardado. O de antes some sem se despedir."""
        self.faults.restart()
        self.engine = self.another()
        return self.engine

    def another(self) -> Engine:
        """Mais um processo ao mesmo tempo que os outros."""
        self._engines.append(Engine(self.place, self.pipeline(), self.code, self.clock))
        self._engines[-1].kit.state.sleep = lambda seconds: None  # sem dormir de verdade
        return self._engines[-1]

    def close(self) -> None:
        """Um teste que faz muitos mundos fecha cada um antes do fim, e a memória dele volta."""
        if not self._engines:
            return
        stopped = [] if self.rough else [line for line in self.log() if line["text"].startswith(STOPPED)]
        for engine in self._engines:
            engine.close()
        shutil.rmtree(self.folder, ignore_errors=True)
        self._engines = []
        del self.place, self.state, self.clock, self.faults, self.code, self.engine
        self._test.assertEqual(stopped, [])

    # O que acontece do lado de fora --------------------------------------------------------------------------------------------------
    def sign_in(self, connection: str, doc: dict[str, Any]) -> None:
        """A pessoa entra, e diz sim a cada app deste pipeline que usa a conexão."""
        pipeline = self.pipeline()
        for node in pipeline.nodes:
            if node.connection == connection:
                doc = auth.allow(doc, pipeline.name, pipeline.connectors[node.connector])
        self.place.secrets.all[connection] = json.dumps(doc)

    def fill(self, rows: Any) -> None:
        """A planilha inteira passa a ser esta."""
        self.sheet.write_text(json.dumps(rows))

    def send(self, source: str, body: Any, *, type: str = "", id: str = "", at: float | None = None, token: str = TOKEN, key: str = KEY) -> WebResponse:
        """O app manda um aviso."""
        kinds = {"shop": "customers/update", "chat": "message"}
        headers = {"X-Token": token, "X-Type": type or kinds.get(source, ""), "X-Time": repr(self.clock.at if at is None else at), "Content-Type": "application/json"}
        if id:
            headers["X-Id"] = id
        answer = self.engine.receive(WebRequest("POST", f"/in/{source}/{key}", {}, headers, json.dumps(body).encode()))
        self.sent += answer.status == 200
        return answer

    # O que o lugar faz ---------------------------------------------------------------------------------------------------------------
    def work(self, limit: int = 10) -> int:
        messages = self.place.queue.receive(limit, LEASE)
        if messages:
            self.engine.work(messages, self.clock.at + 60)
        return len(messages)

    def settle(self, seconds: float = 0) -> None:
        """Trabalha até não haver mais nada para agora. O relógio pula até `seconds` para a frente, de mensagem em mensagem."""
        end = self.clock.at + seconds
        while True:
            while self.work():
                pass
            due = self.place.queue.next_due()
            if due is None or due > end:
                self.clock.at = end if seconds else self.clock.at
                return
            self.clock.at = max(self.clock.at, due)

    def minutes(self, many: int = 1) -> None:
        """O relógio do lugar bate uma vez por minuto, e a fila anda no meio."""
        for _ in range(many):
            self.engine.tick()
            self.settle(60)
        self.engine.tick()

    # O que ficou ---------------------------------------------------------------------------------------------------------------------
    def count(self, key: str = "total") -> dict[str, int]:
        return {name: amount for name, amount in self.state.dump("count").get(key, {}).items() if name != "turn" and amount}

    def incidents(self, state: str = "open") -> dict[str, dict[str, Any]]:
        """Por título."""
        return {one["title"]: {**one, "id": id} for id, one in self.state.dump("incident").items() if one["state"] == state}

    def held(self) -> int:
        """Quantas fichas esperam conserto, contadas uma a uma."""
        return sum(doc["rows"] for (part, key) in list(self.state.all) if part.startswith("held:") and (doc := self.state.dump(part).get(key)))

    def waiting(self) -> set[str]:
        """Os avisos que esperam conserto, pelo id que o app deu."""
        docs = [doc for part in {part for part, _ in list(self.state.all)} if part.startswith("held:") for doc in self.state.dump(part).values()]
        return {doc["file"].rpartition("/")[2].removesuffix(".json") for doc in docs if "file" in doc}

    def left(self) -> list[str]:
        """O que ainda está na porta dos destinos."""
        return sorted(name for name in self.place.files.all if name.startswith("stage/"))

    def feed(self) -> list[dict[str, Any]]:
        return list(self.state.dump("feed").values())

    def log(self) -> list[dict[str, Any]]:
        return [line for name, (data, _) in self.place.files.all.items() if name.startswith("logs/") for line in values.from_lines(data)]


def without(rows: list[dict[str, Any]], *columns: str) -> list[dict[str, Any]]:
    """Sem as colunas de sorteio, e em ordem de conteúdo."""
    left = [{name: value for name, value in row.items() if name not in columns} for row in rows]
    return sorted(left, key=lambda row: json.dumps(row, sort_keys=True))


class HappyPath(unittest.TestCase):
    def test_a_webhook_becomes_a_row(self):
        world = World(self, ORDERS)
        self.assertEqual(world.send("shop", {"id": 7, "status": "paid", "amount": "249.90", "extra": 1}, type="orders/create", id="e1").status, 200)
        self.assertEqual(world.box.rows("orders"), [])  # receber só guarda; quem trabalha é a fila
        world.settle()
        self.assertEqual(world.box.rows("orders"), [{"order_id": "7", "status": "paid", "amount": "249.90"}])
        self.assertEqual(world.box.columns("orders")["amount"], "decimal")
        world.minutes()
        self.assertEqual(world.count(), {"events": 1, "rows": 1})
        self.assertEqual(world.count("dest:orders") | {"at": 0}, {"written": 1, "rows": 1, "at": 0})
        self.assertEqual((world.held(), world.left(), world.incidents()), (0, [], {}))

    def test_the_same_price_in_a_csv_and_in_a_spreadsheet(self):
        """O fornecedor manda ora um CSV ("2.166,04"), ora uma planilha, onde o custo é um número. A mesma coluna lê os dois."""
        cost = {"cost": {"from": "data.Cost", "type": "money", "decimal": ","}, "data": {"type": "json"}}
        world = World(self, [source("sheet", start={"every": "5m"}, add={"rows": cost}), box("prices", "sheet", key=["email"])])
        world.fill([{"email": "a@x.com", "data": {"Cost": "2.166,04"}}, {"email": "b@x.com", "data": {"Cost": 2166.04}}, {"email": "c@x.com", "data": {"Cost": 1.234}}])
        world.minutes()
        self.assertEqual([(row["cost"], row["data"]) for row in world.box.rows("prices")],
                         [("2166.04", {"Cost": "2.166,04"}), ("2166.04", {"Cost": "2166.04"}), ("1.234", {"Cost": "1.234"})])

    def test_three_apps_feed_one_row(self):
        world = World(self, PEOPLE)
        world.fill([{"email": "Ana@X.com ", "phone": "+55 11 98765-4321", "plan": "gold"}])
        world.send("shop", {"id": 1, "email": "ana@x.com", "name": "ana lima", "total_spent": "1200.00"})
        world.send("chat", {"phone": "+5511987654321", "text": "hi"})
        world.minutes()
        self.assertEqual(without(world.box.rows("people"), "customer_id"), [{
            "shop_id": "1", "email": "ana@x.com", "phone": "+5511987654321", "name": "Ana Lima", "total": "1200.00", "last_message": "hi", "plan": "gold"}])
        self.assertEqual({one["text"] for one in world.feed()}, {"ana lima spent 1,200.00", "message", "Row ana@x.com"})


if __name__ == "__main__":
    unittest.main()
