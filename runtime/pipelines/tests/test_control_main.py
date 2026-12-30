"""A partida, como o app a faz: o serviço num processo de verdade, com ambiente montado, uma linha entrando e uma saindo."""

import contextlib
import fcntl
import http.client
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from racky.control import __main__ as start
from racky.control.service import MODULES
from tests.fake_app import FakeApp

ROOT = Path(__file__).resolve().parent.parent


class StartCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Uma cópia do runtime, como a que o app faz. A peça que ainda não foi escrita entra vazia, só na cópia."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.runtime = Path(folder.name).resolve() / "0.4.0"
        for name in ("racky", "web"):
            shutil.copytree(ROOT / name, cls.runtime / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "start.py", cls.runtime)
        for name, kind in MODULES.items():
            file = cls.runtime / "racky" / "control" / f"{name}.py"
            if not file.exists():
                file.write_text(f"class {kind}:\n    def __init__(self, parts):\n        pass\n")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.house = self.home / ".racky" / "pipelines"
        self.key = secrets.token_urlsafe(32)

    def launch(self, line=None, home=None):
        env = {"HOME": str(self.home), "USER": "ana", "LANG": "en_US.UTF-8", "TMPDIR": str(self.home), "PATH": "/usr/bin:/bin", "RACKY_CONTROL_DEV": "1"}
        child = subprocess.Popen([sys.executable, "-I", "-B", str(self.runtime / "start.py"), "--home", str(home or self.home / ".racky")], env=env, cwd="/",
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def end():
            child.kill()
            child.wait(10)
            for pipe in (child.stdin, child.stdout, child.stderr):
                with contextlib.suppress(OSError):
                    pipe.close()
        self.addCleanup(end)
        if line is None:
            line = json.dumps({"app_key": self.key, "version": "0.4.0", "automation": False}).encode() + b"\n"
        with contextlib.suppress(BrokenPipeError):
            child.stdin.write(line)
            child.stdin.flush()
        return child

    def ready(self, child):
        said = json.loads(child.stdout.readline() or child.stderr.read().decode()[-2000:] or "null")
        self.assertEqual(said, {"ready": True, "port": said["port"]} if "port" in said else None, said)
        return said["port"]

    def about(self):
        return json.loads((self.house / "service.json").read_text())

    def get(self, port, key, path="/api/connections", host="127.0.0.1"):
        connection = http.client.HTTPConnection(host, port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers={"Host": f"localhost:{port}", "Authorization": f"Bearer {key}"})
        answer = connection.getresponse()
        return answer.status, answer.read()


class Starting(StartCase):
    def test_a_whole_life(self):
        child = self.launch()
        port = self.ready(child)
        about = self.about()
        self.assertEqual({**about, "agent_token": ""}, {"pid": child.pid, "port": port, "agent_token": "", "version": "0.4.0"})
        for file in ("service.json", "service.log", "service.lock"):
            self.assertEqual(stat.S_IMODE((self.house / file).stat().st_mode), 0o600, file)
        for host in ("127.0.0.1", *(["::1"] if _has_v6() else [])):
            self.assertEqual(self.get(port, self.key, host=host)[0], 200, host)
        self.assertEqual([self.get(port, about["agent_token"], path)[0] for path in ("/api/library", "/api/connections")], [200, 403])
        self.assertEqual(self.get(port, "x" * 43, "/api/connections?token=in-the-address")[0], 401)
        with FakeApp(port, self.key):
            pass                                                 # a ponte do app liga com a chave que entrou pela entrada padrão
        began = time.monotonic()
        child.stdin.close()                                      # o app morreu
        self.assertEqual(child.wait(10), 0)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual((child.stdout.read(), child.stderr.read()), (b"", b""))
        self.assertEqual(self.about(), {"port": port, "version": "0.4.0"})
        log = (self.house / "service.log").read_text()
        for secret in (self.key, about["agent_token"], "in-the-address"):
            self.assertNotIn(secret, log)
        self.assertIn(f"port {port}", log)

    def test_the_next_start_has_the_same_port_and_another_key(self):
        first = self.launch()
        port, token = self.ready(first), self.about()["agent_token"]
        first.stdin.close()                                      # o app reabre já: o novo espera o antigo sair
        second = self.launch()
        self.assertEqual(self.ready(second), port)
        self.assertIsNotNone(first.poll())
        self.assertNotEqual(self.about()["agent_token"], token)
        self.assertEqual(self.get(port, token)[0], 401)

    def test_a_port_someone_took_becomes_another(self):
        self.house.mkdir(parents=True)
        with socket.create_server(("127.0.0.1", 0)) as taken:
            (self.house / "service.json").write_text(json.dumps({"port": taken.getsockname()[1]}))
            port = self.ready(self.launch())
            self.assertNotEqual(port, taken.getsockname()[1])
        self.assertEqual(self.about()["port"], port)

    def test_asked_to_stop_it_closes_the_same_way(self):
        child = self.launch()
        port = self.ready(child)
        child.send_signal(signal.SIGTERM)
        self.assertEqual(child.wait(10), 0)
        self.assertEqual(self.about(), {"port": port, "version": "0.4.0"})

    def test_an_open_screen_does_not_hold_the_end(self):
        child = self.launch()
        port = self.ready(child)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/stream?topic=connections", headers={"Host": f"localhost:{port}", "Authorization": f"Bearer {self.key}"})
        self.assertEqual(json.loads(connection.getresponse().readline())["topic"], "connections")
        began = time.monotonic()
        child.stdin.close()
        self.assertEqual(child.wait(10), 0)
        self.assertLess(time.monotonic() - began, 5)

    def test_an_app_that_died_before_speaking_leaves_nothing(self):
        child = self.launch(b"")
        child.stdin.close()
        self.assertEqual((child.wait(10), child.stdout.read(), self.house.exists()), (0, b"", False))

    def test_a_line_it_does_not_understand_is_one_answer(self):
        good = {"app_key": self.key, "version": "0.4.0"}
        crooked = [json.dumps({**good, **wrong}).encode() + b"\n" for wrong in ({"app_key": "short"}, {"automation": "no"})]
        for line in (b"hello\n", b"[]\n", b"{}\n", *crooked):
            with self.subTest(line):
                child = self.launch(line)
                said = json.loads(child.stdout.readline())
                self.assertEqual((said["ready"], child.wait(10), child.stdout.read(), child.stderr.read()), (False, 1, b"", b""))
                self.assertIn("Update Racky", said["error"])
                self.assertNotIn("short", said["error"])

    def test_a_house_it_cannot_write_in_is_said(self):
        (self.home / "file").write_text("")
        child = self.launch(home=self.home / "file")
        said = json.loads(child.stdout.readline())
        self.assertFalse(said["ready"])
        self.assertIn("cannot write in", said["error"])

    def test_a_program_it_starts_never_reads_what_is_the_apps(self):
        """`_pipes` num processo à parte: o filho herda uma entrada vazia e uma saída que não chega ao app."""
        code = "import subprocess,sys; sys.path.insert(0, sys.argv[1]); from racky.control.__main__ import _pipes; life, out = _pipes();" \
               "subprocess.run(['/bin/sh', '-c', 'cat; echo noise']); out.write(life.readline().decode()); out.flush()"
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(self.runtime)], input=b"for the service\n", capture_output=True, timeout=20)
        self.assertEqual((done.stdout, done.stderr), (b"for the service\n", b""))


