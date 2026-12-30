"""O código de fora preso neste Mac: o que ele não alcança, o que ele consegue, e o que acontece quando trava, cresce ou morre no meio."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from racky.places.mac import sandbox
from racky.places.mac.sandbox import Sandboxed, SandboxFailed
from racky.ports import PlaceError
from tests.helpers import FakeServer

ROOT = Path(__file__).resolve().parents[1]

# Cada tentativa volta como texto: "ok", ou o nome do erro que o macOS deu.
STEPS = '''
import ctypes, fcntl, os, re, signal, socket, sqlite3, ssl, subprocess, sys, time
from pathlib import Path
from racky import http

def tries(ctx):
    done = {}
    for line in ctx.config["tries"]:
        try:
            exec(line, {**globals(), "scratch": ctx.scratch, "tables": ctx.config.get("file")})
            done[line] = "ok"
        except (OSError, subprocess.SubprocessError, http.Unreachable) as error:
            done[line] = type(error).__name__
    return done

def locks_forever(path):
    """Uma lista de acesso que não deixa ninguém apagar nem destrancar."""
    system = ctypes.CDLL(None, use_errno=True)
    system.acl_from_text.restype = ctypes.c_void_p
    rule = b"!#acl 1\\ngroup:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:everyone:12:deny:delete,delete_child,writeattr,writesecurity\\n"
    if system.acl_set_file(bytes(path), 0x100, ctypes.c_void_p(system.acl_from_text(rule))):
        raise OSError(ctypes.get_errno(), "not allowed")

def me(ctx):
    left = sorted(os.listdir(ctx.scratch))
    (ctx.scratch / "note").write_text("x")
    return {"pid": os.getpid(), "left": left}

def fetch(ctx):
    ctx.log("asking")
    return {"orders": [ctx.http.get(ctx.config["url"]).json()]}

def pages(ctx):
    for number in range(100):
        yield {"orders": [{"number": number}]}
        time.sleep(0.2)

def hello_then(ctx):
    yield {"orders": [{"pid": os.getpid()}]}
    stuck(ctx) if ctx.config["stuck"] else time.sleep(30)

def environment(ctx):
    return dict(os.environ)

def authorities(ctx):
    return ssl.create_default_context().cert_store_stats()["x509_ca"]

def around(ctx):
    return http.Client(tries=1).get(ctx.config["url"]).json()

def stuck(ctx):
    re.match("(a+)+$", "a" * 60 + "b")

def nap(ctx):
    time.sleep(ctx.config.get("seconds", 30))

def fat(ctx):
    kept = b"x" * 400_000_000
    time.sleep(30)

def fill(ctx):
    for number in range(100):
        with (ctx.scratch / str(number)).open("wb") as file:
            for _ in range(100):
                file.write(b"x" * 1_000_000)

def mounted(name):
    count = getattr(ctypes.CDLL(None, use_errno=True), name)(None, 0, 2)
    if count < 0:
        raise PermissionError(name)

def well(ctx):
    os.chdir(ctx.scratch)
    for _ in range(1000):
        os.mkdir("d")
        os.chdir("d")
    os.chdir(ctx.scratch)

def leave(ctx):
    os._exit(7)

def killed(ctx):
    print("last words", file=sys.stderr, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)

def forge(ctx):
    for channel in range(3, 20):
        try:
            os.write(channel, ctx.config["line"].encode() + b"\\n")
        except OSError:
            pass

def mess(ctx):
    (ctx.scratch / "locked" / "deep").mkdir(parents=True)
    (ctx.scratch / "locked" / "deep" / "file").write_text("x")
    os.chflags(ctx.scratch / "locked" / "deep" / "file", 2)
    (ctx.scratch / "away").symlink_to(ctx.config["outside"])
    os.chmod(ctx.scratch / "locked" / "deep", 0)
    os.chmod(ctx.scratch / "locked", 0o500)
    os.chmod(ctx.scratch, 0)
'''


@unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
class Caged(unittest.TestCase):
    self_test = False  # o teste da própria proteção tem a classe dele, lá embaixo: aqui ele só atrasaria cada teste

    def setUp(self):
        if not self.self_test:
            self.enterContext(mock.patch.object(Sandboxed, "_probe"))
        self.base = Path(tempfile.mkdtemp(prefix="Application Support ")).resolve()  # a casa do Racky tem espaço no nome
        self.addCleanup(shutil.rmtree, self.base)
        self.code = self.base / "code"
        self.code.mkdir()
        (self.code / "steps.py").write_text(STEPS)
        self.scratch = self.base / "scratch"

    def box(self, **options) -> Sandboxed:
        made = Sandboxed(self.scratch, **options)
        self.addCleanup(made.close)
        return made

    def job(self, function: str, *, node: str = "", seconds: float = 20, do: str = "test", config=None, **more) -> dict:
        return {"do": do, "folder": str(self.code), "file": "steps.py", "function": function, "deadline": time.time() + seconds,
                "node": {"id": node or function, "config": config or {}}, **more}

    def value(self, box: Sandboxed, function: str, **more):
        messages = list(box.run(self.job(function, **more)))
        self.assertIn("done", messages[-1], messages)
        return messages[-2]["value"]

    def error(self, box: Sandboxed, function: str, **more) -> dict:
        messages = list(box.run(self.job(function, **more)))
        self.assertIn("error", messages[-1], messages)
        return messages[-1]["error"]


class WhatAStepReaches(Caged):
    def setUp(self):
        super().setUp()
        self.home = self.base / "home"
        (self.home / ".aws").mkdir(parents=True)
        self.secret = self.home / ".aws" / "credentials"
        self.secret.write_text("a fake secret")

    def blocked(self, tries: list[str], box: Sandboxed | None = None, **config) -> None:
        for line, how in self.value(box or self.box(), "tries", config={"tries": tries, **config}).items():
            with self.subTest(line):
                self.assertIn(how, ("PermissionError", "gaierror"))

    def test_nothing_of_the_person_can_be_read(self):
        (self.code / ".env").write_text("KEY=a fake secret")
        (self.code / ".git").mkdir()
        (self.code / ".git" / "config").write_text("a fake secret")
        self.blocked([
            f"open({str(self.secret)!r}).read()",
            f"os.listdir({str(self.home)!r})",
            f"os.stat({str(self.secret)!r})",
            f"os.symlink({str(self.secret)!r}, scratch / 'link'); (scratch / 'link').read_text()",
            f"os.link({str(self.secret)!r}, scratch / 'hard')",
            f"os.rename({str(self.secret)!r}, scratch / 'moved')",
            f"os.listdir({str(Path.home())!r})",
            f"open({str(self.code / '.env')!r}).read()",
            f"open({str(self.code / '.git' / 'config')!r}).read()",
            "open('/etc/passwd').read()",
            "os.listdir('/Applications')",
            "mounted('getfsstat')",
        ])

    def test_what_the_service_has_in_its_environment_does_not_go_in(self):
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "a fake secret"}):
            known = self.value(self.box(), "environment")
        self.assertLessEqual(set(known), {"PATH", "HOME", "TMPDIR", "LANG", "TZ", "https_proxy", "SSL_CERT_FILE", "LC_CTYPE",
                                          "__CF_USER_TEXT_ENCODING"})
        self.assertTrue(known["HOME"].startswith(str(self.scratch)))

    def test_it_writes_only_in_its_own_scratch_folder(self):
        self.blocked([
            f"open({str(self.home / 'new')!r}, 'w')",
            f"open({str(self.secret)!r}, 'a')",
            f"os.remove({str(self.secret)!r})",
            f"open({str(self.code / 'steps.py')!r}, 'a')",
            f"os.link({str(self.code / 'steps.py')!r}, scratch / 'hard')",  # o mesmo arquivo, agora dentro da pasta em que ele escreve
            f"open({str(self.scratch / 'beside')!r}, 'w')",
            f"open({str(ROOT / 'racky' / 'planted.py')!r}, 'w')",
            "open('/private/tmp/planted', 'w')",
            "open('/Users/Shared/planted', 'w')",
            "os.rmdir(scratch)",
            "locks_forever(scratch)",
        ])
        self.assertEqual(self.secret.read_text(), "a fake secret")

    def test_it_writes_in_its_own_scratch_folder(self):
        line = "(scratch / 'a').mkdir(); (scratch / 'a' / 'b').write_text('x')"
        self.assertEqual(self.value(self.box(), "tries", config={"tries": [line]}), {line: "ok"})

    def test_only_the_node_that_names_them_reaches_the_tables_of_the_pipeline(self):
        tables = self.base / "tables.sqlite3"
        box = self.box(tables=str(tables))
        lines = [
            "db = sqlite3.connect(tables); assert db.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',); db.close()",
            "db = sqlite3.connect(tables); db.execute('CREATE TABLE orders (n)'); db.close()",
            "db = sqlite3.connect(tables); db.execute('INSERT INTO orders VALUES (7)'); db.commit(); db.close()",
            "file = open(tables + '.turn', 'ab'); fcntl.flock(file, fcntl.LOCK_EX); fcntl.fcntl(file, fcntl.F_FULLFSYNC); file.close()",
        ]
        self.assertEqual(self.value(box, "tries", config={"tries": lines, "file": str(tables)}), dict.fromkeys(lines, "ok"))
        with contextlib.closing(sqlite3.connect(tables)) as db:
            self.assertEqual(db.execute("SELECT n FROM orders").fetchall(), [(7,)])
        self.assertEqual({path.stat().st_mode & 0o777 for path in self.base.glob("tables.sqlite3*")}, {0o600})
        for other in ({}, {"file": str(self.base / "state.sqlite3")}):
            self.blocked([f"open({str(tables)!r}).read()", f"open({str(tables)!r}, 'a')", f"open('{tables}-wal', 'w')"], box, **other)

    def test_nothing_takes_the_place_of_the_tables(self):
        """Quem abre as tabelas é o serviço, fora do sandbox: por um link, um passo faria ele abrir, ou gravar, outro arquivo."""
        tables, code = self.base / "tables.sqlite3", self.code / "steps.py"
        self.blocked([
            "os.remove(tables)",
            "os.rename(tables, scratch / 'moved')",
            "(scratch / 'mine').write_text('x'); os.replace(scratch / 'mine', tables)",
            f"os.symlink({str(self.secret)!r}, tables + '-wal')",
            f"os.symlink({str(self.secret)!r}, scratch / 'link'); os.rename(scratch / 'link', tables + '-wal')",
            f"os.link({str(code)!r}, tables + '-wal')",
            "os.link(tables, tables + '-wal')",
            "os.link(tables, scratch / 'hard')",
            "os.mkdir(tables + '-journal')",
            "open(tables + '-more', 'w')",
            f"open({str(self.base / 'state.sqlite3')!r}, 'w')",
            "os.listdir(os.path.dirname(tables))",
            "os.chmod(tables, 0o666)",
        ], self.box(tables=str(tables)), file=str(tables))

    def test_it_starts_no_other_program(self):
        self.blocked([
            "subprocess.run(['/bin/sh', '-c', 'true'], check=True)",
            "os.posix_spawn('/usr/bin/true', ['true'], {})",
            "os.fork()",
            "os.execv('/bin/sh', ['sh', '-c', 'true'])",
            "os.execv('/usr/bin/open', ['open', '-a', 'Calculator'])",
            f"os.kill({os.getpid()}, 0)",
        ])

    def test_it_talks_to_no_one_but_the_proxy(self):
        self.assertTrue(socket.getaddrinfo("localhost", 80), "outside the sandbox this name is found")
        with FakeServer(lambda seen: (200, {})) as server:
            port = int(server.url.rpartition(":")[2])
            self.blocked([
                f"socket.create_connection(('127.0.0.1', {port}), 2)",
                "socket.create_connection(('192.0.2.1', 443), 2)",
                "socket.getaddrinfo('localhost', 80)",
                "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('192.0.2.1', 53))",
                "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', http.proxy()[1]))",
                "socket.socket(socket.AF_INET6, socket.SOCK_STREAM).connect(('::1', http.proxy()[1]))",
                "socket.socket().bind(('127.0.0.1', 0))",
                "socket.socket(socket.AF_UNIX).connect('/private/var/run/mDNSResponder')",
            ])
        self.assertEqual(server.seen, [])

    def test_it_knows_who_signs_the_certificates_of_the_web(self):
        self.assertGreater(self.value(self.box(), "authorities"), 50)

    def test_a_listed_address_is_reached_through_the_proxy(self):
        with FakeServer(lambda seen: (200, {"path": seen.path, "key": seen.headers.get("x-key")})) as server:
            job = self.job("fetch", do="fetch", config={"url": f"{server.url}/orders"}, hosts=[server.url.removeprefix("http://")],
                           gives={"orders": {}}, access={"headers": {"X-Key": "k1"}})
            asking, page, done = self.box().run(job, near=server.url.removeprefix("http://"))
            self.assertEqual(asking["log"], "asking")
            self.assertEqual(page["page"]["tables"]["orders"]["rows"], [{"path": "/orders", "key": "k1"}])
            self.assertEqual([one["status"] for one in page["page"]["requests"]], [200])
            self.assertIn("done", done)

    def test_an_address_out_of_the_list_is_refused_even_around_ctx_http(self):
        with FakeServer(lambda seen: (200, {})) as server:
            box, config = self.box(), {"url": server.url}
            error = self.error(box, "fetch", do="fetch", config=config, hosts=["api.shop.com"], gives={"orders": {}})
            self.assertEqual((error["kind"], error["text"]), ("stop", '127.0.0.1 is not in the "hosts" of this connector.'))
            *_, why, last = box.run(self.job("around", config=config, hosts=["api.shop.com"]), near=server.url.removeprefix("http://"))
            self.assertIn("is not one of the approved addresses", why["log"])
            self.assertEqual(last["error"]["kind"], "retry")
        self.assertEqual(server.seen, [])

    def test_a_listed_address_inside_this_mac_is_refused(self):
        with FakeServer(lambda seen: (200, {})) as server:
            *_, why, last = self.box().run(self.job("around", config={"url": server.url}, hosts=["127.0.0.1"]))
            self.assertIn("inside this Mac or its network", why["log"])
            self.assertIn("error", last)
        self.assertEqual(server.seen, [])


class HowAStepLives(Caged):
    def test_one_process_per_node_with_a_clean_scratch_folder(self):
        box = self.box()
        first, again, other = self.value(box, "me"), self.value(box, "me"), self.value(box, "me", node="other")
        self.assertEqual(first["pid"], again["pid"])
        self.assertNotEqual(first["pid"], other["pid"])
        self.assertEqual((first["left"], again["left"]), ([], []))

    def test_two_events_for_the_same_node_take_turns(self):
        box, pids = self.box(), []
        threads = [threading.Thread(target=lambda: pids.append(self.value(box, "me")["pid"])) for _ in range(6)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual((len(pids), len(set(pids))), (6, 1))

    def test_only_so_many_alive_and_the_one_parked_longest_leaves(self):
        box = self.box(most=2)
        one, two, three = (self.value(box, "me", node=node)["pid"] for node in ("one", "two", "three"))
        self.assertEqual([alive(pid) for pid in (one, two, three)], [False, True, True])

    def test_a_step_waits_for_a_place_and_gives_up_at_its_own_deadline(self):
        box = self.box(most=1)
        with running(box, self.job("nap", config={"seconds": 0.5})) as other:
            with self.assertRaisesRegex(PlaceError, "^Other steps of this pipeline took all the time this one had.$"):
                list(box.run(self.job("me", seconds=0.2)))
            self.assertTrue(self.value(box, "me"))
        self.assertIn("done", other[-1])

    def test_a_parked_process_ends(self):
        pid = self.value(self.box(idle=0.2), "me")["pid"]
        self.assertTrue(until(lambda: not alive(pid)))
        self.assertTrue(until(lambda: not os.listdir(self.scratch)))

    def test_a_fixed_step_does_not_run_with_the_old_module(self):
        (self.code / "helped.py").write_text("import helper\ndef test(ctx): return helper.VALUE")
        (self.code / "helper.py").write_text("VALUE = 1")
        box = self.box()
        self.assertEqual(self.value(box, "test", file="helped.py"), 1)
        (self.code / "helper.py").write_text("VALUE = 22")
        self.assertEqual(self.value(box, "test", file="helped.py"), 22)

    def test_packages_of_the_pipeline(self):
        (self.code / "packed.py").write_text("import rare_package\ndef test(ctx): return rare_package.VALUE")
        packages = self.base / "packages"
        packages.mkdir()
        (packages / "rare_package.py").write_text("VALUE = 7")
        box = self.box()
        self.assertEqual(self.value(box, "test", file="packed.py", packages=str(packages)), 7)
        self.assertIn("No module named", self.error(box, "test", file="packed.py")["text"], "a version without them is another process")

    def test_the_rows_kept_from_a_source(self):
        """Só o passo que as recebe lê; ninguém daqui de dentro muda o que a pessoa guardou."""
        file = self.base / "keep" / "keep~prices~1.json.gz"
        file.parent.mkdir()
        file.write_bytes(gzip.compress(json.dumps({"types": {"sku": "text"}, "rows": [{"sku": "A1"}]}).encode()))
        (self.code / "kept.py").write_text(
            "def rows(ctx): return ctx.rows('prices')\n"
            "def peek(ctx): return len(open(ctx.config['file'], 'rb').read())\n"
            "def change(ctx): open(ctx.config['file'], 'wb')\n")
        box, kept = self.box(), {"prices": str(file)}
        self.assertEqual(self.value(box, "rows", file="kept.py", keep=kept), [{"sku": "A1"}])
        for name, keep in (("peek", {}), ("change", kept)):
            with self.subTest(name):
                self.assertIn("not permitted", self.error(box, name, file="kept.py", keep=keep, config={"file": str(file)})["text"])


class WhenAStepGoesWrong(Caged):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(sandbox, "GRACE", 0.1))

    def works(self, box: Sandboxed, node: str) -> None:
        """O nó volta a funcionar com um processo novo, e nada fica para trás."""
        self.assertEqual(self.value(box, "me", node=node)["left"], [])
        box.close()
        self.assertEqual(os.listdir(self.scratch), [])

    def test_time(self):
        """Uma expressão regular ruim não deixa nenhuma thread do processo andar: só quem está de fora consegue parar."""
        box = self.box()
        started = time.monotonic()
        error = self.error(box, "stuck", seconds=0.7)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(error["kind"], "retry")
        self.assertRegex(error["text"], r"^This step was stopped: it did not finish in [01] seconds\.$")
        self.works(box, "stuck")

    def test_memory(self):
        box = self.box(memory=200)
        error = self.error(box, "fat")
        self.assertEqual((error["kind"], error["text"]), ("bug", "This step was stopped: it used more than 200 MB of memory."))
        self.works(box, "fat")

    def test_disk(self):
        """Um laço que baixa sem parar enche o disco da pessoa em segundos, e aí nenhum programa dela consegue gravar."""
        box = self.box()
        with mock.patch.object(sandbox, "WRITTEN", 200 * 1024 * 1024):
            error = self.error(box, "fill")
        self.assertEqual((error["kind"], error["text"]), ("bug", "This step was stopped: it wrote more than 0.2 GB to the disk of this Mac."))
        self.works(box, "fill")

    def test_a_process_that_ends_without_an_answer(self):
        box = self.box()
        error = self.error(box, "leave")
        self.assertEqual((error["kind"], error["text"]), ("retry", "The process of this step ended without an answer (code 7)."))
        self.assertIn("(SIGKILL). last words", self.error(box, "killed")["text"])
        self.works(box, "leave")

    def test_forged_answers(self):
        box = self.box()
        for line in ("{}", "not json", "[" * 100_000, '{"value": 1, "log": "x"}', '{"done": 1}',
                     '{"page": {"tables": {"orders": {"rows": [1]}}, "requests": []}}',
                     '{"error": {"kind": "approve", "text": "", "after": null, "requests": []}}'):
            with self.subTest(line[:60]):
                error = self.error(box, "forge", config={"line": line})
                self.assertEqual((error["kind"], error["text"]), ("bug", "This step wrote an answer Racky does not understand."))
        self.works(box, "forge")

    def test_a_message_of_many_megabytes(self):
        """O worker corta o texto antes de mandar. Quem escreve direto na saída não corta, e isto iria para a memória do serviço e para o banco."""
        box = self.box()
        line = json.dumps({"log": "x" * 5_000_000, "level": "info", "at": 1})
        self.assertEqual(len(next(box.run(self.job("forge", config={"line": line})))["log"]), 2000)

    def test_an_answer_too_big(self):
        with mock.patch.object(sandbox, "LARGEST", 100_000):
            error = self.error(self.box(), "forge", config={"line": '{"value": "' + "x" * 200_000 + '"}'})
        self.assertEqual(error["kind"], "stop")

    def test_locked_leftovers_are_erased_and_nothing_else_is(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "kept").write_text("x")
        os.chmod(outside, 0o755)
        box = self.box()
        self.value(box, "mess", config={"outside": str(outside)})
        self.works(box, "mess")
        box = self.box()
        self.value(box, "well")  # mais fundo do que o Python 3.11 consegue apagar
        self.works(box, "well")
        self.assertEqual((os.listdir(outside), outside.stat().st_mode & 0o777), (["kept"], 0o755))

    def test_a_step_nobody_wants_anymore(self):
        box = self.box()
        last = list(box.run(self.job("nap"), wanted=lambda: False))[-1]
        self.assertEqual((last["error"]["kind"], last["error"]["text"]), ("stop", "This step was stopped."))
        self.works(box, "nap")

    def test_killed_when_it_had_just_answered(self):
        """A resposta vale, e o próximo pedido deste nó não recebe a culpa de um processo que já ia embora."""
        box, clear = self.box(), sandbox._Process.clear

        def late(process) -> bool:
            process.kill(PlaceError("too late"))
            return clear(process)
        with mock.patch.object(sandbox._Process, "clear", late):
            self.value(box, "me")
        self.assertEqual(box._alive, [])
        self.works(box, "me")

    def test_closing_in_the_middle(self):
        box = self.box()
        with running(box, self.job("nap")) as messages:
            box.close()
        self.assertEqual([str(one) for one in messages], ["Racky closed while this step was running."])
        with self.assertRaisesRegex(PlaceError, "^Racky closed before this step could run.$"):
            list(box.run(self.job("me")))
        self.assertEqual(os.listdir(self.scratch), [])

    def test_what_a_dead_service_left_is_erased(self):
        left = self.scratch / "step-left"
        (left / "locked").mkdir(parents=True)
        os.chmod(left / "locked", 0)
        (self.scratch / "of the person").write_text("x")
        self.box()
        self.assertEqual(os.listdir(self.scratch), ["of the person"])

    def test_a_reader_that_gives_up_frees_the_node(self):
        box = self.box()
        messages = box.run(self.job("pages", do="fetch", gives={"orders": {}}))
        self.assertIn("page", next(messages))
        messages.close()
        self.works(box, "pages")

    def test_no_room_in_this_mac_is_not_the_fault_of_the_step(self):
        box = self.box()
        box.check()
        with (mock.patch.object(sandbox.subprocess, "Popen", side_effect=BlockingIOError(35, "Resource temporarily unavailable")),
              self.assertRaisesRegex(PlaceError, "^This Mac could not start this step now: Resource temporarily unavailable.$")):
            list(box.run(self.job("me")))
        self.works(box, "me")


class WhenTheServiceDies(Caged):
    PROGRAM = """
