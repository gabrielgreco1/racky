"""Faz andar os pipelines deste Mac: trabalha as mensagens, olha o relógio, roda o que demora e para sem perder nada.

Cada pipeline tem a própria pasta, as próprias threads e os próprios processos presos: um que trava não segura os outros. Uma trava de
arquivo garante que só um serviço no Mac cuida de cada um, e é ela que deixa devolver na hora as mensagens de quem morreu no meio.
"""

from __future__ import annotations

import collections
import contextlib
import fcntl
import logging
import queue
import resource
import secrets
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from racky.engine.core import Engine
from racky.model import Node, Pipeline
from racky.places import mac
from racky.places.mac.ports import Clock, Vault
from racky.places.mac.sandbox import Sandboxed
from racky.ports import Message, Place, PlaceError

WORKERS = 4      # mensagens ao mesmo tempo por pipeline, uma para cada processo preso
JOBS = 2         # passos longos ao mesmo tempo: sobram dois processos para o resto do pipeline
SPARE = 60       # segundos além do nó mais demorado, para gravar
LONGEST = 600    # o nó mais demorado que cabe numa mensagem; quem demora mais é `job`
LEASE = 900      # segundos que uma mensagem fica com quem a pegou; renovado enquanto ele vive
LOOK = 20.0      # segundos entre as olhadas no relógio: o maior atraso depois de o Mac acordar
NETWORK = 5.0    # segundos até o Wi-Fi voltar depois que o Mac acorda
PAUSE = 30.0     # segundos até tentar de novo quando quem falhou foi este Mac
CLOSING = 2.5    # segundos para terminar o que está no meio quando é hora de parar: com o resto do fechamento, cabe nos 5 que o app dá
FILES = 4096     # arquivos abertos ao mesmo tempo
UNEXPECTED = "Racky had an unexpected problem with this pipeline and will try again. The details are in service.log."
NO_COMPUTER = "This step needs a Racky computer. Open Racky to run it."

Computers = Callable[[Mapping[str, Any], Callable[[], bool]], Iterable[dict[str, Any]]]
log = logging.getLogger("racky.keeper")


class Keeper:
    """Os pipelines que estão rodando neste Mac.

    `computers` roda um nó `browser` num computador do Racky, que é do app: recebe o pedido, com o nome do pipeline, e quem diz se ele ainda
    interessa, e devolve as mensagens, igual a `Sandboxed.run`.
    `changed` recebe o nome do pipeline a cada mudança que pode aparecer na tela, de dentro de uma thread daqui: só avisa, sem demorar.
    """

    def __init__(self, home: Path, vault: Vault, *, computers: Computers | None = None, changed: Callable[[str], None] = lambda name: None,
                 engine: Callable[..., Any] = Engine, now: Clock = time.time):
        self.home, self.vault, self.now = home, vault, now
        self._computers, self._changed, self._engine = computers, changed, engine
        self._running: dict[str, Local] = {}
        self._lock = threading.Lock()
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < FILES:  # um programa aberto pelo Finder começa com 256, e cada passo vivo usa uns dez
            resource.setrlimit(resource.RLIMIT_NOFILE, (min(FILES, hard), hard))

    def start(self, pipeline: Pipeline, *, version: str = "") -> Local:
        """Põe para andar a cópia aprovada de um pipeline, que é a `version`.

        Lança `PlaceError` quando ele já está rodando ou quando os dados dele não abrem.
        """
        local = Local(pipeline, self.home, self.vault, version=version, engine=self._engine, computers=self._computers, changed=self._changed,
                      now=self.now)
        with self._lock:
            self._running[pipeline.name] = local
        return local

    def get(self, name: str) -> Local | None:
        with self._lock:
            return self._running.get(name)

    def stop(self, name: str) -> None:
        with self._lock:
            local = self._running.pop(name, None)
        if local:
            local.close()

    def close(self) -> None:
        """Para todos ao mesmo tempo, em até 5 segundos. O que não terminou volta para a fila e continua na próxima partida."""
        with self._lock:
            running, self._running = list(self._running.values()), {}
        with ThreadPoolExecutor(len(running) or 1) as pool:
            list(pool.map(Local.close, running))