class Alone(unittest.TestCase):
    def test_a_second_one_waits_and_then_says_why(self):
        with tempfile.TemporaryDirectory() as folder, open(Path(folder) / "service.lock", "ab") as old, open(Path(folder) / "service.lock", "ab") as new:
            fcntl.flock(old, fcntl.LOCK_EX)
            began = time.monotonic()
            with unittest.mock.patch.object(start, "WAIT", 0.3), self.assertRaisesRegex(start.Cannot, "Another Racky is already running"):
                start._alone(new)
            self.assertGreaterEqual(time.monotonic() - began, 0.3)
            self.assertEqual(start.WAIT, 10)

    def test_the_log_turns_over_and_never_keeps_a_key(self):
        self.addCleanup(setattr, logging, "raiseExceptions", logging.raiseExceptions)
        self.addCleanup(os.umask, os.umask(0o077))               # como em `main`
        root, before = logging.getLogger(), (logging.getLogger().handlers[:], logging.getLogger().level)
        hook = start.threading.excepthook
        self.addCleanup(setattr, start.threading, "excepthook", hook)
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(start, "LOG", 4000):
            file = Path(folder) / "service.log"
            start._log_to(file, ("the-app-key", "the-token"))
            try:
                for n in range(200):
                    start.log.info("line %d with %s", n, "the-app-key")
                try:
                    raise ValueError("the-token")
                except ValueError:
                    start.log.exception("broke")
            finally:
                for handler in root.handlers:
                    handler.close()
                root.handlers[:] = before[0]
                root.setLevel(before[1])
            self.assertEqual(sorted(one.name for one in Path(folder).iterdir()), ["service.log", "service.log.1"])
            for one in Path(folder).iterdir():
                self.assertLess(one.stat().st_size, 5000)
                self.assertNotIn("the-app-key", one.read_text())
                self.assertNotIn("the-token", one.read_text())
                self.assertEqual(stat.S_IMODE(one.stat().st_mode), 0o600)


def _has_v6() -> bool:
    try:
        with socket.create_server(("::1", 0), family=socket.AF_INET6):
            return True
    except OSError:
        return False


if __name__ == "__main__":
    unittest.main()
