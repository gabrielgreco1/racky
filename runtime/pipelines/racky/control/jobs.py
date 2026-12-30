"""Trabalho que demora mais que um pedido: um teste, um plano, uma página aberta no navegador.

Nenhum pedido passa de 45 s. O que passa segue aqui, e o MESMO pedido feito de novo volta a esperar pelo mesmo trabalho em vez de começar outro.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

KEEP = 600.0     # segundos que um resultado espera alguém vir buscar
PATIENCE = 40.0  # segundos que um pedido espera antes de dizer "still working"
log = logging.getLogger("racky.jobs")


class Job:
    def __init__(self, key: str, work: Callable[[Job], Any], done: Callable[[Job], None]):
        self.key, self.said, self.ended = key, "", 0.0
        self._work, self._done = work, done
        self._value: Any = None
        self._error: BaseException | None = None
        self._over = threading.Event()
        threading.Thread(target=self._run, name=f"racky-job-{key[:40]}", daemon=True).start()

    def say(self, text: str) -> None:
        """O que está fazendo agora: quem volta a perguntar lê isto."""
        self.said = text

    def wait(self, seconds: float = PATIENCE) -> bool:
        """True quando acabou."""
        return self._over.wait(seconds)

    def result(self) -> Any:
        """O que `work` devolveu, ou o erro dele. Só depois de `wait` dizer que acabou."""
        assert self._over.is_set()
        if self._error:
            raise self._error
        return self._value

    def _run(self) -> None:
        try:
            self._value = self._work(self)
        except Exception as error:
            self._error = error
            log.info("%s stopped: %s", self.key, error)
        self.ended = time.monotonic()
        self._over.set()
        self._done(self)


class Jobs:
    """`done` é chamado quando um trabalho acaba, com ou sem erro."""

    def __init__(self, done: Callable[[Job], None] = lambda job: None):
        self._jobs: dict[str, Job] = {}
        self._done = done
        self._lock = threading.Lock()

    def do(self, key: str, work: Callable[[Job], Any]) -> Job:
        """O trabalho com este nome: o que já anda, o que acabou e ninguém buscou, ou um novo."""
        with self._lock:
            self._sweep()
            job = self._jobs.get(key)
            if job is None:
                job = self._jobs[key] = Job(key, work, self._done)
            return job

    def get(self, key: str) -> Job | None:
        with self._lock:
            self._sweep()
            return self._jobs.get(key)

    def take(self, job: Job) -> Any:
        """Busca o resultado, uma vez: o próximo `do` com este nome começa de novo."""
        with self._lock:
            if self._jobs.get(job.key) is job:
                del self._jobs[job.key]
        return job.result()

    def _sweep(self) -> None:
        old = time.monotonic() - KEEP
        self._jobs = {key: job for key, job in self._jobs.items() if not job.ended or job.ended > old}
