"""O login da pessoa: a ferramenta oficial `aws` com o perfil e a região certos, os erros dela em palavras, e a porta para os dados.

O que cria, muda ou apaga recurso passa pela `aws`, para aparecer na aba Terminal. Segredo, estado, arquivos e registros passam por
`Access`, com a credencial curta que a própria `aws` dá: assim nenhum segredo vira argumento nem arquivo.
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, TypeVar

from racky.places.aws import ports
from racky.places.aws.api import Access
from racky.places.aws.sign import on_this_mac, sign_in
from racky.places.base import Account, Approval, Command, CommandFailed, Deployment, Plan
from racky.ports import Place, PlaceError, Unavailable

HOME = "us-east-1"  # a região que toda conta tem ligada; a tabela de preços que usamos também é a dela
QUIET = {"AWS_PAGER": "", "AWS_CLI_AUTO_PROMPT": "off"}  # a ferramenta não pode parar para perguntar nada
_REFUSED = re.compile(r"An error occurred \(([\w.]+)\) when calling the (\w+) operation[^:]*: (.*)")
_SIGNED_OUT = re.compile(r"ExpiredToken|InvalidClientTokenId|UnrecognizedClient|Unable to locate credentials|oken .*expired|"
                         r"ession .*(expired|invalid)|aws (sso )?login")
_NO_NETWORK = re.compile(r"Could not connect|Connection was closed|(Connect|Read) timeout|Failed to establish")
T = TypeVar("T")


class Refusal(PlaceError):
    """A AWS entendeu o comando e recusou. `kind` é o nome do erro dela."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Cli:
    """A `aws` numa conta e região. Todo comando diz as duas: as padrão da pessoa podem ser outras."""

    command: Command
    profile: str
    region: str

    def ask(self, *arguments: str, changes: bool = False, timeout: float | None = None) -> Any:
        where = ["--region", self.region, "--output", "json"]
        try:
            return self.command.json(*arguments, "--profile", self.profile, *where, changes=changes, timeout=timeout)
        except CommandFailed as error:
            raise self._plain(error) from error

    def sign_ins(self, pipeline: str) -> list[str]:
        """Os logins deste pipeline guardados no Parameter Store com o nosso rótulo. Só os nomes: o valor não é lido."""
        folder = f"/racky/{pipeline}/"
        found = self.ask("ssm", "describe-parameters", "--parameter-filters", f"Key=Name,Option=BeginsWith,Values={folder}",
                         f"Key=tag:racky-pipeline,Values={pipeline}")["Parameters"]
        return sorted(one["Name"].removeprefix(folder) for one in found)

    def erase_sign_ins(self, pipeline: str, names: Sequence[str]) -> None:
        for start in range(0, len(names), 10):  # a AWS só aceita dez por vez
            some = [f"/racky/{pipeline}/{name}" for name in names[start:start + 10]]
            self.ask("ssm", "delete-parameters", "--names", *some, changes=True)

    def _plain(self, error: CommandFailed) -> PlaceError:
        if _SIGNED_OUT.search(error.said):
            return sign_in(self.command, self.profile)
        if _NO_NETWORK.search(error.said):
            return Unavailable("This Mac could not reach AWS.")
        found = _REFUSED.search(error.said)
        if not found:
            return error
        kind, operation, text = found.groups()
        return Refusal(kind, f"AWS refused {operation}: {text.strip()[:400]}")


@dataclass
class Session:
    aws: Command
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    _doors: dict[tuple[str, str], Access] = field(default_factory=dict)

    def allowed(self, plan: Plan, approval: Approval) -> Session:
        """Uma sessão que pode mudar a conta, e só para este plano. A de sempre continua sem poder."""
        aws = dataclasses.replace(self.aws)
        aws.allow(plan, approval)
        return dataclasses.replace(self, aws=aws)

    def cli(self, account: Account, region: str) -> Cli:
        return Cli(self.aws, account.choice, region)

    def owner(self, account: Account) -> None:
        """O perfil ainda é da conta que a pessoa viu? Um perfil pode passar a apontar para outra."""
        found = self.cli(account, HOME).ask("sts", "get-caller-identity")["Account"]
        if found != account.id:
            raise PlaceError(f"The AWS profile {account.choice} is now in the account {found}, not {account.id}. Choose the account again.")

    def access(self, account: Account, region: str) -> Access:
        """Uma por conta e região, para não pedir a credencial a cada olhada."""
        key = account.choice, region
        if key not in self._doors:
            endpoint = self.aws.env.get("AWS_ENDPOINT_URL", "")
            self._doors[key] = Access(on_this_mac(self.aws, account.choice), region, endpoint, sleep=self.sleep)
        return self._doors[key]

    def place(self, deployment: Deployment) -> Place:
        _finished(deployment)
        info = {"address": deployment.address, "region": deployment.region, "version": deployment.version, "parallel": 4}
        access = self.access(deployment.account, deployment.region)
        return ports.place(access, deployment.pipeline, deployment.names, now=self.now, info=info)

    def call(self, deployment: Deployment, function: str, payload: Mapping[str, Any]) -> Any:
        """Roda uma função do pipeline agora e devolve o que ela respondeu."""
        _finished(deployment)
        access = self.access(deployment.account, deployment.region)
        url = f"{access.address('lambda')}/2015-03-31/functions/{deployment.names[function]}/invocations"
        response = access.ask("Invoke", "lambda", "POST", url, json=payload, timeout=90.0)
        said = response.json()
        if "x-amz-function-error" in response.headers:
            raise PlaceError(f"{deployment.names[function]} stopped on an error: {said.get('errorMessage') or said.get('errorType')}")
        return said


def _finished(deployment: Deployment) -> None:
    if "work" not in deployment.names:
        raise PlaceError("Creating this pipeline did not finish. Plan it again to go on.")


def together(asks: Sequence[Callable[[], T]]) -> list[T]:
    """As perguntas ao mesmo tempo, porque cada comando da `aws` leva um segundo só para abrir. As respostas vêm na ordem dos pedidos."""
    with ThreadPoolExecutor(max(1, min(8, len(asks)))) as pool:
        return [answer.result() for answer in [pool.submit(ask) for ask in asks]]


def sentence(error: Exception) -> str:
    """O erro pronto para vir outra frase depois: o texto que a AWS manda quase nunca termina em ponto."""
    text = str(error).rstrip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def body_of(given: Any) -> dict[str, Any]:
    """Um documento que a `aws` às vezes devolve já aberto e às vezes como texto."""
    return json.loads(given) if isinstance(given, str) else given
