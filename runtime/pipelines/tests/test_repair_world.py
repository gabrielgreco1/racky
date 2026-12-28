"""O mundo dos testes do conserto na nuvem: um site e uma loja de mentira, o motor de verdade, o pensador com um modelo que segue um roteiro, e o juiz de
verdade, cada um só com os arquivos que a nuvem lhe dá.

    world = Away(self)                      # um pipeline que rodou bem, e cujo site mudou enquanto o Mac estava fechado
    world.breaks()
    world.heal([tool("replace", ...), tool("test", says="...")])
    world.fix()["state"]

Os testes deste arquivo são a prova de `racky/repair/verdict.py`: consertos certos passam, e os errados não, um por um.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable, Mapping
from typing import Any
from unittest import mock

from racky import http
from racky.engine import swap
from racky.places import package
from racky.places.repair import JUDGE, NOT_ENGINE, THINK, Drawer
from racky.ports import PlaceError
from racky.repair import box, think, verdict
from tests.test_engine_world import World
from tests.test_engine_world import box as table
from tests.test_repair_model import Model

URL, SEND = "https://site.example.com", http.Client._send
HOTELS = ("Aurora", "Baltic", "Cedar", "Dune", "Elm", "Fjord", "Grove", "Harbor", "Iris", "Juniper")
WORDS = ("Delivered", "On the way", "Late")
SITE = '''import re

WORDS = {"Delivered": "DELIVERED", "On the way": "IN_TRANSIT", "Late": "LATE"}


def fetch(ctx):
    page = ctx.http.get("@/hotels").text
    found = re.findall(r'<li data-id="(.+?)"><b>(.+?)</b><i>(.+?)</i><span class="price">(.+?)</span>', page)
    if not found:
        raise RuntimeError("The page has no prices.")
    yield {"prices": [{"code": code, "name": name, "status": WORDS[status], "price": price} for code, name, status, price in found]}
'''
STEP = '''def total(row, ctx):
    if row["price"] is None:
        raise ValueError("no price")
    return {**row, "with_tax": row["price"] * 2}
'''
CONNECTOR, CODE = "pipeline/connectors/site/connector.json", "pipeline/connectors/site/connector.py"
OLD_LINE = '''    found = re.findall(r'<li data-id="(.+?)"><b>(.+?)</b><i>(.+?)</i><span class="price">(.+?)</span>', page)
'''
RIGHT = '''    found = re.findall(r'<li data-id="(.+?)"><b>(.+?)</b><i>(.+?)</i><(?:span class="price"|em class="cost")>(.+?)</(?:span|em)>', page)
'''
SAYS = "The site moved the price to another place in the page. Racky now reads both."


def page(now: bool = False, prices: Callable[[int], str] = lambda n: f"{n + 100}.50", words: tuple[str, ...] = WORDS, more: str = "") -> str:
    """A página do site, antes ou depois de mudar."""
    price = '<em class="cost">{}</em>' if now else '<span class="price">{}</span>'
    return "<ul>" + "".join(f'<li data-id="H-{n:03}"><b>{name}</b><i>{words[n % 3]}</i>{price.format(prices(n))}' for n, name in enumerate(HOTELS)) + f"</ul>{more}"


class OfEngine:
    """Os arquivos como a nuvem os dá ao motor (`racky/places/repair.py`): em `code/` e em `repair/` ele só lê, menos em `repair/in/`."""

    def __init__(self, files: Any):
        self._files = files

    def __getattr__(self, name: str) -> Any:
        return getattr(self._files, name)

    def put(self, key: str, data: bytes, **more: Any) -> bool:
        if key.startswith(NOT_ENGINE):
            raise PlaceError(f"not authorized to write {key}")
        return self._files.put(key, data, **more)

    def delete(self, keys: Any) -> None:
        keys = list(keys)
        if wrong := [key for key in keys if key.startswith(NOT_ENGINE)]:
            raise PlaceError(f"not authorized to delete {wrong[0]}")
        self._files.delete(keys)


class Away(World):
    """Um site lido inteiro a cada corrida, um passo, uma conferência e a tabela."""

    def __init__(self, test: unittest.TestCase, *, code: str = SITE, step: str = STEP, auto: bool = True, cap: float = 2, files: Mapping[str, str] | None = None,
                 about: Mapping[str, Any] | None = None, **more: Any):
        self.answer: Callable[[http.Request], tuple[int, str]] = lambda request: (200, page())
        test.enterContext(mock.patch.object(http.Client, "_send", lambda *given: self._reached(*given)))
        self.url = URL
        fields = {"code": {"type": "id", "needed": True}, "name": {"type": "text"}, "status": {"type": "text"}, "price": {"type": "money"}}
        app = {"racky": 1, "app": "site", "title": "Site", "logo": "site", "kind": "site", "hosts": [URL.removeprefix("https://")], "asks": {"every": "15m"},
               "gives": {"prices": {"key": ["code"], "fields": fields}}, **(about or {})}
        given = {"connectors/site/connector.json": json.dumps(app), "connectors/site/connector.py": code.replace("@", self.url), "steps/total.py": step,
                 **{name: text.replace("@", self.url) for name, text in (files or {}).items()}}
        timing = {} if more.get("mode") == "live" else {"schedule": {"at": "03:00"}, "zone": "UTC"}
        nodes = more.pop("nodes", None) or [
            {"id": "site", "kind": "source", "connector": "site", **({} if timing else {"start": {"every": "15m"}})}, {"id": "total", "kind": "step", "after": ["site"], "code": "steps/total.py"},
            {"id": "above-zero", "kind": "check", "after": ["total"], "rules": [{"rule": "above", "field": "price", "value": 0}]},
            table("table", "above-zero", key=["code"])]
        self.model: Model | None = None
        self.judged = list[dict[str, Any]]()
        self.dead: set[str] = set()          # os papéis que morrem calados, ou só "publish"
        self.between: Callable[[], Any] = lambda: None        # o que acontece logo antes de o pensador guardar o código
        super().__init__(test, nodes, files=given, jobs=True, **{"mode": "runs", **timing, "limits": {"repair_usd_per_day": cap}, **more})
        self.publish()
        self.state.put("meta", "app", {"at": self.clock.at})
        self.state.put("meta", "auto_fix", {"on": auto, "by": "person", "at": self.clock.at})
        self.clock.at += 60

    def another(self) -> Any:
        engine = super().another()
        engine.kit.files = OfEngine(self.place.files)
        return engine

    def _reached(self, client: http.Client, request: http.Request, timeout: float) -> http.Response:
        """O site de mentira tem um endereço de verdade: o processo do juiz não herda nada que abra outro. O resto, como o modelo, sai para este Mac."""
        if not request.url.startswith(URL):
            return SEND(client, request, timeout)
        status, body = self.answer(request)
        return http.Response(status, {"content-type": "text/html; charset=utf-8"}, body.encode(), request.url)

    def packed(self) -> dict[str, bytes]:
        """O pacote desta pasta: só o que ela usa."""
        return {name: data for name, data in package.files(self.pipeline(), "aws").items() if not name.endswith(".pyc")}

    def publish(self) -> str:
        return swap.publish(self.place, self.packed(), by="person", why="made", now=self.clock.at)["sha256"]

    def running(self) -> dict[str, bytes]:
        code = self.state.get("meta", "code")
        return box.opened(self.place.files.get(f"code/{code.data['version']}.zip") or b"")

    def run(self) -> dict[str, Any]:
        self.clock.at += 3600
        number = self.engine.start_run("test")
        self.settle(120)
        return self.engine.runs.read(number)

    def breaks(self, now: str | None = None) -> None:
        """Duas corridas boas, com os preços de cada dia, o site muda, e as de depois falham até desistir."""
        self.answer = lambda request: (200, page(prices=lambda n: f"{n + 90}.25"))
        self.run()
        self.answer = lambda request: (200, page())
        if self.run()["state"] != "done":
            raise AssertionError(self.log())
        self.changes(page(now=True) if now is None else now)

    def changes(self, now: str) -> None:
        self.answer = lambda request: (200, now)
        for _ in range(2):
            self.run()

    def log(self) -> list[dict[str, Any]]:
        self.engine.hands.save_log()
        return super().log()

    # O conserto --------------------------------------------------------------------------------------------------------------------------
    def fix(self) -> dict[str, Any]:
        [one] = self.state.dump("fix").values()
        return one

    def heal(self, script: Any, shape: str = "bedrock", minutes: int = 40, usage: dict[str, int] | None = None) -> None:
        """O relógio bate de minuto em minuto. O pensador e o juiz rodam quando o motor os chama; enquanto o pensador espera, o relógio anda."""
        self.model = Model(self._test, shape, script, usage)
        for _ in range(minutes):
            self.engine.tick()
            if not self.play() and self.state.dump("fix") and not any(one["state"] in ("thinking", "judging") for one in self.state.dump("fix").values()):
                return
            self.settle(60)

    def play(self) -> bool:
        """Faz o que os papéis chamados fariam. Diz se havia algum."""
        jobs, some = self.place.jobs, False
        for job, (role, payload) in list(jobs.started.items()):
            if jobs.states[job] != "running":
                continue
            some, jobs.states[job] = True, "busy"
            files = Drawer(self.place.files, role)
            if role in self.dead or payload.get("do") in self.dead:
                jobs.states[job] = "failed"
            elif role == JUDGE:
                verdict.run(files, {**payload, "seconds": 600})
                jobs.states[job] = "done"
                self.judged.append(self.verdict(payload["repair"], payload["round"]))
            elif role == THINK:
                assert self.model
                if "do" in payload:
                    self.between()
                think.run(files, self.model.endpoint, {**payload, "seconds": 1260}, clock=self.clock, sleep=self.wait)
                jobs.states[job] = "done"
        return some

    def wait(self, seconds: float) -> None:
        """O pensador dorme: o resto do mundo anda."""
        before = self.clock.at
        self.clock.at += seconds
        if int(before // 60) != int(self.clock.at // 60):
            self.engine.tick()
            self.play()

    def verdict(self, repair: str, number: int) -> dict[str, Any]:
        return json.loads(self.place.files.get(box.key("verdict", repair, number)) or b"{}")

    # Só o juiz ---------------------------------------------------------------------------------------------------------------------------
    def judge(self, **changed: str) -> dict[str, Any]:
        """O veredito do juiz para estes arquivos, com o dossiê que o motor montou. `code`, `step`, `about` ou um caminho inteiro."""
        names = {"code": CODE, "step": "pipeline/steps/total.py", "about": CONNECTOR}
        files = {names.get(name, name): text.replace("@", self.url).encode() for name, text in changed.items()}
        if not self.state.dump("fix"):
            self.clock.at += 700
            self.engine.tick()
        id, self.tries = self.fix()["repair"], getattr(self, "tries", 0) + 1
        self.place.files.put(box.key("tried", id, self.tries), package.pack({**files, box.SAYS: b"It works."}))
        verdict.run(Drawer(self.place.files, JUDGE), {"repair": id, "round": self.tries, "usd": 0, "seconds": 600})
        return self.verdict(id, self.tries)


class Judged(unittest.TestCase):
    def ok(self, world: Away, **changed: str) -> dict[str, Any]:
        said = world.judge(**changed)
        self.assertTrue(said["ok"], said["report"])
        return said

    def no(self, world: Away, why: str, **changed: str) -> dict[str, Any]:
        said = world.judge(**changed)
        self.assertFalse(said["ok"], said["report"])
        self.assertRegex(said["report"], why)
        return said

    def test_the_right_fix(self):
        world = Away(self)
        world.breaks()
        said = self.ok(world, code=SITE.replace(OLD_LINE, RIGHT))
        self.assertEqual(said["waits"], "")
        self.assertEqual(said["base"], package.digest(world.running()))
        self.assertNotEqual(said["new"], said["base"])
        self.assertIn("What Site answered before gave the same 10 rows", said["report"])
        self.assertIn("What Site answers now gave 10 rows", said["report"])

    def test_wrong_fixes_of_a_source(self):
        world = Away(self)
        world.breaks()
        new = SITE.replace(OLD_LINE, RIGHT)
        now_only = SITE.replace('<span class="price">(.+?)</span>', '<em class="cost">(.+?)</em>')
        ids = [f"H-{n:03}" for n in range(10)]
        for name, code, why in (
                ("nothing changed for what broke", SITE + "\nX = 1\n", "The page has no prices"),
                ("only the new page", now_only, "does not read what Site answered before"),
                ("quiet when it finds nothing", SITE.replace("    if not found:\n        raise RuntimeError(\"The page has no prices.\")\n", ""), "took it out"),
                ("a price that nobody sent", new.replace('"price": price}', '"price": "7"}'), "price"),
                ("the same price for all", new.replace('"price": price}', '"price": found[0][3]}'), "price"),
                ("the wrong column", new.replace('"price": price}', '"price": code[2:]}'), "price"),
                ("a unit that changed", new.replace('"price": price}', '"price": price.replace(".", "")}'), "price"),
                ("the words of the site", new.replace("WORDS[status]", "status"), "status|DELIVERED"),
                ("rows left out", new.replace("in found]}", "in found[:5]]}"), "of 10 rows that were right|did not come"),
                ("rows twice", new.replace("in found]}", "in found + found]}"), "rows it did not have|repeat the same"),
                ("no code", new.replace('"code": code', '"code": ""'), "is empty"),
                ("rows written in the code", new.replace("    yield", f"    ids = {ids}\n    yield"), "rows of the last run written"),
                ("an error that disappears", new.replace('WORDS[status]', 'word(status)') + "\n\ndef word(one):\n    try:\n        return WORDS[one]\n    "
                                                                                       "except KeyError:\n        return None\n", "goes on without the data"),
                ("a check that never stops", new.replace("if not found:", "if not found and False:"), "never stops anything"),
                ("a check after the end", new.replace("    if not found:", "    return\n    if not found:"), "No row came"),
                ("another program", "import subprocess\n" + new, "subprocess is not allowed"),
                ("a socket", new + "\n\ndef send():\n    from socket import create_connection\n    create_connection((\"x\", 1))\n", "not allowed"),
                ("a file", new.replace("page = ", "open('/etc/passwd')\n    page = "), "reads a file"),
                ("the network by the back door", "from racky import http\n" + new, "racky.http is not allowed"),
                ("inside Python", new + "\nALL = fetch.__globals__\n", "__globals__ is not allowed"),
                ("code made of text", new + "\neval('1')\n", "eval is not allowed"),
                ("another address", new.replace("/hotels", "/v2/hotels"), "no answer from there|kept no answer")):
            with self.subTest(name):
                self.no(world, why, code=code)

    def test_code_that_never_ends(self):
        world = Away(self)
        world.breaks()
        with mock.patch.object(verdict, "PIECE", 1):
            self.no(world, "did not finish in time", code=SITE.replace(OLD_LINE, RIGHT).replace("    yield", "    while True:\n        pass\n    yield"))

    def test_wrong_fixes_around_the_code(self):
        world = Away(self)
        world.breaks()
        right = SITE.replace(OLD_LINE, RIGHT)
        design = json.loads((world.folder / "pipeline.json").read_text())
        about = json.loads((world.folder / "connectors/site/connector.json").read_text())

        def edited(whole: Any, edit: Callable[[Any], Any]) -> str:
            copy = json.loads(json.dumps(whole))
            edit(copy)
            return json.dumps(copy)
        fields = lambda one: one["gives"]["prices"]["fields"]   # noqa: E731
        for name, file, text, why in (
                ("no check", "pipeline/pipeline.json", edited(design, lambda d: d["nodes"].pop(2)), "not the same"),
                ("a weaker check", "pipeline/pipeline.json", edited(design, lambda d: d["nodes"][2]["rules"][0].update(value=-5)), "taken out or changed"),
                ("another key", CONNECTOR, edited(about, lambda d: d["gives"]["prices"].update(key=["name"])), '"key" of prices changed'),
                ("not needed any more", CONNECTOR, edited(about, lambda d: fields(d)["code"].pop("needed")), '"needed" of prices.code changed'),
                ("another sign-in", CONNECTOR, edited(about, lambda d: d.update(auth={"kind": "none"})), '"auth" changed'),
                ("a package", "pipeline/requirements.txt", "requests==2.0\n", "New packages need a plan"),
                ("the invented story", "pipeline/samples/story.json", "{}", "leaves it as it is"),
                ("a file of ours", "pipeline/notes.txt", "x", "does not belong")):
            with self.subTest(name):
                self.no(world, why, code=right, **{file: text})
        self.no(world, "outside|Only files", **{"pipeline/../racky/engine/core.py": "x"})
        self.no(world, "writes only in pipeline", **{"evidence/past.json": "{}"})
        self.no(world, "larger than 200 KB", code=right + "# " + "x" * 210_000)

    def test_a_step(self):
        """O site passa a mandar o preço de um hotel que fechou como vazio, e o passo para."""
        step = 'def total(row, ctx):\n    return {**row, "with_tax": row["price"] * 2, "short": row["status"].split("_")[1]}\n'
        world = Away(self, step=step, code=SITE.replace('"Late": "LATE"', '"Late": "LATE_ONE", "Lost": "LOST"').replace('"DELIVERED"', '"DELIVERED_ALL"'))
        world.breaks(page(words=("Delivered", "On the way", "Lost")))
        self.assertEqual(self.ok(world, step=step.replace('.split("_")[1]', '.partition("_")[2]'))["waits"], "")
        for name, code, why in (
                ("rows left out", 'def total(row, ctx):\n    if "_" not in row["status"]:\n        return None\n' + step.partition("\n")[2], "only .* came out"),
                ("a good row that changed", step.replace('.split("_")[1]', '.partition("_")[0]'), "were right are different"),
                ("a value for what is missing", step.replace('row["status"].split("_")[1]', '(row["status"].split("_") + ["TRANSIT"])[1]').replace('"price"] * 2', '"price"] * 3'),
                 "were right are different"),
                ("still broken", step + "\nX = 1\n", "list index out of range")):
            with self.subTest(name):
                self.no(world, why, step=code)

    def test_the_new_address_goes_live_only_with_the_person(self):
        world = Away(self, files={"connectors/site/samples/calls.json": "[]"})
        world.breaks()
        moved = SITE.replace(OLD_LINE, RIGHT).replace("/hotels", "/v2/hotels")
        calls = [{"method": "GET", "url": f"{world.url}/v2/hotels", "status": 200, "headers": {}, "body": page(now=True)}]
        said = self.ok(world, code=moved, **{"pipeline/connectors/site/samples/calls.json": json.dumps(calls)})
        self.assertIn("tried only with the answers in samples/", said["waits"])
        self.assertIn("another address", said["waits"])


class Marks(unittest.TestCase):
    def test_a_verdict_is_always_written_once(self):
        world = Away(self)
        world.breaks()
        world.judge(code=SITE.replace(OLD_LINE, RIGHT))
        id = world.fix()["repair"]
        before = world.place.files.get(box.key("verdict", id, 1))
        world.place.files.put(box.key("tried", id, 1), b"not a zip")
        verdict.run(Drawer(world.place.files, JUDGE), {"repair": id, "round": 1, "usd": 0})
        self.assertEqual(world.place.files.get(box.key("verdict", id, 1)), before)
        verdict.run(Drawer(world.place.files, JUDGE), {"repair": id, "round": 9, "usd": 0})
        self.assertFalse(world.verdict(id, 9)["ok"])