class Local:
    """Um pipeline andando. `problem` diz por que ele não consegue andar agora, ou None.

    Quem quer mexer nele usa o `place` e o `engine` DAQUI: é por esta fila que as threads ficam sabendo do que chegou.
    """

    def __init__(self, pipeline: Pipeline, home: Path, vault: Vault, *, version: str, engine: Callable[..., Any], computers: Computers | None,
                 changed: Callable[[str], None], now: Clock):
        self.name = pipeline.name
        self.problem: str | None = None
        self.crashes: collections.deque[dict[str, Any]] = collections.deque(maxlen=100)  # o que o motor não conseguiu registrar
        self._changed, self._now = changed, now
        folder = mac.folder_of(self.name, home)
        with contextlib.ExitStack() as undo:
            undo.enter_context(only_one(self.name, folder / "keeper.lock"))
            self.place = mac.place(self.name, home, vault, now, version=version)
            undo.callback(mac.close, self.place)
            self.place.files.clear_leftovers()
            self.place.queue.recover()
            self._sandbox = Sandboxed(Path(self.place.info["scratch"]), tables=self.place.info["tables"])
            undo.callback(self._sandbox.close)
            self._jobs = self.place.jobs = Jobs()
            self.engine = engine(self.place, pipeline, _Code(self._sandbox, self.place, computers, lambda: self.engine.pipeline), now)
            undo.callback(self.engine.close)
            self._undo = undo.pop_all()
        self._stopping = threading.Event()
        self._door = threading.Lock()
        self._hands: dict[str, Message] = {}
        self._minute: float | None = None
        self._asleep = slept()
        self._threads = [threading.Thread(target=self._repeat, args=(once,), name=f"racky-{self.name}", daemon=True)
                         for once in (self._look, *[self._message] * WORKERS, *[self._job] * JOBS)]
        for thread in self._threads:
            thread.start()

    def close(self) -> None:
        """Espera um pouco o que está no meio e interrompe o resto: o motor recebe um `PlaceError` e devolve a mensagem."""
        self._stopping.set()
        self.place.queue.news.set()
        self._jobs.close()
        self._wait(CLOSING)
        self._sandbox.close()
        self._wait(1)
        with self._undo:
            for message in list(self._hands.values()):  # presa em algo que daqui não dá para interromper
                self.place.queue.retry(message, 0)

    def _wait(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        for thread in self._threads:
            thread.join(max(0.0, until - time.monotonic()))

    # As threads ------------------------------------------------------------------------------------------------------------------
    def _repeat(self, once: Callable[[], float]) -> None:
        """A vida de uma thread daqui. `once` devolve quantos segundos descansar.

        O que dá errado vai para `problem` e para o registro, e ela tenta de novo: um serviço que para calado é o pior caso.
        """
        while not self._stopping.is_set():
            try:
                rest = once()
            except PlaceError as error:  # o texto já diz tudo
                rest = PAUSE
                if str(error) != self.problem:
                    log.error("%s: %s", self.name, error)
                    self._crashed(error, str(error))
                self.problem = str(error)
            except Exception as error:
                rest, self.problem = PAUSE, UNEXPECTED
                log.exception("%s", self.name)
                self._crashed(error, traceback.format_exc()[-3000:])
            try:
                self._changed(self.name)
            except Exception:
                log.exception("The screen was not told about a change in %s", self.name)
            self._stopping.wait(rest)

    def _crashed(self, error: Exception, text: str) -> None:
        self.crashes.append({"at": self._now(), "where": "work", "kind": type(error).__name__, "text": text})

    def _message(self) -> float:
        """Uma mensagem, da fila até o fim dela. Se o motor não chegou ao fim, ela volta, esperando mais a cada vez."""
        if message := self._take():
            longest = max(node.timeout for node in self.engine.pipeline.nodes)
            try:
                self.engine.work([message], self._now() + min(longest, LONGEST) + SPARE)
                self.problem = None
            except Exception:
                self.place.queue.retry(message, min(900, 30 * 2 ** min(message.deliveries - 1, 5)))
                raise
            finally:
                del self._hands[message.id]
            if not self._hands and self.place.queue.pause(1):  # o último não deixa a soma para o relógio: a tela diria por um minuto que ainda falta
                self.engine.books.settle()
        return 0

    def _take(self) -> Message | None:
        """A próxima mensagem; None quando é hora de parar. Só um espera na porta: quatro acordando para a mesma mensagem não adianta."""
        line = self.place.queue
        with self._door:
            while True:
                line.news.clear()  # antes de olhar: o que acontecer daqui em diante acorda a espera lá embaixo
                if self._stopping.is_set():
                    return None
                self._sandbox.check()  # sem a proteção, nenhuma mensagem sai da fila
                for message in line.receive(1, LEASE, keep=list(self._hands.values())):
                    self._hands[message.id] = message
                    return message
                line.news.wait(line.pause(60))

    def _look(self) -> float:
        """Uma olhada no relógio: `engine.tick` ao começar e a cada minuto. Um tique a mais não faz mal: o motor confere a hora de tudo."""
        asleep = slept()
        if asleep > self._asleep + NETWORK:
            self._asleep = asleep
            self._stopping.wait(NETWORK)
            self.place.queue.news.set()  # quem espera uma mensagem com hora marcada conta um tempo que parou junto com o Mac
        minute = self._now() // 60
        if minute != self._minute and not self._stopping.is_set():
            self._sandbox.check()
            self.engine.tick()
            self.problem, self._minute = None, minute
        return min(LOOK, 60 - self._now() % 60)

    def _job(self) -> float:
        self._jobs.run_next(self.engine.job)
        return 0


class Jobs:
    """Passos longos, `JOBS` por vez. Rodam neste mesmo processo, com o código preso como o de qualquer passo, só que com mais tempo.

    Nada fica guardado: se o serviço morre o job morre junto, `state` passa a dizer `gone`, e o motor conta uma tentativa e começa de novo.
    """

    def __init__(self) -> None:
        self._line: queue.SimpleQueue[tuple[str, Mapping[str, Any]] | None] = queue.SimpleQueue()
        self._states: dict[str, str] = {}
        self._unwanted: set[str] = set()
        self._here = threading.local()

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        job = secrets.token_hex(8)
        self._states[job] = "starting"
        self._line.put((job, payload))
        return job

    def state(self, job: str) -> str:
        return self._states.get(job, "gone")

    def stop(self, job: str) -> None:
        """Quem espera a vez nem começa; no que está rodando, o passo de agora e os próximos recebem um erro `stop`."""
        self._unwanted.add(job)

    def wanted(self) -> Callable[[], bool]:
        """Diz, a qualquer momento, se o que esta thread está fazendo agora ainda interessa."""
        job = getattr(self._here, "job", None)
        return lambda: job not in self._unwanted

    def close(self) -> None:
        for _ in range(JOBS):
            self._line.put(None)

    def run_next(self, work: Callable[[Mapping[str, Any]], None]) -> None:
        """Espera um job e faz. Depois de `close`, volta sem fazer nada."""
        if (taken := self._line.get()) is None:
            return
        job, payload = taken
        end = "failed"
        try:
            if job not in self._unwanted:
                self._here.job, self._states[job] = job, "running"
                work(payload)
                end = "done"
        finally:
            self._states[job] = end


class _Code:
    """`Code` para o motor: cada passo no seu processo preso, menos o que precisa de navegador."""

    def __init__(self, sandbox: Sandboxed, place: Place, computers: Computers | None, pipeline: Callable[[], Pipeline]):
        self._sandbox, self._place, self._computers, self._pipeline = sandbox, place, computers, pipeline

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        node, pipeline = job["node"], self._pipeline()
        here = next((one for one in pipeline.nodes if one.id == node["id"]), None)
        if here and here.runs == "browser":
            yield from self._computers({**job, "pipeline": pipeline.name}, self._place.jobs.wanted()) if self._computers else [_stop(NO_COMPUTER)]
            return
        if job.get("app") == "sqlite":
            tables = self._place.info["tables"]
            file = node["config"].get("file") or tables  # sem arquivo, são as tabelas deste lugar
            if file != tables:  # o sandbox já não deixaria, mas com um erro que parece defeito do conector
                yield _stop(f"A pipeline on this Mac only uses its own tables, so it cannot open {file}. Leave the file empty to use them.")
                return
            job = {**job, "node": {**node, "config": {**node["config"], "file": file}}}
        yield from self._sandbox.run(job, self._place.jobs.wanted(), near=self._near(pipeline, here))

    def _near(self, pipeline: Pipeline, node: Node | None) -> str:
        """O endereço que a PESSOA digitou na conexão deste nó, quando é um banco ou uma caixa de e-mail: pode ser um da rede dela. Vem do cofre,
        nunca do pedido: ali há o que um agente escreveu."""
        connector = pipeline.connectors.get(node.connector or "") if node else None
        if not node or not node.connection or not connector or connector.kind not in ("database", "mail"):
            return ""
        return (self._place.secrets.get(node.connection) or {}).get("dial", "")


def _stop(text: str) -> dict[str, Any]:
    return {"error": {"kind": "stop", "text": text, "after": None, "requests": []}}


def slept() -> float:
    """Segundos que este Mac dormiu desde que foi ligado. Um destes relógios conta o sono e o outro não. Os dois são crus: o `CLOCK_MONOTONIC` é
    acertado pela internet e se afasta segundos por mês."""
    awake = time.clock_gettime(time.CLOCK_UPTIME_RAW)
    return time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - awake


@contextlib.contextmanager
def only_one(name: str, path: Path) -> Iterator[None]:
    """Um serviço por pipeline. O macOS solta a trava sozinho quando o processo morre."""
    with path.open("ab") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PlaceError(f"{name} is already running on this Mac.") from None
        yield
