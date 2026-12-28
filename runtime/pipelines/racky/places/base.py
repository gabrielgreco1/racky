"""O que todo lugar oferece para CRIAR um pipeline: ver a conta, planejar, criar, pausar, apagar e ler o que está rodando.

A regra que nenhuma implementação quebra: só `create` e `remove` mudam alguma coisa na conta, e os dois exigem um `Approval` com o mesmo
`hash` do plano que a pessoa viu. Planejar não escreve nada na conta. Quem aprova é a pessoa, no app ou na página, nunca um agente.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from racky.model import Pipeline
from racky.ports import Place, PlaceError

Say = Callable[[str], None]            # uma frase curta por passo: aparece na aba Terminal enquanto cria
Save = Callable[["Deployment"], None]  # grava o registro ANTES e DEPOIS de cada recurso: o app pode fechar no meio


# Quem quer saber de cada comando que roda nesta linha de trabalho: a aba Terminal do plano que está andando
heard: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar("racky-command", default=None)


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
    version: str                  # do código que vai rodar, 12 letras: é a que a tela mostra
    items: tuple[Item, ...]       # um por recurso, por conexão copiada para lá e por endereço aberto para a internet
    cost: str                     # "Under US$ 1 a month"
    warnings: tuple[str, ...] = ()
    does: str = "create"          # create (cria ou atualiza), code (só troca o código) ou remove
    files: Mapping[str, str] = field(default_factory=dict)  # molde e parâmetros, sem segredo: a pessoa pode ler, e `create` usa estes
    facts: Mapping[str, Any] = field(default_factory=dict)  # do lugar. Nada de hora nem de sorteio: plano igual tem que dar `hash` igual
    code: str = ""                # SHA-256 inteiro do pacote congelado (`package.digest`)
    steps: tuple[Mapping[str, str], ...] = ()  # o que só a pessoa pode fazer: {"text", "title" (o que o botão diz), "url"}

    @property
    def hash(self) -> str:
        """Muda se mudar qualquer coisa que a pessoa viu ou que será usada para criar."""
        return hashlib.sha256(json.dumps(asdict(self), separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Approval:
    """O sim de uma pessoa a UM plano, para usar uma vez. Quem cria este objeto é só `control/approvals.py`."""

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
    state: str = "ready"                                   # creating, ready ou removing: fora de ready, a tela oferece continuar ou apagar
    things: tuple[Mapping[str, str], ...] = ()             # o que Racky criou: {"kind", "name", "id", "state": "making" ou "made"}
    code: str = ""                                         # SHA-256 inteiro do pacote que está no ar


class Deployer(Protocol):
    place: str

    def accounts(self) -> list[Account]:
        """As contas que a ferramenta oficial conhece neste Mac. Só lê. Lança `SignInNeeded`."""

    def found(self, account: Account) -> list[Thing]:
        """Bancos, buckets e filas que já existem na conta."""

    def running(self, account: Account) -> list[Deployment]:
        """Pipelines nossos que já estão nesta conta, pelo rótulo e pela cópia do registro em `racky/deployment.json`: é como outro Mac os assume."""

    def content(self, pipeline: Pipeline) -> dict[str, bytes]:
        """O pacote inteiro como roda lá, com os pacotes de `requirements.txt` já prontos: é ele que o plano congela e que um conserto publica
        (`swap.publish`), e `package.digest` dele é `Plan.code`. Lido de novo de uma cópia, sai igual. Um lugar sem isto usa `package.files`."""

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        """A lista exata do que será criado ou mudado. Não escreve nada na conta, nem um bucket, nem um change set."""

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save) -> Deployment:
        """Cria ou atualiza. `pipeline` vem da cópia congelada do plano; confere `package.digest` e quem está logado antes do primeiro comando.
        `secrets`: um documento por conexão. Se falhar no meio, desfaz o que dá e lança `Unfinished` com o que ficou."""

    def connect(self, deployment: Deployment) -> Place:
        """O mesmo `Place` do motor, usado daqui do Mac com o login da pessoa: é assim que as telas leem o que está rodando."""

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Para ou volta a TRABALHAR, sem apagar. O endereço nunca fecha nem responde erro: app que recebe erro desliga o webhook."""

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        """O que sai da conta. `data=False` guarda tabela e arquivos."""

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say, save: Save) -> list[Item]:
        """Apaga o que está no plano e devolve o que AINDA está lá, conferido na conta. Lista vazia: não sobrou nada."""

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        """Erros que o motor não conseguiu registrar (não subiu, faltou memória), lidos do log da nuvem. `where` pode ser `@think`
        ou `@judge`."""


class Unfinished(PlaceError):
    """Parou no meio. `deployment` é o que já existe: com ele dá para planejar de novo e continuar, ou apagar. O motivo: `__cause__`."""

    def __init__(self, message: str, deployment: Deployment):
        super().__init__(message)
        self.deployment = deployment


class CommandFailed(PlaceError):
    def __init__(self, program: str, code: int, said: str):
        self.code, self.said = code, said
        super().__init__(f"{program} stopped: {said.strip().splitlines()[-1][:400] if said.strip() else f'code {code}'}")


@dataclass
class Command:
    """A ferramenta oficial da nuvem (`aws`, `gcloud`, `az`), com o login da pessoa.

    Nunca recebe segredo em argumento: use `stdin` ou um arquivo 0600. Cada chamada fica em `ran`, para a aba Terminal mostrar o que foi
    feito de verdade. `changes=True` marca comando que muda a conta: fora de `with command.allowed(plan, approval):` ele nem roda.
    """

    program: str
    env: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 120.0
    ran: list[dict[str, Any]] = field(default_factory=list)
    _allowed: bool = False

    @contextlib.contextmanager
    def allowed(self, plan: Plan, approval: Approval) -> Iterator[None]:
        """Vale só dentro do bloco: horas depois, o mesmo objeto não apaga nada."""
        approval.check(plan)
        self._allowed = True
        try:
            yield
        finally:
            self._allowed = False

    def run(self, *arguments: str, stdin: str | None = None, changes: bool = False, timeout: float | None = None, ok: Sequence[int] = (0,)) -> str:
        if changes and not self._allowed:
            raise NotApproved(f"{self.program} {' '.join(arguments[:3])} changes the account and nobody approved it.")
        started = time.time()
        try:
            done = subprocess.run([self.program, *arguments], input=stdin or "", capture_output=True, text=True, timeout=timeout or self.timeout,
                                  env={**os.environ, **self.env})
        except FileNotFoundError:
            cloud = {"aws": "AWS", "gcloud": "Google Cloud", "az": "Azure"}.get(name := os.path.basename(self.program))
            raise PlaceError(f"The {cloud} tool is not installed on this Mac. Install it in Connections." if cloud else f"{name} is not installed on this Mac.") from None
        except subprocess.TimeoutExpired:
            raise PlaceError(f"{self.program} {' '.join(arguments[:3])} took too long.") from None
        self.ran.append({"command": [self.program, *arguments], "code": done.returncode, "at": started, "seconds": round(time.time() - started, 2), "changes": changes})
        if tell := heard.get():
            tell(self.ran[-1])
        if done.returncode not in ok:
            raise CommandFailed(self.program, done.returncode, done.stderr or done.stdout)
        return done.stdout

    def json(self, *arguments: str, **options: Any) -> Any:
        said = self.run(*arguments, **options)
        try:
            return json.loads(said) if said.strip() else None
        except ValueError:
            raise PlaceError(f"{self.program} {' '.join(arguments[:3])} gave an answer Racky does not understand.") from None
