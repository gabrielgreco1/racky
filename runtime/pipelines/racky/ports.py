"""Contratos que cada lugar (AWS, Google Cloud, Azure, Mac) cumpre para o motor rodar igual em todos.

Um pipeline roda inteiro em UM lugar. O motor (`racky.engine`) só conhece estes contratos, nunca um serviço de nuvem. Os textos de
erro daqui podem chegar à tela: são em inglês, curtos e sem valor de segredo.

Regras que valem para toda implementação:
- `key` usa só `[A-Za-z0-9._:/@=+-]` e tem no máximo 512 caracteres. Quem precisar de um id qualquer passa por `safe_key`.
- Lista sai em ordem CRESCENTE de `key`. Para "mais novo primeiro" o motor grava com `newest_first_key`.
- Um documento do State é gravado com `put` ou com `add`, nunca com os dois.
- Erro que passa sozinho (rede, 429, 5xx) vira `Unavailable`. Erro que não passa sozinho vira `PlaceError` com o motivo.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class PlaceError(Exception):
    """O lugar recusou e tentar de novo não resolve (sem permissão, recurso que não existe, pedido inválido)."""


class Unavailable(PlaceError):
    """O lugar não respondeu agora (rede, limite por segundo, 5xx). `retry_after` em segundos, quando ele disse."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class Conflict(PlaceError):
    """O documento mudou (ou já existia) desde a leitura. Quem chamou lê de novo e decide."""


class _Mark:
    def __init__(self, name: str):
        self._name = name

    def __repr__(self) -> str:
        return self._name


ANY = _Mark("ANY")        # grava por cima, exista ou não
ABSENT = _Mark("ABSENT")  # grava só se ainda não existe


@dataclass(frozen=True, slots=True)
class FileInfo:
    key: str
    size: int
    modified: float  # segundos desde 1970


@dataclass(frozen=True, slots=True)
class Doc:
    key: str
    data: dict[str, Any]
    version: str  # muda a cada gravação; opaco


@dataclass(slots=True)
class Message:
    """Uma mensagem entregue pela fila. `handle` é do lugar (receipt da SQS, ackId do Pub/Sub, linha do SQLite)."""

    id: str
    body: dict[str, Any]
    handle: Any = None
    deliveries: int = 1  # quantas vezes ela já foi entregue, contando também quando foi gravada de novo para esperar


@dataclass(frozen=True, slots=True)
class Depth:
    waiting: int
    working: int
    dead: int


@runtime_checkable
class Files(Protocol):
    """Arquivos: S3, Cloud Storage, Blob Storage ou uma pasta."""

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        """Grava o arquivo inteiro. Com `if_absent`, devolve False (sem gravar) quando ele já existe."""

    def get(self, key: str) -> bytes | None:
        """O conteúdo, ou None quando não existe."""

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        """Até `limit` arquivos com o prefixo, depois de `after`."""

    def delete(self, keys: Iterable[str]) -> None:
        """Apaga. O que não existe não é erro."""


@runtime_checkable
class State(Protocol):
    """Documentos pequenos (até 300 KB) por (`part`, `key`): DynamoDB, Firestore, Table Storage ou SQLite.

    É o que segura "já vi este evento", cursores, travas, contadores, corridas e o que está esperando conserto.
    """

    def get(self, part: str, key: str) -> Doc | None: ...

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        """Grava e devolve a versão nova. `expect` é ANY, ABSENT ou a versão lida; fora disso lança `Conflict`."""

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        """Soma em campos numéricos sem perder soma concorrente; cria o documento se faltar. Devolve o documento depois da soma."""

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        """Apaga; o que não existe não é erro. Com versão em `expect`, lança `Conflict` se mudou."""

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        """Documentos com `after` < key <= `until`, em ordem crescente."""

    def tidy(self, now: float) -> int:
        """Apaga o que venceu, onde o lugar não faz isso sozinho. Documento vencido nunca aparece em `get` nem em `list`."""


@runtime_checkable
class Queue(Protocol):
    """A fila do pipeline. `send` só volta quando TODAS as mensagens estão guardadas; se uma não ficou, lança."""

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        """`delay` em segundos. Corpo grande demais para a fila vai para `Files` e a fila leva o endereço (transparente)."""

    def receive(self, limit: int, lease: int) -> list[Message]:
        """Pega mensagens por `lease` segundos. Onde a nuvem entrega sozinha (Lambda, Functions) só os testes usam."""

    def ack(self, message: Message) -> None:
        """Pronto: a mensagem não volta."""

    def retry(self, message: Message, delay: int) -> None:
        """Devolve para tentar de novo depois de `delay` segundos. `deliveries` continua de onde estava, e a fila só desiste depois de 20: quem
        decide segurar é o motor, bem antes."""

    def depth(self) -> Depth: ...

    def dead(self, limit: int) -> list[Message]:
        """Mensagens que o lugar desistiu de entregar (o processo morreu várias vezes no meio). Só leitura."""

    def redrive(self, limit: int) -> int:
        """Põe as mortas de volta na fila. Devolve quantas."""


@runtime_checkable
class Secrets(Protocol):
    """Credenciais do pipeline: Parameter Store, Secret Manager, Key Vault ou o cofre do Racky. Um documento por conexão, de até 64 KB.

    Onde vários pipelines dividem as mesmas credenciais (o Mac), há também `turn(name)`: um `with` que dá True a quem pode renovar aquela conexão
    agora e False a quem chegou depois, seja de outro pipeline ou de outro processo.
    """

    def get(self, name: str) -> dict[str, Any] | None: ...

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        """Usado quando um app troca o token de renovação a cada uso. Grava ANTES de usar o token novo."""


@runtime_checkable
class Jobs(Protocol):
    """O que não cabe na função: passo longo ou navegador (Fargate, Cloud Run job, Container Apps job, processo ou computador)."""

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        """Começa e devolve o id do job."""

    def state(self, job: str) -> str:
        """starting, running, done, failed ou gone."""

    def stop(self, job: str) -> None: ...


@dataclass(slots=True)
class Place:
    """Tudo que o motor usa de um lugar."""

    name: str  # aws, gcp, azure ou mac
    pipeline: str
    files: Files
    state: State
    queue: Queue
    secrets: Secrets
    jobs: Jobs | None = None
    info: dict[str, Any] = field(default_factory=dict)  # o que a tela mostra: conta, região, endereços


_UNSAFE = re.compile(r"[^A-Za-z0-9._:/@=+-]")


def safe_key(text: str, limit: int = 200) -> str:
    """Um id de fora (de um app, de um e-mail) como chave: igual quando já serve, com resumo SHA-256 quando não serve."""
    clean = _UNSAFE.sub("_", text)
    if clean == text and 0 < len(text) <= limit:
        return text
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return f"{clean[: limit - 33]}.{digest}"


_LAST = 9_999_999_999_999


def newest_first_key(at: float, id: str) -> str:
    """Chave que põe o mais novo primeiro numa lista crescente. `at` em segundos desde 1970."""
    return f"{_LAST - int(at * 1000):013d}-{safe_key(id)}"


def key_time(key: str) -> float:
    """O instante (segundos) de uma chave feita por `newest_first_key`."""
    return (_LAST - int(key[:13])) / 1000
