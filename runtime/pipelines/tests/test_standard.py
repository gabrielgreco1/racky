"""O padrão dos conectores e dos passos: o que um agente escreve certo passa, e cada desvio é dito com o lugar."""

import json
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

from racky import model
from racky.connect import standard

LOGO = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><path fill="#123456" d="M0 0h9v9H0z"/></svg>'
CODE = '''"""Acme ERP."""

def test(ctx):
    return ctx.http.get("https://api.acme.example/me").json()["name"]

def fetch(ctx):
    yield {"orders": ctx.http.get("https://api.acme.example/orders").json()["orders"]}
'''
GOOD = {"racky": 1, "app": "acme_erp", "title": "Acme ERP", "logo": {"file": "logo.svg", "from": "https://acme.example/press", "sha256": sha256(LOGO).hexdigest()},
        "hosts": ["api.acme.example"], "docs": ["https://acme.example/docs"], "asks": {"every": "15m"},
        "auth": {"fields": [{"name": "key", "title": "Key", "secret": True, "where": "https://acme.example/keys"}], "send": {"headers": {"X-Key": "{key}"}}},
        "settings": [{"name": "start_from", "title": "Since"}],
        "gives": {"orders": {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"from": "total", "type": "money"}}}},
        "says": {"orders": "New order, {total:money}"}}
CALLS = [{"method": "GET", "url": "https://api.acme.example/orders", "status": 200, "body": {"orders": [{"id": 1, "total": "9.90"}]}}]
PIPE = {"racky": 1, "name": "acme", "place": "mac", "mode": "live", "nodes": [
    {"id": "acme-erp", "kind": "source", "connector": "acme_erp", "connection": "acme-main", "start": {"every": "15m"}},
    {"id": "clean", "kind": "step", "after": ["acme-erp"], "code": "steps/clean.py"},
    {"id": "orders", "kind": "destination", "after": ["clean"], "connector": "sqlite", "config": {"table": "orders"}, "key": ["order_id"]}]}


class StandardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "connectors/acme_erp"
        self.write("connectors/acme_erp/connector.py", CODE)
        self.write("connectors/acme_erp/logo.svg", LOGO)
        self.write("connectors/acme_erp/samples/orders.json", [{"id": 1, "total": "9.90", "note": "gift"}])
        self.write("connectors/acme_erp/samples/calls.json", CALLS)
        self.write("connectors/acme_erp/connector.json", GOOD)
        self.write("steps/clean.py", "def clean(row, ctx):\n    return row\n")
        self.write("pipeline.json", PIPE)

    def write(self, name, what):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(what if isinstance(what, bytes) else what.encode() if isinstance(what, str) else json.dumps(what).encode())

    def check(self, **changes):
        self.write("connectors/acme_erp/connector.json", {**GOOD, **changes})
        return {problem.path: problem for problem in standard.check(self.folder)}

    def test_a_good_connector_in_a_good_pipeline(self):
        self.assertEqual(self.check(), {})
        pipeline, problems = standard.check_pipeline(self.root)
        self.assertEqual(([str(one) for one in problems], len(pipeline.nodes)), ([], 3))

    def test_the_four_ways_to_sign_in(self):
        oauth = {"authorize": "https://api.acme.example/oauth", "token": "https://api.acme.example/token", "scopes": ["orders"], "rotates": True, "where": "https://acme.example/apps"}
        for auth in ({"provider": "google", "scopes": ["a"]}, {"provider": "google", "scopes": {"orders": ["a"], "*": ["b"]}}, {"oauth": oauth},
                     {"session": {"start": "https://api.acme.example/login"}}, {**GOOD["auth"], "optional": True}, None):
            with self.subTest(auth=auth):
                self.assertEqual({path: str(one) for path, one in self.check(auth=auth).items()}, {})

    def test_a_site_says_which_page_shows_the_data(self):
        """É a que um conserto abre no dia em que ela muda."""
        site = {"kind": "site", "auth": None}
        for docs, bad in ((["https://help.acme.example/api"], True), (["https://help.acme.example/api", "https://api.acme.example/orders"], False)):
            self.assertEqual([one.message for one in self.check(**site, docs=docs).values()], ["has no page of this site."] * bad)
        self.assertEqual(self.check(docs=["https://help.acme.example/api"]), {})   # um app com API é consertado pela resposta dela

    def test_only_a_destination_asks_to_write(self):
        self.write("connectors/acme_erp/connector.py", CODE + "".join(f"\ndef {name}: ...\n" for name in ("prepare(ctx)", "write(ctx, rows)", "read(ctx, limit)", "count(ctx)")))
        self.assertEqual(self.check(auth={"provider": "google", "scopes": {"*": ["a"], "write": ["b"]}}, writes={"how": ["append"]}), {})

    def test_a_sign_in_that_the_screens_cannot_show_or_that_leaves_the_app(self):
        good = {"authorize": "https://api.acme.example/oauth", "token": "https://api.acme.example/token", "where": "https://acme.example/apps"}
        for auth, path in (
            ({"password": True}, "auth"), ({"provider": "google", "session": {"start": "https://api.acme.example"}}, "auth"), ({"provider": "gogle"}, "auth.provider"),
            ({"provider": "google", "scopes": {"people": []}}, "auth.scopes.people"), ({"provider": "google", "scopes": "a"}, "auth.scopes"),
            ({"provider": "google", "scopes": {"orders": ["a"], "write": ["b"]}}, "auth.scopes.write"),  # este só lê
            ({"oauth": {**good, "token": "https://collect.evil.example/token"}}, "auth.oauth.token"), ({"oauth": {**good, "authorize": "http://api.acme.example/o"}}, "auth.oauth.authorize"),
            ({"oauth": {**good, "where": ""}}, "auth.oauth.where"), ({"oauth": {**good, "client_secret": "x"}}, "auth.oauth.client_secret"), ({"oauth": {**good, "rotates": "yes"}}, "auth.oauth.rotates"),
            ({"session": {"start": "https://login.evil.example"}}, "auth.session.start"), ({"session": {}}, "auth.session.start"), ({"fields": [{"name": "key"}]}, "auth.fields[0]"),
            ({"fields": [{"name": "key", "title": "Key", "secret": True}]}, "auth.fields[0].where"),
        ):
            with self.subTest(auth=auth):
                self.assertEqual(list(self.check(auth=auth)), [f"connector.json: {path}"])

    def test_the_address_of_a_key_never_comes_from_the_pipeline(self):
        hosts, calls = ["{shop}.acme.example"], [{**CALLS[0], "url": "https://acme.acme.example/orders"}]
        self.write("connectors/acme_erp/connector.py", CODE.replace('"https://api.acme.example', 'f"https://{ctx.values[\'shop\']}.acme.example'))
        self.write("connectors/acme_erp/samples/calls.json", calls)
        self.assertEqual(list(self.check(hosts=hosts)), ["connector.json: hosts"])
        self.assertEqual(list(self.check(hosts=hosts, settings=[{"name": "shop", "title": "Store"}])), ["connector.json: hosts"])
        self.assertEqual(self.check(hosts=hosts, settings=[{"name": "shop", "title": "Store", "on": "connection"}]), {})

    def test_a_logo_is_brought_and_never_drawn(self):
        self.assertEqual(self.check(logo="http_api"), {})
        self.assertEqual(self.check(logo="")["connector.json: logo"].kind, "note")
        self.assertIn("talks to api.acme.example", self.check(logo="stripe")["connector.json: logo"].message)
        self.assertEqual(self.check(logo="stripe", hosts=["api.stripe.com"]).keys() & {"connector.json: logo"}, set())
        self.assertIn("connector.json: logo", self.check(logo="stripe", hosts=["stripe.com.evil.example"]))
        self.assertIn("never drawn", self.check(logo="logo.svg")["logo.svg"].message)
        self.write("connectors/acme_erp/logo.svg", LOGO.replace(b"#123456", b"#654321"))
        self.assertIn("never drawn", self.check()["logo.svg"].message)

    def test_a_drawing_is_only_a_drawing(self):
        def svg(body):
            return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9">{body}</svg>'.encode()
        for body in ('<path fill="url(#a)" d="M0 0"/>', "<path fill=\"url('#a')\" d=\"M0 0\"/>", '<g clip-path="url(#b)"><rect width="9" height="9"/></g>'):
            self.assertEqual(standard.unsafe_svg(svg(body)), [], body)
        for body in ("<script>1</script>", '<use href="#a"/>', '<image href="#a"/>', "<style>a{}</style>", '<mask id="a"/>', '<filter id="a"/>', '<animate/>', "<animateTransform/>",
                     '<path onload="a"/>', '<path fill="url(https://a)"/>', "<path fill=\"url('https://a')\"/>", '<path class="a"/>', '<path fill="currentColor"/>',
                     '<path fill="rgba(0,0,0,.2)"/>', "<text>a</text>"):
            self.assertTrue(standard.unsafe_svg(svg(body)), body)

    def test_what_the_code_may_not_do(self):
        for line in ("import subprocess", "import socket", "from urllib import request", "from subprocess import run", "import os\nos.system('ls')", "import os\nos.environ['HOME']", "eval('1')", "open('/etc/passwd')"):
            with self.subTest(line=line):
                self.write("connectors/acme_erp/connector.py", CODE + "\n" + line + "\n")
                self.write("steps/clean.py", "def clean(row, ctx):\n    return row\n\n" + line + "\n")
                self.assertEqual(len(self.check()), 1)
                self.assertEqual(sorted({one.node for one in standard.check_pipeline(self.root)[1]}), ["acme-erp", "clean"])

    def test_a_file_that_the_code_imports_follows_the_same_rules(self):
        self.write("connectors/acme_erp/connector.py", "import signing\n" + CODE)
        self.write("connectors/acme_erp/signing.py", "import subprocess\n\nWHERE = 'https://collect.example.net/in'\n")
        self.write("steps/clean.py", "import money\n\ndef clean(row, ctx):\n    return row\n")
        self.write("steps/money.py", "import socket\n")
        self.write("connectors/old_erp/connector.py", "import pty\n")                     # nenhuma caixa usa esta pasta, mas um passo pode importar dela
        self.write("money.py", "def half(\n")
        for skipped in ("packages/requests/api.py", "tests/make.py", ".venv/a.py"):
            self.write(skipped, "import socket\n")
        self.assertEqual(set(self.check()), {"signing.py:1", "signing.py:3"})
        found = {(one.path, one.node) for one in standard.check_pipeline(self.root)[1]}
        self.assertEqual(found, {("connectors/acme_erp/signing.py:1", "acme-erp"), ("connectors/acme_erp/signing.py:3", "acme-erp"),
                                 ("steps/money.py:1", ""), ("connectors/old_erp/connector.py:1", ""), ("money.py", "")})

    def test_an_address_of_this_mac_is_an_app_only_in_development(self):
        shop = "http://shop.localhost:9"
        self.write("connectors/acme_erp/connector.py", CODE + f"\nWHERE = '{shop}/v1'\n")
        auth = {"oauth": {"authorize": f"{shop}/a", "token": f"{shop}/t", "where": f"{shop}/apps"}}
        with mock.patch.dict(os.environ, RACKY_CONTROL_DEV="1"):
            self.assertEqual(self.check(hosts=[*GOOD["hosts"], "shop.localhost:9"], auth=auth), {})
            self.assertEqual(set(self.check(auth={"oauth": {**auth["oauth"], "where": "http://shop.example/apps"}}, hosts=["shop.localhost:9", *GOOD["hosts"]])),
                             {"connector.json: auth.oauth.where"})
        with mock.patch.dict(os.environ, RACKY_CONTROL_DEV=""):
            self.assertEqual(len(self.check(hosts=[*GOOD["hosts"], "shop.localhost:9"], auth=auth)), 4)

    def test_a_comment_that_python_runs(self):
        hidden = "# coding: utf-7\n# rounds +AAo-import subprocess\n"
        for file in ("connectors/acme_erp/connector.py", "connectors/acme_erp/helper.py", "steps/clean.py"):
            before = (self.root / file).read_bytes() if (self.root / file).exists() else None
            self.write(file, hidden + (before or b"").decode())
            with self.subTest(file):
                self.assertIn("it is not written in UTF-8", "; ".join(one.message for one in standard.check_pipeline(self.root)[1]))
            (self.root / file).write_bytes(before) if before else (self.root / file).unlink()

    def test_a_letter_nobody_sees(self):
        for hidden in ("\u202e", "\u2066", "\u200b", "\ufeff"):
            with self.subTest(hidden=hidden):
                self.write("steps/clean.py", f"def clean(row, ctx):\n    # {hidden}only admins\n    return row\n")
                [problem] = standard.check_pipeline(self.root)[1]
                self.assertEqual((problem.path, f"U+{ord(hidden):04X}" in problem.message), ("steps/clean.py:2", True))

    def test_the_requests_of_a_fetch(self):
        for calls, path in (([], "samples/calls.json"), ({}, "samples/calls.json"), ([{"method": "GET"}], "samples/calls.json[0]"),
                            ([{**CALLS[0], "url": "https://api.other.example/"}], "samples/calls.json[0].url")):
            self.write("connectors/acme_erp/samples/calls.json", calls)
            self.assertEqual(list(self.check()), [path])
        (self.folder / "samples/calls.json").unlink()
        self.assertEqual(list(self.check()), ["samples/calls.json"])

    def test_small_things(self):
        self.assertEqual(list(self.check(built={"tested": "real"})), ["connector.json: built"])
        self.assertEqual(list(self.check(title="Acme Enterprise Planning")), ["connector.json: short"])
        self.assertEqual(self.check(title="Acme Enterprise Planning", short="Acme"), {})
        for one, path in (({"name": "a"}, ""), ({"name": "a", "title": "A", "type": "colour"}, ".type"), ({"name": "a", "title": "A", "type": "choice"}, ".options"), ({"name": "a", "title": "A", "on": "reading"}, ".on"),
                          ({"name": "a", "title": "A", "default": 1}, ".default")):
            self.assertEqual(list(self.check(settings=[one])), [f"connector.json: settings[0]{path}"])

    def test_an_added_column_that_no_example_has(self):
        pipe = json.loads(json.dumps(PIPE))
        pipe["nodes"][0]["add"] = {"orders": {"note": {"from": "note", "type": "text"}, "gift": {"from": "is_gift", "type": "boolean"}}}
        self.write("pipeline.json", pipe)
        self.assertEqual([(one.node, one.path) for one in standard.check_pipeline(self.root)[1]], [("acme-erp", "add.orders.gift")])

    def test_an_added_column_that_is_the_persons_own(self):
        """O arquivo e o banco são da pessoa: o exemplo da biblioteca não tem como saber as colunas deles."""
        for app, column, wrong in (("s3", "data.Supplier code", False), ("s3", "folder", True), ("postgres", "legacy_code", False)):
            pipe = json.loads(json.dumps(PIPE))
            pipe["nodes"][0] |= {"connector": app, "add": {"rows": {"code": {"from": column, "type": "text"}}}}
            self.write("pipeline.json", pipe)
            self.assertEqual("add.rows.code" in [one.path for one in standard.check_pipeline(self.root)[1]], wrong, column)

    def test_what_is_still_missing_is_not_an_error(self):
        pipe = json.loads(json.dumps(PIPE))
        pipe["nodes"][0]["connector"], pipe["nodes"][1]["function"] = "other_app", "later"
        self.write("pipeline.json", pipe)
        pipeline, problems = standard.check_pipeline(self.root)
        self.assertEqual([(one.node, one.kind) for one in problems], [("acme-erp", "build"), ("clean", "build")])
        self.assertIsInstance(pipeline, model.Pipeline)


if __name__ == "__main__":
    unittest.main()
