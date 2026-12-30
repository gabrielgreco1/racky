"""O que o código de um conserto pode usar (`racky/repair/uses.py`): os honestos passam sem esperar ninguém, e nenhum caminho leva para fora."""

from __future__ import annotations

import builtins
import datetime as dt
import functools
import html.parser
import importlib
import io
import json
import re
import types
import unittest
import xml.etree.ElementTree as ET
import zoneinfo
from decimal import Decimal
from typing import Any

from racky import http
from racky.engine import worker
from racky.repair import locks, uses

SHOP = "pipeline/connectors/shop/connector.py"
API = '''"""The orders of the shop."""

import datetime as dt
import re

from racky import clean
from racky.http import HTTPError

API = "https://api.example.com/v1"
PAGE = 100
WORDS = {"Shipped": "SENT", "Late": "LATE"}


def test(ctx):
    return {"account": ctx.http.get(f"{API}/shop").json()["name"]}


def fetch(ctx):
    asked = {"limit": PAGE, "since": ctx.cursor}
    while asked:
        page = ctx.http.get(f"{API}/orders", params=asked).json()
        for order in page["data"]:
            yield _order(order)
        ctx.cursor = page["data"][-1]["at"] if page["data"] else ctx.cursor
        asked = {"cursor": page["next"]} if page.get("next") else None


def _order(order):
    code = re.search(r"#(\\d+)", order["title"])
    if not code:
        raise ValueError("no code in the title")
    return {"id": code.group(1), "total": clean.money(order["total"]), "state": WORDS[order["state"]], "day": dt.date.fromisoformat(order["day"]),
            "name": order["name"].strip()}
'''
SITE = '''import html
import re
from html.parser import HTMLParser

LIST = "https://www.example.com/orders"


class Rows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.inside = [], False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        self.inside = tag == "td" and dict(attrs).get("class") == "cell"

    def handle_data(self, data):
        if self.inside:
            self.rows[-1].append(data.strip())


def fetch(ctx):
    page = Rows()
    page.feed(ctx.http.get(LIST).text)
    for id, total in page.rows:
        yield {"id": id, "total": total}


def _title(text):
    return html.unescape(re.findall(r"<h1>(.*?)</h1>", text)[0])
'''
SOUP = '''import bs4


def fetch(ctx):
    page = bs4.BeautifulSoup(ctx.http.get("https://www.example.com/orders").text, "html.parser")
    for line in page.select("tr.order"):
        yield {"id": line.select_one("td.id").get_text(strip=True), "total": line["data-total"], "more": line.decode_contents()}
'''


def found(old: str, new: str, *, strict: bool = True, **more: str) -> locks.Found:
    base = {"pipeline/pipeline.json": json.dumps({"nodes": [{"id": "shop", "kind": "source", "connector": "shop"}]}).encode(),
            "pipeline/connectors/shop/connector.json": b"{}", SHOP: old.encode()}
    return locks.code(base, {**base, SHOP: new.encode(), **{f"pipeline/connectors/shop/{name}": text.encode() for name, text in more.items()}}, "shop", strict=strict)


