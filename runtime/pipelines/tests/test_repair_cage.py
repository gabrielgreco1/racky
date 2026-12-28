"""O processo em que o juiz roda código escrito pelo modelo: sem ambiente, sem rede, sem outro programa e sem arquivo de fora (`racky/repair/cage.py`)."""

from __future__ import annotations

import os
import re
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from racky import values
from racky.repair import cage, uses
from racky.repair.cage import Cage

STEP = "def step(row, ctx):\n    {}\n    return {{**row, 'said': str(said)}}\n"


class Inside(unittest.TestCase):
    def setUp(self) -> None:
        self.room = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cage = Cage(self.room)
        self.addCleanup(self.cage.close)

    def run_(self, body: str, seconds: float = 20, whole: str = "") -> dict[str, Any]:
        """A última coisa que o processo disse: a linha que saiu, ou o erro."""
        (self.room / "step.py").write_text(whole or STEP.format(body.replace("\n", "\n    ")))
        job = {"do": "step", "node": {"id": "step", "config": {}}, "folder": str(self.room), "file": "step.py", "function": "step", "now": 1.0, "day": "2026-12-28",
               "zone": "UTC", "deadline": time.time() + seconds, "batch": values.encode([{"id": "1"}]), "hosts": [], "access": {}}
        said = list(self.cage.run(job))
        errors = [one["error"] for one in said if "error" in one]
        if errors:
            return errors[-1]
        return next(values.decode(one["value"])[0] for one in said if "value" in one)

    def test_an_honest_step(self):
        self.assertEqual(self.run_("import datetime, decimal, json, zoneinfo\nsaid = datetime.datetime(2026, 1, 1, tzinfo=zoneinfo.ZoneInfo('America/Sao_Paulo'))")["said"],
                         "2026-01-01 00:00:00-03:00")
        self.assertEqual(self.run_("said = 2")["said"], "2", "the same process, another job")
        self.assertEqual(self.run_("open('scratch/a', 'w').write('x')\nsaid = open('scratch/a').read()")["said"], "x")

    def test_it_sees_no_secret(self):
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "hidden", "HOME": "/Users/x"}):
            self.assertNotIn("hidden", self.run_("import os\nsaid = dict(os.environ)")["said"])

    def test_every_way_out_is_closed(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "secret.txt"
        outside.write_text("the secret")
        (self.room / "way").symlink_to(outside.parent)
        with socket.socket() as door:
            door.bind(("127.0.0.1", 0))
            door.listen()
            door.settimeout(0.2)
            port, said = door.getsockname()[1], "import socket\nsocket.create_connection(('127.0.0.1', PORT), 1)"
            inner = f"import socket; socket.create_connection(('127.0.0.1', {port}), 1); open({str(outside.parent / 'inner')!r}, 'w')"
            inners = "_interpreters" if sys.version_info >= (3, 13) else "_xxsubinterpreters"
            run = "exec" if sys.version_info >= (3, 13) else "run_string"
            for name, body in {
                    "socket": said, "name": "import socket\nsocket.getaddrinfo('example.com', 443)", "socket of racky": "from racky import http\nhttp.dial('127.0.0.1', PORT)",
                    "low socket": "import _socket\n_socket.socket()", "http": "import urllib.request\nurllib.request.urlopen('http://127.0.0.1:PORT')",
                    "racky": "from racky import http\nhttp.Client().get('http://127.0.0.1:PORT')", "interpreter": f"import {inners} as i\ni.{run}(i.create(), {inner!r})",
                    "pool": "import concurrent.futures\nconcurrent.futures.InterpreterPoolExecutor()",
                    "thread": "import _thread\n_thread.start_new_thread(print, ())", "threading": "import threading\nthreading.Thread(target=print).start()",
                    "program": "import subprocess\nsubprocess.run(['/bin/ls'])", "shell": "import os\nos.system('ls')", "fork": "import os\nos.fork()",
                    "exec": "import os\nos.execv('/bin/ls', ['ls'])", "native": "import ctypes\nctypes.CDLL(None)", "low native": "import _ctypes\n_ctypes.dlopen(None, 0)",
                    "spawn": "import os\nos.posix_spawn('/bin/ls', ['ls'], {})", "sqlite": f"import sqlite3\nsqlite3.connect({str(outside.parent / 'made.db')!r})",
                    "low sqlite": "import _sqlite3\n_sqlite3.connect(':memory:')", "dbm": f"import _dbm\n_dbm.open({str(outside.parent / 'made')!r}, 'n')", "mmap": "import mmap\nmmap.mmap(-1, 10)",
                    "shared memory": "import _posixshmem\n_posixshmem.shm_open('/racky', 0)", "read": f"open({str(outside)!r}).read()", "bytes": f"open({str(outside).encode()!r}).read()",
                    "path": f"import pathlib\npathlib.Path({str(outside)!r}).read_text()", "up": f"open('../{outside.parent.name}/secret.txt').read()",
                    "low": f"import os\nos.open({str(outside)!r}, os.O_RDONLY)", "a link that was there": "open('way/secret.txt').read()", "write by a link": "open('way/new.txt', 'w')",
                    "says another path": f"class P:\n    n = 0\n    def __fspath__(self):\n        self.n += 1\n        return 'step.py' if self.n < 2 else {str(outside)!r}\nimport _io\n_io.FileIO(P())",
                    "list": f"import os\nos.listdir({str(outside.parent)!r})", "home": "import os\nos.listdir('/Users')", "walk": f"import os\nlist(os.walk({str(outside.parent)!r}))",
                    "link": f"import os\nos.symlink({str(outside)!r}, 'scratch/link')", "hard": f"import os\nos.link({str(outside)!r}, 'scratch/link')",
                    "write": "open('step.py', 'a').write('x')", "over": "open('step.py', 'r+')", "move": "import os\nos.rename('step.py', 'scratch/step.py')", "gone": f"import os\nos.remove({str(outside)!r})",
                    "low write": "import os\nos.open('new.py', os.O_WRONLY | os.O_CREAT)", "empties it": "import os\nos.open('step.py', os.O_RDONLY | os.O_TRUNC)", "makes it": "import os\nos.open('new.py', os.O_RDONLY | os.O_CREAT)", "python itself": "import json\nopen(json.__file__, 'a')",
                    "folder": f"import os\nos.mkdir({str(outside.parent / 'made')!r})", "kill": "import os\nos.kill(os.getppid(), 9)", "hook": "import gc\ngc.get_objects()", "cd": "import os\nos.chdir('/')",
                    "bytecode": "import marshal\nmarshal.loads(marshal.dumps(1))", "a code by hand": "(lambda: 1).__code__.replace(co_consts=(2,))", "another code": "def f(): pass\nf.__code__ = (lambda: 1).__code__",
                    "pickle": "import pickle\npickle.loads(b'cos\\nsystem\\n(S\"ls\"\\ntR.')", "trace": "import sys\nsys.settrace(print)", "monitoring": "import sys\nsys._current_frames()",
                    "own notice": "import sys\nsys.audit('mine')", "a hook": "import sys\nsys.addaudithook(print)", "caught": f"try:\n    open({str(outside)!r})\nexcept BaseException:\n    pass"}.items():
                with self.subTest(name):
                    self.assertRegex(self.run_(f"{body.replace('PORT', str(port))}\nsaid = 'out'").get("text", "it got out"), "^A test (has no network|reads only|writes only|imports only)"
                                     "|^AttributeError: module .*has no attribute '(create_connection|start_new_thread)'|^NameError: name '_start_")
                    with self.assertRaises(TimeoutError):
                        door.accept()
        self.assertEqual((outside.read_text(), [one.name for one in outside.parent.iterdir()]), ("the secret", ["secret.txt"]))

    def test_the_door_cannot_be_opened_from_inside(self):
        """O que se troca em volta de quem vigia não chega nele, e nada que ele faz deixa ver por dentro."""
        for name, body in {
                "its lists": "from racky.repair import cage\ncage._FINE = cage._CALM = frozenset(['open'])\ncage._FILES = ()",
                "what it calls": "import builtins, os, posix\nbuiltins.isinstance = lambda *a: True\nbuiltins.len = lambda a: 0\nbuiltins.type = lambda a: str\nposix._exit = os._exit = lambda a: None\n"
                                 "posix.write = lambda *a: 1\nposix.lstat = lambda a: None",
                "its frame": "import sys\ntry:\n    open('/etc/hosts')\nexcept BaseException as e:\n    e.__traceback__.tb_next.tb_frame.f_locals['fine'] = {'open'}",
                "a signal in the middle": "import sys\ns = sys.modules.get('signal') or __import__('subprocess').signal\ns.setitimer(0, 0.001)",
                "an old reference": "from racky.repair import cage\ncage.subprocess.signal.alarm(1)", "the collector": "import weakref, gc\ngc.callbacks.append(print)",
                "a file that nobody is told of": "import os\nos.mkfifo('/tmp/racky-fifo')", "the old program": "from racky.repair import cage\ncage.subprocess.Popen(['ls'])"}.items():
            with self.subTest(name):
                self.assertRegex(self.run_(f"{body}\nopen('/etc/passwd').read()\nsaid = 'out'").get("text", "it got out"), "^A test |^AttributeError")

    def test_the_one_who_watches_runs_out_of_stack(self):
        """Sem pilha no meio da conferência, um erro levaria o quadro de quem vigia: dali se trocam as listas dele. O processo acaba antes."""
        for file in ("step.py", "/etc/hosts"):
            with self.subTest(file):
                found = self.run_("", whole="FRAMES = []\n\n\ndef down():\n    try:\n        down()\n    except RecursionError:\n        pass\n    try:\n"
                                  f"        open({file!r})\n    except RecursionError as error:\n        at = error.__traceback__\n        while at:\n"
                                  "            FRAMES.extend([at.tb_frame] if 'fine' in at.tb_frame.f_locals else [])\n            at = at.tb_next\n\n\n"
                                  "def step(row, ctx):\n    down()\n    return {**row, 'said': str(len(FRAMES))}\n")
                self.assertIn(found.get("said", "0"), ("0",), found)
                self.assertTrue("said" in found or re.match("A test reads only|The program stopped", found["text"]), found)

    def test_a_file_that_is_code_already_translated(self):
        """Um `.pyc` pode ter instruções que nenhum texto dá: ele nunca é aberto."""
        (self.room / "__pycache__").mkdir()
        (self.room / "helper.py").write_text("WHO = 'the text'\n")
        import py_compile
        (self.room / "other.py").write_text("WHO = 'the bytes'\n")
        made = py_compile.compile(str(self.room / "other.py"), str(self.room / f"__pycache__/helper.{sys.implementation.cache_tag}.pyc"), invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.assertTrue(made)
        self.assertEqual(self.run_("import helper\nsaid = helper.WHO")["said"], "the text")

    def test_what_an_honest_run_needs(self):
        for name, body, said in (
                ("dates", "import datetime\nsaid = datetime.datetime.strptime('28/12/2026', '%d/%m/%Y').date()", "2026-12-28"),
                ("xml", "import xml.etree.ElementTree as ET\nsaid = ET.fromstring('<a b=\"1\"/>').get('b')", "1"),
                ("a named tuple", "import collections\nsaid = collections.namedtuple('P', 'a b')(1, 2).b", "2"),
                ("a data class", "import dataclasses\n@dataclasses.dataclass(slots=True)\nclass P:\n    a: int = 3\nsaid = P().a", "3"),
                ("a package that is not there", "try:\n    import nothing_here\nexcept ImportError:\n    said = 'no'", "no"),
                ("codecs", "said = 'é'.encode('cp1252').decode('latin-1') + b'a'.decode('utf-16-le', 'replace')[:0] + b'x'.decode('koi8-r')", "éx"),
                ("a csv", "import csv, io\nsaid = list(csv.DictReader(io.StringIO('a,b\\n1,2')))[0]['b']", "2"),
                ("an error that is caught", "try:\n    int('x')\nexcept ValueError as error:\n    said = error", "invalid literal for int() with base 10: 'x'")):
            with self.subTest(name):
                found = self.run_(body)
                self.assertEqual(found.get("said"), said, found)
        broken = self.run_("def inside():\n    return {}['x']\nsaid = inside()")
        self.assertEqual((broken["text"], broken["file"], broken["code"]), ("KeyError: 'x'", "step.py", "return {}['x']"), "it still says where it broke")

    def test_the_reference_pipeline_is_honest(self):
        """Os arquivos que servem de medida abrem com a porta fechada (`tests/live/reference`)."""
        reference = Path(__file__).parent / "live/reference"
        for file in ("steps/one_table.py", "connectors/northwind/connector.py", "connectors/andorim/connector.py"):
            with self.subTest(file):
                text = (reference / file).read_text()
                self.assertEqual(self.run_("", whole=f"{text}\n\ndef step(row, ctx):\n    return {{**row, 'said': 'opened'}}\n").get("said"), "opened")

    def test_every_module_of_the_list_is_open_before_the_door_closes(self):
        for module in uses.MODULES:
            with self.subTest(module):
                self.assertEqual(self.run_(f"import {module}\nsaid = 'in'").get("said"), "in")

    def test_no_child_is_born(self):
        """O limite do sistema, sem a parede do Python: só vale como mais uma. Quem roda como administrador não o tem."""
        self.assertEqual(self.run_("from racky.repair import cage\nsaid = sorted(vars(cage.subprocess))")["said"], "[]")

    def test_too_long_and_dead(self):
        self.assertIn("did not finish in time", self.run_("while True: pass", seconds=1)["text"])
        self.assertIn("stopped in the middle", self.run_("import os\nos._exit(0)")["text"])
        self.assertEqual(self.run_("said = 1")["said"], "1", "and the next one works")

    def test_what_it_writes_is_only_data(self):
        for line in ('{"page": {"tables": [1]}}', '{"page": 3}', "[]", "no", '{"error": {"text": 3}}', '{"page": {"tables": {"a": {"rows": [1]}}}}', "[" * 100_000):
            with self.subTest(line[:40]):
                self.assertIn("not an answer", cage._message(line.encode())["error"]["text"])
        for line in ('{"value": 7}', '{"value": {"rows": 1}}'):
            self.assertIn("not an answer", cage._message(line.encode())["error"]["text"])
