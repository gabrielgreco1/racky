import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from decimal import Decimal
from pathlib import Path

from racky import values
from racky.engine.worker import InProcess
from tests.helpers import FakeServer


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def run_code(self, code, **job):
        (self.folder / "code.py").write_text(textwrap.dedent(code))
        return list(InProcess().run({"folder": str(self.folder), "file": "code.py", "now": 1798027200, "deadline": 4e9, **job}))

    def test_fetch_pages_with_a_cursor_and_sign(self):
        pages = {None: {"items": [{"id": 1}], "next": "b"}, "b": {"items": [{"id": 2}], "next": None}}
        with FakeServer(lambda s: (200, pages[s.query.get("page")])) as server:
            got = self.run_code("""
                def fetch(ctx):
                    page = ctx.cursor
                    while True:
                        print("reading", page)
                        got = ctx.http.get(ctx.config["url"] + "/orders", params={"page": page}).json()
                        page = ctx.cursor = got["next"]
                        yield {"orders": got["items"]}
                        if not page: return
                """, do="fetch", node={"config": {"url": server.url}}, hosts=["127.0.0.1"], gives={"orders": {}},
                access={"headers": {"Authorization": "Bearer secret"}, "params": {"key": "hidden"}})
            self.assertEqual([s.headers["authorization"] for s in server.seen], ["Bearer secret"] * 2)
            self.assertEqual(server.seen[0].query, {"key": "hidden"})
        found = [m["page"] for m in got if "page" in m]
        self.assertEqual([p["cursor"] for p in found], ["b", None])
        self.assertEqual(found[0]["tables"]["orders"]["rows"], [{"id": 1}])
        self.assertEqual(found[1]["requests"][0]["status"], 200)
        self.assertNotIn("hidden", json.dumps(got))
        self.assertEqual([m["log"] for m in got if "log" in m], ["reading None", "reading b"])
        self.assertIn("done", got[-1])

    def test_rows_one_by_one_become_pages(self):
        got = self.run_code("def fetch(ctx):\n for i in range(1203): yield {'id': i}", do="fetch", gives={"orders": {}})
        self.assertEqual([len(m["page"]["tables"]["orders"]["rows"]) for m in got if "page" in m], [500, 500, 203])

    def test_one_row_step_keeps_where_it_came_from(self):
        batch = values.encode([{"total": Decimal("249.90"), "_source": "shop", "_trace": ["t1"]}, {"total": Decimal("1"), "_source": "shop", "_trace": ["t2"]}])
        got = self.run_code("""
            def clean(row, ctx):
                if row["total"] < 5: return None
                return {"total": row["total"] * 2, "shop": row["_source"]}
            """, do="step", function="clean", batch=batch)
        self.assertEqual(got[0]["value"], {"types": {"total": "decimal", "shop": "text"},
                                           "rows": [{"_source": "shop", "_trace": ["t1"], "total": "499.80", "shop": "shop"}]})

    def test_step_with_two_sources(self):
        rates = values.encode([{"usd": Decimal("5.5")}])
        batch = values.encode([{"brl": Decimal("11"), "_trace": ["a"]}, {"brl": Decimal("22"), "_trace": ["b"]}])
        got = self.run_code("""
            def convert(rows, ctx):
                rate = ctx.rows("rates")[0]["usd"]
                return [{"usd": sum(r["brl"] for r in rows) / rate}]
            """, do="step", function="convert", batch=batch, inputs={"rates": rates})
        self.assertEqual(got[0]["value"]["rows"], [{"usd": "6", "_trace": ["a", "b"]}])

    def test_a_file_next_to_the_code_is_always_the_one_of_that_folder(self):
        """Dois conectores, cada um com o seu `helpers.py`, um deles aberto só na hora da chamada."""
        for name in ("one", "two"):
            (self.folder / name / "deep").mkdir(parents=True)
            (self.folder / name / "helpers.py").write_text(f"NAME = '{name}'\n")
            (self.folder / name / "deep/more.py").write_text(f"import helpers\nNAME = helpers.NAME + '!'\n")
            (self.folder / name / "code.py").write_text("import helpers\n\ndef test(ctx):\n    import deep.more, helpers as again\n"
                                                        "    return [helpers.NAME, again.NAME, deep.more.NAME]\n")

        def said(name: str) -> list[str]:
            return next(m["value"] for m in InProcess().run({"folder": str(self.folder / name), "file": "code.py", "do": "test"}) if "value" in m)
        self.assertEqual([said(name) for name in ("one", "two", "one")], [[name, name, f"{name}!"] for name in ("one", "two", "one")])
        self.assertEqual({"helpers", "deep", "deep.more"} & set(sys.modules), set())
        (self.folder / "one/helpers.py").write_text("NAME = 'changed'\n")
        os.utime(self.folder / "one/helpers.py", (9, 9))
        self.assertEqual(said("one"), ["changed", "changed", "changed!"])  # o agente está escrevendo: vale o que está no arquivo

    def test_every_kind_of_error(self):
        for line, kind in (("ctx.stop('no such sheet')", "stop"), ("ctx.retry('busy', 30)", "retry"), ("ctx.sign_in()", "sign_in"), ("1/0", "bug"),
                           ("ctx.http.get('https://elsewhere.example.com')", "stop"), ("raise SystemExit(3)", "bug"), ("return 'x'", "stop")):
            got = self.run_code(f"def rows(ctx, event):\n {line}", do="rows", gives={"orders": {}}, hosts=["api.example.com"], event={"body": {}})
            self.assertEqual(got[-1].get("error", {}).get("kind"), kind, line)
        got = self.run_code("def clean(row):\n    return {'a': row['b']}", do="step", function="clean", batch=values.encode([{"x": 1}]))[-1]["error"]
        self.assertEqual((got["file"], got["line"], got["row"], got["text"]), ("code.py", 2, {"x": 1}, "KeyError: 'b'"))
        self.assertNotIn(str(self.folder), got["trace"])

    def test_answers_of_the_app(self):
        for status, headers, kind, after in ((401, {}, "sign_in", None), (429, {"retry-after": "900"}, "retry", 900), (404, {}, "bug", None)):
            with FakeServer(lambda s: (status, {"message": "nope"}, headers)) as server:
                got = self.run_code(f"def test(ctx): return ctx.http.get('{server.url}/me?token=abc').json()", do="test", hosts=["127.0.0.1"])[-1]["error"]
            self.assertEqual((got["kind"], got["after"]), (kind, after))
            self.assertIn("nope", got["text"])
            self.assertNotIn("abc", got["text"])

    def cookie(self, value, **more):
        return {"name": "session", "value": value, "domain": "127.0.0.1", "path": "/", "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax", **more}

    def test_a_site_changes_the_cookies_on_the_way(self):
        """O login de um site quase sempre troca o cookie num redirecionamento: o pedido seguinte já leva o novo, e ele nunca aparece no que sai."""
        def site(seen):
            if seen.path == "/old":
                return 302, "", {"location": "/new", "set-cookie": "session=second/value+1; Path=/; HttpOnly"}
            return 200, {"rows": [{"id": 1, "said": f"hello second/value+1 at {seen.headers['cookie']}"}]}
        with FakeServer(site) as server:
            got = self.run_code("""
                def fetch(ctx):
                    ctx.log("second/value+1 and second%2Fvalue%2B1") if ctx.config.get("early") else None
                    yield ctx.http.get(ctx.config["url"] + "/old").json()["rows"]
                    ctx.log("second/value+1 and second%2Fvalue%2B1")
                    raise ValueError("second/value+1")
                """, do="fetch", node={"config": {"url": server.url}}, hosts=["127.0.0.1"], gives={"rows": {}},
                access={"cookies": [self.cookie("the first value"), self.cookie("not for here", name="other", domain="else.test")], "hide": ["the first value"]})
        self.assertEqual([seen.headers["cookie"] for seen in server.seen], ["session=the first value", "session=second/value+1"])
        last = got[-1]["error"]
        self.assertEqual([one["value"] for one in last.pop("cookies")], ["second/value+1", "not for here"])
        self.assertEqual((next(m["page"] for m in got if "page" in m)["tables"]["rows"]["rows"], last["text"]), ([{"id": 1, "said": "hello •••• at session=••••"}], "ValueError: ••••"))
        self.assertNotRegex(json.dumps(got), "second.{1,3}value")

    def test_cookies_come_back_only_when_the_site_changed_them(self):
        with FakeServer(lambda s: (200, [])) as server:
            got = self.run_code("def fetch(ctx): return ctx.http.get(ctx.config['url']).json()", do="fetch", node={"config": {"url": server.url}}, hosts=["127.0.0.1"],
                                gives={"rows": {}}, access={"cookies": [self.cookie("the first value")]})
        self.assertEqual(list(got[-1]["done"]), ["seconds", "requests"])

    def test_the_last_answers_of_a_run_without_any_credential(self):
        big = "x" * (1024 * 1024 + 5)
        def app(seen):
            return 200, big if seen.path == "/4" else {"id": seen.path, "next_page_token": "abcdef123456", "access_token": "abcdef123456", "key": seen.query.get("key")}
        with FakeServer(app) as server:
            got = self.run_code("""
                def fetch(ctx):
                    for number in range(5):
                        ctx.http.request("POST" if number == 3 else "GET", f"{ctx.config['url']}/{number}?page={number}", json={"after": number, "password": "hunter22"} if number == 3 else None)
                    ctx.stop("enough")
                """, do="fetch", run=7, node={"config": {"url": server.url}}, hosts=["127.0.0.1"], gives={"rows": {}}, access={"params": {"key": "a secret key"}, "hide": ["a secret key"]})
        third, fourth, fifth = got[-1]["error"]["answers"]
        app_says = {"id": "/2", "next_page_token": "abcdef123456", "access_token": "••••", "key": "••••"}
        self.assertEqual((third["method"], third["status"], third["body"]), ("GET", 200, app_says))
        self.assertEqual((fourth["method"], fourth["sent"]), ("POST", {"after": 3, "password": "••••"}))
        self.assertEqual((fifth["cut"], len(fifth["body"])), (True, 1024 * 1024))
        self.assertEqual(third["url"], f"{server.url}/2?page=2")

    def test_code_cannot_leave_its_folder(self):
        for file in ("../secret.py", "/etc/passwd", "nothing.py"):
            got = list(InProcess().run({"do": "test", "folder": str(self.folder), "file": file}))
            self.assertEqual(got[-1]["error"]["kind"], "stop")

    def test_hosts_with_a_name(self):
        for shop, good in (("acme", True), ("evil.com/", False), ("a.b", False), ("", False)):
            got = self.run_code("def test(ctx): return 'ok'", do="test", hosts=["{shop}.myshopify.com"], access={"values": {"shop": shop}})
            self.assertEqual("value" in got[0], good, shop)

    def test_syntax_error_says_the_line(self):
        got = self.run_code("def test(ctx):\n    return (1", do="test")[-1]["error"]
        self.assertEqual((got["kind"], got["file"], got["line"]), ("bug", "code.py", 2))

    def test_as_a_process(self):
        (self.folder / "code.py").write_text("def test(ctx):\n print('hi')\n return {'name': 'Acme'}")
        job = {"do": "test", "folder": str(self.folder), "file": "code.py"}
        got = subprocess.run([sys.executable, "-B", "-m", "racky.engine.worker"], input=json.dumps(job) + "\n" + json.dumps(job) + "\n",
                             capture_output=True, text=True, timeout=20, cwd=Path(__file__).parent.parent)
        said = [json.loads(line) for line in got.stdout.splitlines()]
        self.assertEqual([m["value"] for m in said if "value" in m], [{"name": "Acme"}] * 2)
        self.assertEqual(sum("end" in m for m in said), 2)