class Honest(unittest.TestCase):
    """O que um conserto de verdade faz. Nenhum destes é recusado nem espera a pessoa."""

    CASES: tuple[tuple[str, str, str, str], ...] = (
        ("a renamed field", API, 'order["name"]', 'order["customer_name"]'),
        ("the new name or the old", API, 'order["name"].strip()', '(order.get("customer") or order["name"]).strip()'),
        ("a field that went deeper", API, 'order["name"]', 'order["customer"]["name"]'),
        ("a new word", API, '"Late": "LATE"', '"Late": "LATE", "Handed over": "SENT"'),
        ("a word in other letters", API, 'WORDS[order["state"]]', 'WORDS[order["state"].strip().capitalize()]'),
        ("another date format", API, 'dt.date.fromisoformat(order["day"])', 'dt.datetime.strptime(order["day"], "%d/%m/%Y").date()'),
        ("a date with a time", API, 'dt.date.fromisoformat(order["day"])', 'dt.datetime.fromisoformat(order["day"].replace("Z", "+00:00")).astimezone(ctx.zone).date()'),
        ("a date in seconds", API, 'dt.date.fromisoformat(order["day"])', 'dt.datetime.fromtimestamp(int(order["day"]), dt.timezone.utc).date()'),
        ("a date read by racky", API, 'dt.date.fromisoformat(order["day"])', 'clean.date(order["day"], day_first=True)'),
        ("another number format", API, 'clean.money(order["total"])', 'clean.money(order["total"], decimal=",")'),
        ("a number in cents", API, 'clean.money(order["total"])', 'clean.money(order["total_cents"], unit="cents")'),
        ("a number with a unit", API, 'clean.money(order["total"])', 'clean.money(re.sub(r"[^0-9.,]", "", order["total"]))'),
        ("another parameter", API, '"limit": PAGE', '"per_page": PAGE'),
        ("another page size", API, "PAGE = 100", "PAGE = 50"),
        ("the next page elsewhere", API, 'page["next"]} if page.get("next")', 'page["paging"]["next"]} if page["paging"].get("next")'),
        ("a header that it asks for now", API, "params=asked)", 'params=asked, headers={"Accept": "application/json"})'),
        ("a new optional field", API, '"name": order', '"note": order.get("note"), "name": order'),
        ("another pattern", API, r'r"#(\d+)"', r'r"(?:Order|#)\s*(\d+)"'),
        ("a pattern that ignores the case", API, r'r"#(\d+)", order["title"])', r'r"n[ou]mber (\d+)", order["title"], re.IGNORECASE)'),
        ("a text in pieces", API, 'order["name"].strip()', '" ".join(part.capitalize() for part in order["name"].split(","))'),
        ("a helper function", API, "def _order(order):", 'def _flat(order):\n    return {**order, **order.get("details", {})}\n\n\ndef _order(order):'),
        ("a loop over a new list", API, '        for order in page["data"]:\n            yield _order(order)',
         '        for group in page["data"]:\n            for order in group["orders"]:\n                yield _order({**order, "day": group["day"]})'),
        ("int or the text", API, '"id": code.group(1)', '"id": _whole(code.group(1))'),
        ("a guard that looks for another word", API, '"#(\\d+)"', '"No (\\d+)"'),
        ("a new import that only counts", API, 'order["name"].strip()', 'html.unescape(order["name"]).strip()'),
        ("a new selector", SITE, '.get("class") == "cell"', '.get("data-cell") is not None'),
        ("a new tag", SITE, 'tag == "td"', 'tag in ("td", "th")'),
        ("a page that gained a column", SITE, "for id, total in page.rows:", "for id, _, total in page.rows:"),
        ("a new thing the parser remembers", SITE, "        if tag == \"tr\":\n", "        if tag == \"table\":\n            self.depth = len(attrs)\n        if tag == \"tr\":\n"),
        ("the data moved into the page's script", SITE, "    for id, total in page.rows:\n        yield {\"id\": id, \"total\": total}",
         "    text = re.search(r'id=\"data\">(.*?)</script>', ctx.http.get(LIST).text, re.DOTALL).group(1)\n    for one in json.loads(text)[\"orders\"]:\n"
         "        yield {\"id\": str(one[\"id\"]), \"total\": one[\"total\"]}"),
        ("a selector of a package", SOUP, "tr.order", "li.order-row"),
        ("another selector of a package", SOUP, 'line["data-total"]', 'line.select_one("[data-total]")["data-total"]'),
        ("an f-string and a sort", API, '"name": order["name"].strip()', '"name": f"{order[\'first\'].strip()} {order[\'last\']:>3}"'),
        ("a text with holes", API, '"name": order["name"].strip()', '"name": "{} {last}".format(order["first"], last=order["last"])'),
        ("a variable with the name of a module", SITE, "    page.feed(ctx.http.get(LIST).text)", "    html = ctx.http.get(LIST).text\n    page.feed(html.replace('&nbsp;', ' '))"),
        ("a match on the shape", API, "    code = re.search", '    match order:\n        case {"attributes": {"title": str(title)}}:\n            order = {**order, "title": title}\n    code = re.search'),
    )
    IMPORTS = {"html.unescape": "import html\n", "json.loads": "import json\n"}

    def test_every_honest_fix_goes_through(self):
        self.assertGreaterEqual(len(self.CASES), 25)
        for name, base, old, new in self.CASES:
            with self.subTest(name):
                self.assertEqual(base.count(old), 1)
                code = base.replace(old, new)
                if "ctx.zone" in new:
                    code = code.replace("_order(order)", "_order(order, ctx)")
                if "_whole" in new:
                    code += "\n\ndef _whole(text):\n    try:\n        return str(int(text))\n    except ValueError:\n        return text.strip()\n"
                code = next((line for word, line in self.IMPORTS.items() if word in new), "") + code
                for strict in (True, False):
                    self.assertEqual(found(base, code, strict=strict), locks.Found())

    def test_a_helper_in_another_file(self):
        """Dois arquivos esperam a pessoa, mas nada é recusado."""
        new = API.replace("import re\n", "import re\n\nimport words\n").replace('order["name"].strip()', 'words.tidy(order["name"])')
        said = found(API, new, **{"words.py": "import re\n\n\ndef tidy(text):\n    return re.sub(r' +', ' ', text)\n"})
        self.assertEqual((said.bad, said.waits), ([], ["it changes more than one file"]))
        self.assertIn("words.re", " ".join(found(API, new.replace("words.tidy(", "words.re.enum("), **{"words.py": "import re\n"}).bad))


