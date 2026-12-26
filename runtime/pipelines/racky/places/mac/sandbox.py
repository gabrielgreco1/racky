"""O `Code` deste Mac: o código escrito para um pipeline roda em outro processo, preso por `/usr/bin/sandbox-exec`.

Um processo por nó. Ele lê a pasta do conector (ou do pipeline), escreve só no próprio rascunho e fala com a rede só pelo intermediário
(`proxy.py`), que confere os endereços do conector. O perfil está em `step.sb`. Pedido e respostas são JSON por linha, como em `worker.py`.

O que volta do processo é dado de fora: quem escreve no canal pode ser o código preso, não o worker. Por isso cada linha é conferida.
"""

from __future__ import annotations

import collections
import contextlib
import ctypes
import itertools
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from racky import values
from racky.engine.worker import Stop, explain, hosts
from racky.places.mac.proxy import Proxy
from racky.ports import PlaceError

SANDBOX = "/usr/bin/sandbox-exec"
HERE = Path(__file__).resolve().parent
PROFILE = HERE / "step.sb"
RACKY = HERE.parents[1]
LARGEST = 200 * 1024 * 1024  # bytes de uma resposta
WRITTEN = 8 * 1024**3        # bytes que um pedido pode gravar, se isso não passar da metade do que está livre no disco
GRACE = 3.0                  # segundos além do prazo antes de matar: dá tempo de o passo responder que não terminou
PULSE = 0.2                  # segundos entre as rondas do vigia quando alguém trabalha


class SandboxFailed(PlaceError):
    """A proteção não funciona neste Mac. Sem ela nenhum código de fora roda; o texto diz o motivo e vai para a tela."""


class _Key(NamedTuple):
    """De quem é um processo. O que ele pode tocar sai daqui: mudou alguma parte, é outro processo."""

    folder: str
    node: str
    tables: str | None
    packages: str | None
    keep: str | None