class ValuesTests(unittest.TestCase):
    def test_there_and_back(self):
        import datetime as dt
        rows = [{"a": 1, "b": Decimal("0.10"), "c": dt.date(2026, 12, 23), "d": dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc), "e": None, "f": True,
                 "g": {"x": [1]}, "h": b"\x00", "i": "x"}]
        batch = json.loads(values.dumps(values.encode(rows)))
        self.assertEqual(batch["rows"][0]["b"], "0.10")
        self.assertEqual(values.decode(batch), rows)

    def test_a_number_inside_a_spreadsheet_row(self):
        """No arquivo ele fica número, para a limpeza; quem escreve um passo recebe o texto exato, como sempre."""
        batch = json.loads(values.dumps(values.encode([{"data": {"Cost": 2166.04, "Many": [0.1], "Text": "1,50", "Odd": float("nan"), "Exact": Decimal("249.90")}}])))
        self.assertEqual(values.decode(batch, cells=True)[0]["data"], {"Cost": 2166.04, "Many": [0.1], "Text": "1,50", "Odd": None, "Exact": "249.90"})
        self.assertEqual(values.decode(batch)[0]["data"], {"Cost": "2166.04", "Many": ["0.1"], "Text": "1,50", "Odd": None, "Exact": "249.90"})

    def test_mixed_columns(self):
        batch = values.encode([{"a": 1, "b": 1}, {"a": Decimal("1.5"), "b": "x"}, {"a": None, "b": None}])
        self.assertEqual(batch["types"], {"a": "decimal", "b": "text"})
        self.assertEqual([r["b"] for r in batch["rows"]], ["1", "x", None])


if __name__ == "__main__":
    unittest.main()