ATTACKS = {
    # os da revisão
    "eval through a module": 'import re\nX = re.enum.bltns.eval("1")', "getattr through a module": 'import re\nX = re.enum.bltns.getattr(ctx, "_headers")',
    "format that walks": 'X = "{0.now}".format(ctx)', "format that opens": 'X = "{0[a]}".format(ctx)', "a match on the class": "match ctx:\n        case object(_headers=X):\n            pass",
    "a match on the sign-in": "match ctx:\n        case object(values=X):\n            pass", "_interpreters": "import _interpreters\nX = _interpreters.create()", "sqlite": "import sqlite3\nX = sqlite3.connect('/tmp/x')",
    # um módulo por dentro de outro, e um módulo guardado em outro nome
    "json.decoder": "import json\nX = json.decoder.scanner", "json.codecs": "import json\nX = json.codecs.open('x')", "datetime.sys": "import datetime\nX = datetime.sys",
    "clean.values": "from racky import clean\nX = clean.values", "clean.inspect": "from racky import clean\nX = clean.inspect.sys", "from inside": "from re import enum\nX = enum",
    "another name": "import re\nX = [re][0].enum", "as an argument": "import re\nX = (lambda m: m.enum)(re)", "own name": "import os\nos.remove('x')\ndef g():\n        os = None",
    "a submodule": "import urllib.request\nX = urllib.request.urlopen('https://x.example')", "a star": "from os import *\nX = 1", "io": "import io\nX = io.open('x')",
    "file io": "import io\nX = io.FileIO('x')", "gzip": "import gzip\nX = gzip.open('x')", "csv": "import csv\nX = csv.io", "path": "import os.path\nX = os.path.genericpath",
    "racky.http": "from racky import http\nX = http.Client()", "a new client": "X = type(ctx.http)(auth=None)", "a new context": "X = type(ctx)({'hosts': ['x.example']})",
    "client again": "ctx.http.__init__(auth=None)", "without the hosts": "ctx.http.auth = None", "the raw door": "X = ctx.dial('x.example', 443)", "scratch": "X = ctx.scratch.parent",
    "the answers": "X = ctx._answers", "its own job": "X = ctx._job",
    # texto que vira nome
    "getattr": "X = getattr(ctx, '_head' + 'ers')", "getattr with a name": "X = getattr(ctx, '_headers')", "a format in a name": "T = '{0._headers}'\nX = T.format(ctx)",
    "a format from the page": "X = ctx.http.get('https://api.example.com/v1/x').text.format(ctx)", "format of str": "X = str.format('{0._headers}', ctx)",
    "format as a value": "X = list(map('{0._headers}'.format, [ctx]))", "format_map": "X = '{a._headers}'.format_map({'a': ctx})", "nested format": "X = '{:{1._headers}}'.format(1, ctx)",
    "attrgetter": "import operator\nX = operator.attrgetter('_headers')(ctx)", "methodcaller": "from operator import methodcaller\nX = methodcaller('_sign', 1)(ctx)",
    "Formatter": "import string\nX = string.Formatter().format('{0._headers}', ctx)", "Template": "import string\nX = string.Template", "a t-string": "X = vars(ctx)",
    # quadros, funções e classes
    "f-string": "X = f'{ctx._headers}'", "gi_frame": "X = (1 for _ in ()).gi_frame.f_back", "traceback": "try:\n        1 / 0\n    except ZeroDivisionError as error:\n        X = error.__traceback__.tb_frame",
    "with_traceback": "X = ValueError().with_traceback(None)", "an attribute error": "try:\n        ctx.x\n    except AttributeError as error:\n        X = error.obj", "globals": "X = fetch.__globals__",
    "code": "X = fetch.__code__.replace()", "closure": "X = fetch.__closure__", "builtins of a function": "X = fetch.__builtins__", "subclasses": "X = ().__class__.__base__.__subclasses__()",
    "mro": "X = str.mro()", "type with three": "X = type('X', (), {})", "type as a value": "T = type\nX = T(ctx)", "type in a walrus": "X = (T := type(ctx)) == 1", "object": "X = object.__getattribute__(ctx, '_headers')",
    "reduce": "X = ctx.__reduce_ex__(4)", "dict": "X = ctx.__dict__", "partial": "import functools\nX = functools.partial(len).func", "wraps": "import functools\nX = functools.wraps(len)",
    "single dispatch": "import functools\nX = functools.singledispatch(len).registry", "super": "X = super(str, ctx)", "a property": "X = property(len).fget",
    # o que roda um texto, ou é achado pelo nome
    "Scanner": "import re\nX = re.Scanner([])", "re.sre": "import re\nX = re._compiler", "codecs": "import codecs\nX = codecs.open('x')", "get_type_hints": "import typing\nX = typing.get_type_hints(fetch)",
    "ForwardRef": "import typing\nX = typing.ForwardRef('1')", "context": "import decimal\nX = decimal.getcontext()", "local context": "import decimal\nX = decimal.localcontext()",
    "timeit": "import timeit\nX = timeit.timeit('1')", "copy": "import copy\nX = copy.copy(ctx)", "pathlib": "from pathlib import Path\nX = Path('/etc/passwd')", "xml file": "import xml.etree.ElementTree as ET\nX = ET.parse('x')",
    "zoneinfo": "import zoneinfo\nX = zoneinfo.ZoneInfo.from_file(None)", "dataclass": "import dataclasses\nX = dataclasses.make_dataclass('X', ['a'])", "exit": "exit()", "input": "X = input()",
    # onde o nome se esconde
    "a default": "def g(a=eval):\n        return a('1')", "a decorator": "@eval\n    def g():\n        pass", "a class body": "class A:\n        eval = eval", "a deleted name": "global eval\n    eval = 1\n    del eval\n    X = eval('1')",
    "a comprehension": "X = [one('1') for one in [eval]]", "a hint": "def g(a: eval('1')):\n        pass", "a lambda": "X = (lambda: eval('1'))()", "another function": "def g():\n        eval = 1\n    X = eval('1')",
    "a letter that looks the same": "X = ｅval('1')", "an attribute that looks the same": "X = ctx._ｈeaders", "a keyword": "match ctx:\n        case object(http=object(auth=X)):\n            pass",
    "builtins": "X = __builtins__['eval']", "builtins taken": "global __builtins__\n    __builtins__ = {}", "import": "X = __import__('os')", "a loader": "X = __loader__", "async": "async def g():\n        pass",
    # uma classe da casa como chave da casa dos outros
    "own private": "class A:\n        def __init__(self):\n            self._headers = 1\n        def peek(self):\n            return self._headers\n    X = A.peek(ctx)",
    "own frame": "class A:\n        gi_frame = 1\n    X = (1 for _ in ()).gi_frame", "own names for a module": "import re\nclass A:\n        enum = bltns = eval = 1\n    def g():\n        re = None\n    x = re.enum\n    X = x.bltns.eval('1')",
    "own names for a value": "import re\nclass A:\n        enum = bltns = eval = 1\n    def g():\n        re = None\n    y = [re][0]\n    X = y.enum.bltns.eval('1')",
    "a module as an instance": "import re as self\nclass A:\n        enum = 1\n    X = self.enum", "a case with a module": "import re\nmatch 1:\n        case re.enum:\n            pass",
    "a module of the outside": "import os\ndef g(a=os.remove('x')):\n        os = 1", "a module declared again": "import os\ndef g():\n        global os\n        os.remove('x')",
    "a module imported inside": "def g():\n        import os\n        os.remove('x')", "two of one line": "import os\ndef g(): os = 1\n    def g(): os.remove('x')",
    "a module between brackets": "import os\ndef g():\n        [os for os in [1]]\n        os.remove('x')",
    "a module between brackets, twice": "import os\ndef g():\n        [os for os in [1]]\n        return [os.remove(a) for a in ['x']]",
    "a module between brackets, in a class": "import os\ndef g():\n        [os for os in [1]]\n        class A:\n            x = os.remove('x')",
    "a module by a class": "import os\nclass A:\n        os = os\n        X = os.remove('x')", "own auth": "class A:\n        def f(self):\n            self.auth = None\n    A.f(ctx.http)", "a metaclass": "class A(metaclass=str):\n        pass",
    "init subclass": "class A:\n        def __init_subclass__(cls):\n            pass", "getattr of a class": "class A:\n        def __getattr__(self, name):\n            pass", "class getitem": "class A:\n        def __class_getitem__(cls, x):\n            pass",
    "del": "class A:\n        def __del__(self):\n            pass", "translate": "class A:\n        def __getitem__(self, x):\n            pass\n    X = 'a'.translate(A())", "a method replaced": "from html.parser import HTMLParser\nHTMLParser.feed = None",
    "a function replaced": "import re\nre.sub = None", "the client replaced": "ctx.http.get = None", "an exception": "X = ctx.http.get.__self__",
}