class Sandboxed:
    """`scratch`: uma pasta só deste objeto; o que um serviço morto deixou nela é apagado. `tables`: o caminho real do arquivo SQLite das
    tabelas do pipeline, em que só mexe o nó que o tem em `config.file`. `memory` em MB."""

    def __init__(self, scratch: Path, *, tables: str | None = None, most: int = 4, idle: float = 60.0, memory: int = 1024):
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._scratch = scratch.resolve()
        for left in self._scratch.iterdir():
            _erase(left)
        self._tables = tables
        self._most, self._idle, self._memory = most, idle, memory
        self._alive: list[_Process] = []
        self._changed = threading.Condition()
        self._watched = self._closed = self._safe = False
        self._testing = threading.Lock()

    def run(self, job: Mapping[str, Any], wanted: Callable[[], bool] = lambda: True, *, near: str = "") -> Iterator[dict[str, Any]]:
        """As mensagens de um pedido, como `Code.run`. O que é culpa do passo vem numa delas. O que é culpa deste Mac lança
        `PlaceError` (a proteção falhou, não coube, o Racky fechou): o motor tenta de novo sem contar contra o passo.

        `wanted` é perguntado enquanto o passo roda: False interrompe, com um erro `stop`. `near`: o `dial` da conexão deste nó, lido do cofre
        (veja `Proxy`).
        """
        self.check()
        job = {**job, "folder": os.path.realpath(job["folder"]), "deadline": float(job.get("deadline") or time.time() + 300)}
        try:
            open_to = tuple(hosts(job))
        except Stop as error:
            yield {"error": explain(error, job)}
            return
        process = self._take(job, wanted)
        try:
            yield from process.answers(job, open_to, near)
        except SandboxFailed:
            self._safe = False  # passava no teste e deixou de funcionar: o próximo pedido testa de novo
            raise
        finally:
            self._give_back(process)

    def check(self) -> None:
        """Antes do primeiro passo, um passo nosso tenta o que é proibido. Lança `SandboxFailed` com o que passou."""
        with self._testing:
            if not self._safe:
                if not os.access(SANDBOX, os.X_OK):
                    raise SandboxFailed(f"This macOS has no {SANDBOX}, and Racky does not run the code of a pipeline without it.")
                self._probe()
                self._safe = True

    def close(self) -> None:
        """Mata o que estiver rodando. Quem lia a resposta recebe um `PlaceError`: a mensagem volta para a fila."""
        with self._changed:
            self._closed = True
            for process in list(self._alive):
                if process.busy:
                    process.kill(PlaceError("Racky closed while this step was running."))
                else:
                    self._drop(process)
            self._changed.notify_all()
            self._changed.wait_for(lambda: not self._alive, 1)

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _take(self, job: Mapping[str, Any], wanted: Callable[[], bool]) -> _Process:
        """O processo deste nó, na vez dele."""
        node, packages, kept = job.get("node") or {}, job.get("packages"), [*(job.get("keep") or {}).values()]
        file = (node.get("config") or {}).get("file")
        key = _Key(job["folder"], str(node.get("id") or ""), file if file == self._tables else None, packages and os.path.realpath(packages),
                   os.path.dirname(kept[0]) if kept else None)
        with self._changed:
            while True:
                if self._closed:
                    raise PlaceError("Racky closed before this step could run.")
                mine = next((process for process in self._alive if process.key == key), None)
                if mine and not mine.busy and not mine.alive():
                    self._drop(mine)
                    mine = None
                if mine is None and self._room():
                    mine = self._start(key)
                if mine and not mine.busy:
                    mine.begin(job["deadline"], wanted)
                    self._changed.notify_all()  # o vigia passa a olhar de perto
                    return mine
                if not self._changed.wait(max(0.0, job["deadline"] - time.time())):
                    raise PlaceError("Other steps of this pipeline took all the time this one had.")

    def _give_back(self, process: _Process) -> None:
        whole = process.whole and process.clear()
        if not whole:
            process.end()  # fora da trava: um rascunho grande demora para apagar
        with self._changed:
            process.busy, process.since = False, time.monotonic()
            if not whole or process.killed or self._closed:  # `killed`: o vigia o matou quando ele já tinha respondido
                self._drop(process)
            self._changed.notify_all()

    def _room(self) -> bool:
        """Cabe mais um? Se não cabe, sai o que está parado há mais tempo."""
        idle = [process for process in self._alive if not process.busy]
        if len(self._alive) >= self._most and idle:
            self._drop(min(idle, key=lambda process: process.since))
        return len(self._alive) < self._most

    def _start(self, key: _Key) -> _Process:
        try:
            process = _Process(key, self._scratch)
        except OSError as error:  # o limite de processos ou de arquivos abertos deste Mac: passa sozinho
            raise PlaceError(f"This Mac could not start this step now: {error.strerror}.") from error
        self._alive.append(process)
        if not self._watched:
            self._watched = True
            threading.Thread(target=self._watch, name="racky-sandbox", daemon=True).start()
        return process

    def _drop(self, process: _Process) -> None:
        self._alive.remove(process)
        process.end()

    def _watch(self) -> None:
        """Um vigia para todos, vivo enquanto houver processo. Matar um processo solta quem está lendo a resposta dele."""
        with self._changed:
            while self._alive:
                now = time.monotonic()
                for process in list(self._alive):
                    if process.busy:
                        process.judge(now, self._memory)
                    elif now - process.since >= self._idle:
                        self._drop(process)
                parked = [process.since + self._idle - now for process in self._alive if not process.busy]
                self._changed.wait(PULSE if len(parked) < len(self._alive) else max(0.01, min(parked, default=0.01)))
            self._watched = False

    def _probe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="step-", dir=self._scratch) as outside, socket.create_server(("127.0.0.1", 0)) as other:
            Path(outside, "secret").write_text("not for a step")
            node = {"id": "probe", "config": {"outside": outside, "port": other.getsockname()[1], "service": os.getpid()}}
            job = {"do": "test", "folder": str(HERE / "probe"), "file": "probe.py", "function": "probe", "node": node,
                   "deadline": time.time() + 20}
            process = self._take(job, lambda: True)
            try:
                *_, value, last = [None, *(message for message in process.answers(job, ()) if "log" not in message)]
            finally:
                process.whole = False  # não serve para mais nada
                self._give_back(process)
        if value is None:
            raise SandboxFailed(f"Racky could not test the protection of this Mac, so it will not run this code. {last['error']['text']}")
        could, could_not = (" and ".join(value["value"][name]) for name in ("could", "could_not"))
        if could:
            raise SandboxFailed(f"The protection of this Mac failed its test, so Racky will not run this code. A step could {could}.")
        if could_not:
            raise SandboxFailed(f"The protection of this Mac is too strict to run this code. A step could not {could_not}.")


