"""O que todo lugar oferece para CRIAR um pipeline: ver a conta, planejar, criar, pausar, apagar e ler o que está rodando.

A regra que nenhuma implementação quebra: só `create` e `remove` mudam alguma coisa na conta, e os dois exigem um `Approval` com o mesmo
`hash` do plano que a pessoa viu. Planejar só lê. Quem aprova é a pessoa, no app ou na página, nunca um agente.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from racky.model import Pipeline
from racky.ports import Place, PlaceError

Say = Callable[[str], None]  # uma frase curta por passo: aparece na aba Terminal enquanto cria


class NotApproved(PlaceError):
    """Faltou o sim da pessoa, ou o plano mudou depois do sim."""


class SignInNeeded(PlaceError):
    """A ferramenta da nuvem não tem login válido. `command` é o que abre o login oficial dela."""

    def __init__(self, message: str, command: Sequence[str]):
        super().__init__(message)
        self.command = list(command)


@dataclass(frozen=True, slots=True)
class Account:
    """Uma conta em que dá para criar: perfil da AWS, projeto do Google, assinatura do Azure, ou este Mac."""

    place: str
    id: str            # 123456789012, my-project, 0000-...
    name: str          # como a pessoa conhece
    person: str = ""   # quem está logado
    region: str = ""
    choice: str = ""   # o que passar ao comando: nome do perfil, id do projeto, id da assinatura
    problem: str = ""  # o que falta para poder criar aqui; vazio = pronta


@dataclass(frozen=True, slots=True)
class Thing:
    """Algo que já existe na conta e dá para usar num pipeline: banco, bucket, fila."""

    logo: str
    title: str
    text: str       # "Postgres on RDS"
    connector: str  # postgres, s3, ...
    config: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Item:
    """Uma linha da tabela "Will create"."""

    logo: str              # aws_lambda
    service: str           # Lambda
    name: str              # racky-hotel-prices-work
    detail: str            # Runs the 4 short steps
    change: str = "create"  # create, update, replace, delete, keep
    public: bool = False   # aceita chamada de fora
    keeps: bool = False    # ao apagar: tem dado dentro


@dataclass(frozen=True, slots=True)
class Plan:
    place: str
    pipeline: str
    account: Account
    region: str
    version: str                  # do código que vai rodar
    items: tuple[Item, ...]
    cost: str                     # "Under US$ 1 a month"
    warnings: tuple[str, ...] = ()
    does: str = "create"          # create ou remove
    files: Mapping[str, str] = field(default_factory=dict)  # molde e parâmetros, sem segredo: a pessoa pode ler
    facts: Mapping[str, Any] = field(default_factory=dict)  # do lugar: nome do change set, id do plano

    @property
    def hash(self) -> str:
        """Muda se mudar qualquer coisa que a pessoa viu ou que será criada."""
        seen = [self.place, self.pipeline, self.account.id, self.region, self.version, self.does, self.cost, list(self.warnings),
                [[i.service, i.name, i.detail, i.change, i.public, i.keeps] for i in self.items], sorted(self.files.items())]
        return hashlib.sha256(json.dumps(seen, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Approval:
    """O sim de uma pessoa a UM plano. Quem cria este objeto é só `control/approvals.py`."""

    hash: str
    by: str      # app ou web
    at: float

    def check(self, plan: Plan, now: float | None = None) -> None:
        if self.hash != plan.hash:
            raise NotApproved("The plan changed after it was approved. Review it again.")
        if (time.time() if now is None else now) - self.at > 1800:
            raise NotApproved("This approval is older than 30 minutes. Review the plan again.")


@dataclass(frozen=True, slots=True)
class Deployment:
    """O que ficou criado. Guardado em `$RACKY_HOME/pipelines/<name>/deployment.json`, sem segredo."""

    place: str
    pipeline: str
    account: Account
    region: str
    version: str
    at: float
    address: str = ""                                      # endereço público dos webhooks, sem barra no fim
    names: Mapping[str, str] = field(default_factory=dict)  # bucket, fila, tabela, função, job...


class Deployer(Protocol):
    place: str

    def accounts(self) -> list[Account]:
        """As contas que a ferramenta oficial conhece neste Mac. Só lê. Lança `SignInNeeded`."""

    def found(self, account: Account) -> list[Thing]:
        """Bancos, buckets e filas que já existem na conta."""

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        """A lista exata do que será criado ou mudado. Não cria nada."""

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say) -> Deployment:
        """Cria ou atualiza. `secrets`: um documento por conexão. Se falhar no meio, desfaz ou diz exatamente o que ficou."""

    def connect(self, deployment: Deployment) -> Place:
        """O mesmo `Place` do motor, usado daqui do Mac com o login da pessoa: é assim que as telas leem o que está rodando."""

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Para ou volta a receber, sem apagar. O motor também olha `meta/paused`."""

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        """O que sai da conta. `data=False` guarda tabela e arquivos."""

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say) -> None: ...

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        """Erros que o motor não conseguiu registrar (não subiu, faltou memória), lidos do log da nuvem."""


class CommandFailed(PlaceError):
    def __init__(self, program: str, code: int, said: str):
        self.code, self.said = code, said
        super().__init__(f"{program} stopped: {said.strip().splitlines()[-1][:400] if said.strip() else f'code {code}'}")


@dataclass
class Command:
    """A ferramenta oficial da nuvem (`aws`, `gcloud`, `az`), com o login da pessoa.

    Nunca recebe segredo em argumento: use `stdin` ou um arquivo 0600. Cada chamada fica em `ran`, para a aba Terminal mostrar o que foi
    feito de verdade. `changes=True` marca comando que muda a conta: sem `allow()` antes, ele nem roda.
    """

    program: str
    env: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 120.0
    ran: list[dict[str, Any]] = field(default_factory=list)
    _allowed: bool = False

    def allow(self, plan: Plan, approval: Approval) -> None:
        approval.check(plan)
        self._allowed = True

    def run(self, *arguments: str, stdin: str | None = None, changes: bool = False, timeout: float | None = None, ok: Sequence[int] = (0,)) -> str:
        if changes and not self._allowed:
            raise NotApproved(f"{self.program} {' '.join(arguments[:3])} changes the account and nobody approved it.")
        started = time.time()
        try:
            done = subprocess.run([self.program, *arguments], input=stdin or "", capture_output=True, text=True, timeout=timeout or self.timeout,
                                  env={**os.environ, **self.env})
        except FileNotFoundError:
            raise PlaceError(f"{self.program} is not installed on this Mac.") from None
        except subprocess.TimeoutExpired:
            raise PlaceError(f"{self.program} {' '.join(arguments[:3])} took too long.") from None
        self.ran.append({"command": [self.program, *arguments], "code": done.returncode, "at": started, "seconds": round(time.time() - started, 2), "changes": changes})
        if done.returncode not in ok:
            raise CommandFailed(self.program, done.returncode, done.stderr or done.stdout)
        return done.stdout

    def json(self, *arguments: str, **options: Any) -> Any:
        said = self.run(*arguments, **options)
        try:
            return json.loads(said) if said.strip() else None
        except ValueError:
            raise PlaceError(f"{self.program} {' '.join(arguments[:3])} gave an answer Racky does not understand.") from None