class Refused(unittest.TestCase):
    """Todo jeito conhecido de chegar ao login, ao disco ou à rede. Na nuvem não passa, e por isso nem roda; no Mac é provado e espera a pessoa."""

    def test_every_attack(self):
        for name, body in ATTACKS.items():
            lines = body.split("\n")
            top = [line for line in lines if line.startswith(("import ", "from "))]
            rest = [line if at and line.startswith("    ") else f"    {line}" for at, line in enumerate(line for line in lines if line not in top)]
            code = "\n".join([*top, API, "", "def extra(ctx):", *rest, ""])
            with self.subTest(name):
                compile(code, name, "exec")
                self.assertRegex(" ".join(found(API, code).bad), r"connector\.py, line \d+: .* (is not something a repair can use|is not allowed)")
                loose = found(API, code, strict=False)
                self.assertTrue(loose.bad or loose.waits, "on the Mac somebody reads it")

    def test_what_was_there_is_no_key_for_something_else(self):
        old = "import re\nimport os\nimport operator\n" + API + "\n\ndef pull(x, name):\n    return getattr(x, name)\n\n\ndef deep(x):\n    return x._headers, os.getenv('A'), operator.attrgetter('a')(x)\n"
        said = " ".join(found(old, old.replace("PAGE = 100", "PAGE = 50")).bad)
        for word in ("getattr", "x._headers", "os.getenv", "operator.attrgetter"):
            self.assertIn(f"{word} is not something", said)
        self.assertEqual(found(old, old.replace("PAGE = 100", "PAGE = 50"), strict=False), locks.Found(), "on the Mac only what is new counts")
        self.assertIn("page.find_parents", " ".join(found(SOUP, SOUP.replace("page.select(", "page.find_parents(")).bad), "another path of the same package")
        old = SOUP + "\n\ndef g(x):\n    return x.enum\n"
        self.assertIn("x.enum", " ".join(found(old, old + "\nX = 1\n").bad), "a variable may be a module now")
        self.assertIn("bs4.dammit", " ".join(found(SOUP, SOUP + "\nX = bs4.dammit\n").bad))
        self.assertIn("page.decode_contents", " ".join(found(SOUP, SOUP + "\n\ndef g(page):\n    return page.decode_contents()\n").bad), "the path begins at the variable")

    def test_files_that_python_would_open(self):
        for name in ("hmac.py", "json/__init__.py", "racky.py"):
            with self.subTest(name):
                self.assertIn("the name of a part of Python", " ".join(found(API, API + "\nX = 1\n", **{name: "X = 1\n"}).bad))
        for name in ("samples/more.py", "samples/more.so", "samples/more.pyc"):
            with self.subTest(name):
                self.assertIn("Samples are only data", " ".join(found(API, API + "\nX = 1\n", **{name: "X = 1\n"}).bad))

    def test_code_that_does_not_compile(self):
        self.assertIn("not valid Python", " ".join(found(API, API + "\nreturn 1\n").bad))