class _Process:
    """Um processo preso, a porta de rede dele e o rascunho dele. Um pedido por vez; quem cuida da vez é `Sandboxed`."""

    def __init__(self, key: _Key, scratch: Path):
        self.key = key
        self.busy, self.whole = False, True
        self.since = time.monotonic()
        self.killed: dict[str, Any] | PlaceError | None = None
        with contextlib.ExitStack() as undo:  # se algo aqui falhar, nada fica para trás
            self._folder = Path(tempfile.mkdtemp(prefix="step-", dir=scratch))
            undo.callback(_erase, self._folder)
            for file in (key.tables, f"{key.tables}.turn") if key.tables else ():
                os.close(os.open(file, os.O_CREAT, 0o600))  # o passo não pode criar estes dois (veja `step.sb`)
            self._proxy = Proxy()
            undo.callback(self._proxy.close)
            self._process = subprocess.Popen(
                self._command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self._folder,
                env={"PATH": "/usr/bin:/bin", "HOME": str(self._folder), "TMPDIR": str(self._folder), "LANG": "en_US.UTF-8", "TZ": "UTC",
                     "https_proxy": f"http://127.0.0.1:{self._proxy.port}",
                     "SSL_CERT_FILE": "/etc/ssl/cert.pem"},  # as do Homebrew ficam numa pasta que o passo não lê
                start_new_session=True)  # o Ctrl-C de um terminal é para o serviço, não para o passo
            self._undo = undo.pop_all()
        self._last_words: collections.deque[bytes] = collections.deque(maxlen=4)
        said = iter(lambda: self._process.stderr.read1(4096), b"")
        self._listener = threading.Thread(target=self._last_words.extend, args=(said,), daemon=True)
        self._listener.start()

    def _command(self) -> list[str]:
        places = {**_python(), "PACKAGES": self.key.packages or RACKY, "KEEP": self.key.keep or RACKY, "RACKY": RACKY,
                  "ABOVE_RACKY": RACKY.parent, "CODE": self.key.folder, "SCRATCH": self._folder,
                  "TABLES": self.key.tables or self._folder / "tables", "PORT": self._proxy.port}
        return [SANDBOX, "-f", str(PROFILE), *(part for name, value in places.items() for part in ("-D", f"{name}={value}")),
                os.path.realpath(sys.executable), "-I", "-S", "-B", "-X", "utf8", "-X", "faulthandler",
                str(HERE / "inside.py"), str(os.getpid())]

    def alive(self) -> bool:
        return self._process.poll() is None

    def begin(self, deadline: float, wanted: Callable[[], bool]) -> None:
        self.busy, self._given, self._wanted = True, max(0.0, deadline - time.time()), wanted
        self._room, self._wrote = min(WRITTEN, shutil.disk_usage(self._folder).free // 2), _used(self._process.pid)[1]
        self._limit = time.monotonic() + self._given + GRACE  # não corre enquanto o Mac dorme: o passo também não andou

    def answers(self, job: Mapping[str, Any], hosts: tuple[str, ...], near: str = "") -> Iterator[dict[str, Any]]:
        """As mensagens de um pedido. A última é sempre `done` ou `error`, mesmo que o processo morra no meio."""
        self.whole, last = False, None
        self._proxy.hosts, self._proxy.near = hosts, near
        with contextlib.closing(self._messages(job)) as messages:
            for message in messages:
                if "done" in message or "error" in message:
                    last = message
                else:
                    yield message
        for text in self._proxy.refusals():
            yield {"log": text, "level": "warn", "at": time.time()}
        yield last or self._death()

    def judge(self, now: float, memory: int) -> None:
        if now > self._limit:
            self.kill(_error("retry", f"This step was stopped: it did not finish in {self._given:.0f} seconds."))
            return
        used, wrote = _used(self._process.pid)
        if used > memory * 1024 * 1024:
            self.kill(_error("bug", f"This step was stopped: it used more than {memory} MB of memory."))
        elif wrote - self._wrote > self._room:
            self.kill(_error("bug", f"This step was stopped: it wrote more than {self._room / 1024**3:.1f} GB to the disk of this Mac."))
        elif not self._wanted():
            self.kill(_error("stop", "This step was stopped."))

    def kill(self, why: dict[str, Any] | PlaceError) -> None:
        """`why`: o que quem lê a resposta vai receber."""
        self.killed = self.killed or why
        self._process.kill()

    def clear(self) -> bool:
        """Esvazia o rascunho para o próximo pedido. False quando não deu: um processo novo sai mais barato que descobrir por quê."""
        try:
            for path in self._folder.iterdir():
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        except (OSError, RecursionError):  # o segundo é do Python 3.11, com mil pastas uma dentro da outra
            return False
        return True

    def end(self) -> None:
        """Pode ser chamado mais de uma vez."""
        self._process.kill()
        self._process.wait()
        self._listener.join()
        for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
            with contextlib.suppress(BrokenPipeError):  # sobrou um pedido que ele não chegou a ler
                pipe.close()
        self._undo.close()

    def _messages(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        seconds = max(1, int(job["deadline"] - time.time())) + 5 * int(GRACE)  # o alarme de dentro só importa se o vigia morrer
        asked = json.dumps({**job, "scratch": str(self._folder)}, default=values.plain)
        try:
            self._process.stdin.write(f"{seconds}\n{asked}\n".encode())
            self._process.stdin.flush()
        except BrokenPipeError:
            return
        while line := self._process.stdout.readline(LARGEST + 1):
            if len(line) > LARGEST:
                self.kill(_error("stop", f"This step returned more than {LARGEST // 1024 // 1024} MB at once. Return fewer rows."))
                return
            message = _message(line)
            if message is None:
                self.kill(_error("bug", "This step wrote an answer Racky does not understand."))
                return
            if "end" in message:
                self.whole = True
                return
            yield message

    def _death(self) -> dict[str, Any]:
        """Por que o processo acabou sem responder."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(1)
        self._process.kill()
        code = self._process.wait()
        self._listener.join()
        said = b"".join(self._last_words).decode("utf-8", "replace").strip()
        if isinstance(self.killed, PlaceError):
            raise self.killed
        if self.killed:
            return self.killed
        if code in (64, 65, 71) and said.startswith("sandbox-exec:"):
            if "sandbox_apply" in said:
                raise SandboxFailed("Racky cannot protect this code from inside another sandbox. Start it from the Racky app.")
            raise SandboxFailed(f"macOS refused the protection Racky needs to run this code: {said[:300]}")
        how = signal.Signals(-code).name if code < 0 else f"code {code}"
        return _error("retry", f"The process of this step ended without an answer ({how}). {said[-600:]}".strip())


def _error(kind: str, text: str) -> dict[str, Any]:
    return {"error": {"kind": kind, "text": text, "after": None, "requests": []}}


def _message(line: bytes) -> dict[str, Any] | None:
    """Uma mensagem com a forma combinada em `worker.py`, ou None."""
    try:
        message = json.loads(line.decode("utf-8", "surrogatepass"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(message, dict) or len(message.keys() - {"level", "at"}) != 1:
        return None
    match message:
        case {"log": str(text), "level": "info" | "warn" | "error", "at": int() | float()}:
            return {**message, "log": text[:2000]}  # o worker já corta: quem mandou mais foi outro
        case {"value": _} | {"end": True}:
            return message
        case {"done": {"requests": list()}} | {"page": {"tables": dict(), "requests": list()}}:
            return message if all(map(_table, message.get("page", {}).get("tables", {}).values())) else None
        case {"error": {"kind": "retry" | "stop" | "sign_in" | "bug", "text": str(text), "after": None | int() | float(), "requests": list()} as error}:
            return {"error": {**error, "text": text[:1000]}}
    return None


def _table(given: Any) -> bool:
    match given:
        case {"types": dict(), "rows": list(rows)}:
            return all(isinstance(row, dict) for row in rows)
    return False


def _erase(folder: Path) -> None:
    """Apaga o rascunho de um processo que já morreu. Um passo pode ter deixado pasta sem permissão ou arquivo travado (um `.tar` faz isso).

    O que mesmo assim resistir sai quando o pipeline começar de novo: um erro aqui pararia o vigia.
    """
    inside = (os.path.join(base, name) for base, folders, names in os.walk(folder) for name in (*folders, *names))
    with contextlib.suppress(OSError):
        for path in itertools.chain([folder], inside):  # de cima para baixo: uma pasta só abre depois de destrancada
            os.chflags(path, 0, follow_symlinks=False)
            os.chmod(path, 0o700, follow_symlinks=False)
    try:
        shutil.rmtree(folder, ignore_errors=True)
    except RecursionError:
        subprocess.run(["/bin/rm", "-rf", folder], stderr=subprocess.DEVNULL)


def _python() -> dict[str, str]:
    """As pastas do Python que está rodando. O do Homebrew usa bibliotecas de outros pacotes (`Cellar`), achadas por links (`opt`)."""
    root = os.path.realpath(sys.base_prefix)
    brew, inside, _ = root.partition("/Cellar/")
    return {"PYTHON": root, "LIBRARIES": f"{brew}/Cellar" if inside else root, "LINKS": f"{brew}/opt" if inside else root}


_system = ctypes.CDLL(None)


def _used(pid: int) -> tuple[int, int]:
    """Os bytes de memória que o macOS cobra do processo, a conta do Monitor de Atividade, e os que ele já gravou no disco. Os limites do Unix não servem:
    `RLIMIT_AS` não existe no macOS, e `RLIMIT_FSIZE` é de cada arquivo."""
    usage = (ctypes.c_uint64 * 20)()  # struct rusage_info_v2; fica em zeros se o processo já acabou
    _system.proc_pid_rusage(pid, 2, usage)
    return usage[9], usage[19]        # ri_phys_footprint, ri_diskio_byteswritten