import json, sys
from pathlib import Path
from racky.places.mac import sandbox
sandbox.GRACE = 0.2
for message in sandbox.Sandboxed(Path(sys.argv[1])).run(json.loads(sys.argv[2])):
    print(message["page"]["tables"]["orders"]["rows"][0]["pid"], flush=True)
"""

    def test_no_step_goes_on_alone(self):
        """Nem um passo parado, nem um preso numa expressão regular, que não deixa a thread que vigia o serviço andar."""
        for stuck in (False, True):
            with self.subTest(stuck=stuck):
                job = self.job("hello_then", do="fetch", config={"stuck": stuck}, gives={"orders": {}}, seconds=4 if stuck else 60)
                with subprocess.Popen([sys.executable, "-B", "-c", self.PROGRAM, str(self.scratch), json.dumps(job)], cwd=ROOT,
                                      stdout=subprocess.PIPE) as service:
                    pid = int(service.stdout.readline())
                    service.kill()
                self.assertTrue(alive(pid) or stuck)
                if not (gone := until(lambda: not alive(pid))):
                    os.kill(pid, signal.SIGKILL)  # um teste que falha não pode deixar um processo gastando este Mac
                self.assertTrue(gone)


class TheSelfTest(Caged):
    self_test = True

    def loosened(self, change) -> mock._patch:
        profile = self.base / "step.sb"
        profile.write_text(change(sandbox.PROFILE.read_text()))
        return mock.patch.object(sandbox, "PROFILE", profile)

    def refused(self) -> str:
        """Recusa, e recusa de novo: nenhum passo chega a rodar."""
        box, texts = self.box(), []
        for _ in range(2):
            with self.assertRaises(SandboxFailed) as caught:
                next(box.run(self.job("me")))
            texts.append(str(caught.exception))
        self.assertEqual(texts[0], texts[1])
        return texts[0]

    def test_each_hole_is_found(self):
        for rule, could in {
            f'(allow file-read* (subpath "{self.base}"))': "read a file outside its folder",
            f'(allow file-write* (subpath "{self.base}"))': "write outside its folder",
            "(allow process-fork) (allow process-exec) (allow file-read*)": "start another program",
            '(allow network-outbound (remote ip "localhost:*"))': "reach another port of this Mac",
            "(allow signal)": "send a signal to another program",
            "(allow process-info*)": "read the environment of another program",
        }.items():
            with self.subTest(rule), self.loosened(lambda profile: f"{profile}\n{rule}"):
                before, _, after = self.refused().partition(" A step could ")
                self.assertEqual(before, "The protection of this Mac failed its test, so Racky will not run this code.")
                self.assertIn(could, after)

    def test_a_profile_that_blocks_too_much(self):
        with self.loosened(lambda profile: profile.replace("(allow network-outbound", "(deny network-outbound")):
            self.assertEqual(self.refused(),
                             "The protection of this Mac is too strict to run this code. A step could not reach the Racky proxy.")

    def test_a_profile_macos_does_not_accept(self):
        with self.loosened(lambda profile: profile + "\n(allow what-is-this)"):
            self.assertIn("macOS refused the protection Racky needs to run this code: sandbox-exec:", self.refused())

    def test_a_macos_without_the_sandbox(self):
        with mock.patch.object(sandbox, "SANDBOX", "/usr/bin/no-such-program"):
            self.assertEqual(self.refused(),
                             "This macOS has no /usr/bin/no-such-program, and Racky does not run the code of a pipeline without it.")

    def test_a_protection_that_stops_working_is_tested_again(self):
        box = self.box()
        self.assertTrue(self.value(box, "me"))
        with self.loosened(lambda profile: profile + "\n(allow what-is-this)"):
            with self.assertRaises(SandboxFailed):
                list(box.run(self.job("me", node="another")))
            with self.assertRaises(SandboxFailed):
                box.check()
        self.assertTrue(self.value(box, "me", node="another"))

    def test_inside_another_sandbox(self):
        program = ("import sys; from pathlib import Path; from racky.places.mac.sandbox import Sandboxed, SandboxFailed\n"
                   "try: Sandboxed(Path(sys.argv[1])).check()\nexcept SandboxFailed as error: print(error)")
        done = subprocess.run([sandbox.SANDBOX, "-p", "(version 1)(allow default)", sys.executable, "-B", "-c", program, str(self.scratch)],
                              cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.strip(),
                         "Racky cannot protect this code from inside another sandbox. Start it from the Racky app.", done.stderr)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(true, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.01)
    return true()


@contextlib.contextmanager
def running(box: Sandboxed, job: dict):
    """O pedido rodando em outra thread, já dentro do processo. No fim do `with` a lista tem as mensagens, ou o `PlaceError`."""
    messages: list = []
    box.check()

    def run() -> None:
        try:
            messages.extend(box.run(job))
        except PlaceError as error:
            messages.append(error)
    thread = threading.Thread(target=run)
    thread.start()
    until(lambda: any(process.busy for process in box._alive))
    yield messages
    thread.join()


if __name__ == "__main__":
    unittest.main()