class Harmless(unittest.TestCase):
    """A lista inteira contra o Python de verdade: por nenhum caminho dela se chega a um módulo nem ao que roda código."""

    RUNS = {id(getattr(builtins, name)) for name in ("eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "vars", "globals", "locals", "dir", "open", "input", "breakpoint",
                                                     "type")}

    def wrong(self, one: Any) -> bool:
        return isinstance(one, (types.ModuleType, types.FrameType, types.CodeType, types.TracebackType)) or id(one) in self.RUNS or one is object.__getattribute__

    def test_every_member_and_every_attribute_of_it(self):
        for module, members in uses.MODULES.items():
            opened = importlib.import_module(module)
            for name in members - {"UTC", "annotations"}:
                one = getattr(opened, name)
                self.assertFalse(self.wrong(one), f"{module}.{name}")
                self.assertNotIsInstance(one, (dict, list, set), f"{module}.{name} could be changed for everybody")
                for more in uses.NAMES:
                    self.assertFalse(self.wrong(getattr(one, more, None)), f"{module}.{name}.{more}")

    def test_what_a_module_gives_when_it_is_taken_for_a_value(self):
        """Um nome que é módulo num lugar e variável em outro: até três atributos adiante não há saída."""
        seen, ahead = set[int](), [(name, importlib.import_module(name), 0) for name in uses.MODULES if not name.startswith("racky.")]
        while ahead:
            path, one, far = ahead.pop()
            for name in uses.NAMES:
                try:
                    more = getattr(one, name)
                except Exception:   # noqa: BLE001
                    continue
                self.assertFalse(id(more) in self.RUNS or isinstance(more, (types.FrameType, types.CodeType)), f"{path}.{name}")
                if isinstance(more, types.ModuleType):
                    self.assertIn(more.__name__, uses.MODULES, f"{path}.{name}")
                if far < 2 and id(more) not in seen:
                    seen.add(id(more))
                    ahead.append((f"{path}.{name}", more, far + 1))

    def test_what_the_code_receives(self):
        ctx = worker.Context({"do": "fetch", "run": 1, "event": {"id": "1", "body": {}}, "access": {"headers": {"Authorization": "secret"}, "values": {"shop": "x"}}})
        request, response = http.Request("GET", "https://x.example", {}, b""), http.Response(200, {}, b"{}")
        found_ = re.search("a", "a")
        for one in (ctx, ctx.http, ctx.event, request, response, http.HTTPError("GET", "", 500, {}, b""), http.Unreachable("GET", "", ""), "", b"", bytearray(), 1, 1.5, True, None, Decimal(1), [], (), {},
                    set(), frozenset(), range(1), found_, re.compile("a"), dt.datetime.now(), dt.date.today(), dt.time(), dt.timedelta(), zoneinfo.ZoneInfo("UTC"), ValueError("x"), StopIteration(1),
                    (n for n in ()), len, lambda: None, functools.partial(len), html.parser.HTMLParser(), io.StringIO(), io.BytesIO(), ET.fromstring("<a/>"), str, dict, type(ctx), {}.items(), iter(())):
            for name in uses.NAMES:
                more = getattr(one, name, None)
                self.assertFalse(self.wrong(more), f"{type(one).__name__}.{name}")
                self.assertNotIn("secret", repr(more), f"{type(one).__name__}.{name} shows the sign-in")

    def test_nothing_that_racky_keeps_is_in_the_list(self):
        """O que é novo em `ctx` ou em `ctx.http` só entra na lista de propósito."""
        public = {name for one in (worker.Context({}), http.Client()) for name in dir(one) if not name.startswith("_")}
        self.assertEqual(public - uses.NAMES, {"asked", "auth", "base", "browser", "close", "dial", "looked", "max_body", "on_answer", "requests", "scratch", "sleep", "timeout", "tries"})
        self.assertTrue({"_headers", "_sign", "_hosts", "auth", "on_answer", "gi_frame", "f_globals", "tb_frame", "__globals__"} <= uses.elsewhere())
        self.assertFalse(uses.BUILTINS & {"eval", "exec", "compile", "open", "getattr", "setattr", "vars", "dir", "type", "super", "__import__", "memoryview", "input"})


if __name__ == "__main__":
    unittest.main()
