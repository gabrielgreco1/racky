"""O `gcloud` da pessoa e o que se faz com o login dela: perguntar, mudar a conta depois do sim e abrir o `Place` de um pipeline.

Perguntar é por HTTP, que diz exatamente o que existe e o que não existe. Mudar é pelo `gcloud`, um comando de cada vez, e só um que esteja
escrito, letra por letra, no plano que a pessoa aprovou.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import re
import shlex
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TypeVar

from racky.places.base import Account, Approval, Command, CommandFailed, Deployment, NotApproved, Plan, Say, SignInNeeded
from racky.places.gcp import ports
from racky.places.gcp.api import Google, Refused
from racky.places.gcp.token import of_person, signed_in
from racky.ports import Place, PlaceError, Unavailable

# Ele nunca pergunta nada nem instala nada: na dúvida, para com um erro.
GCLOUD = {"CLOUDSDK_CORE_DISABLE_PROMPTS": "1", "CLOUDSDK_CORE_SHOULD_PROMPT_TO_ENABLE_API": "false",
          "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true", "CLOUDSDK_SURVEY_DISABLE_PROMPTS": "true"}
COMMANDS = "commands.txt"  # em `Plan.files`: tudo o que vai rodar, na ordem
CHANGED = "Something changed in your account after this plan was made. Review it again."
PATIENCE = 600  # segundos: uma permissão nova costuma levar dois minutos para valer no Google inteiro, e às vezes sete ou mais
# O que o `gcloud` escreve quando o problema passa sozinho: um serviço recém-ligado, uma conta ou permissão que ainda não chegou a todo lugar,
# duas mudanças ao mesmo tempo, um tropeço do Google.
_PASSES = re.compile(r"SERVICE_DISABLED|has not been used|PERMISSION_DENIED|not authorized|not have permission|does not exist|NOT_FOUND|"
                     r"not found|ABORTED|concurrent policy changes|UNAVAILABLE|INTERNAL|DEADLINE_EXCEEDED|RESOURCE_EXHAUSTED|"
                     r"retry in \d+ seconds|HTTPError (403|404|429|5\d\d)")
_NOISE = re.compile(r"\s*This command is authenticated .*?(property|variable)\b\.?|^- '@type'.*", re.DOTALL | re.MULTILINE)
One = TypeVar("One")
Other = TypeVar("Other")


@dataclass(frozen=True, slots=True)
class Order:
    """Um comando do `gcloud` que muda a conta. O texto dele é o que a pessoa lê, e dá para colar num terminal."""

    arguments: tuple[str, ...]
    stdin: str = ""         # o arquivo do plano que vai pela entrada
    timeout: float = 300.0

    def __str__(self) -> str:
        return shlex.join(["gcloud", *self.arguments]) + (f" < {self.stdin}" if self.stdin else "")


def ordering(project: str, person: str) -> Callable[..., Order]:
    """Todo comando diz o projeto e a pessoa: os que o `gcloud` usa por padrão podem ser outros."""
    def order(*arguments: str, stdin: str = "", timeout: float = 300) -> Order:
        return Order((*arguments, f"--project={project}", f"--account={person}", "--quiet"), stdin, timeout)
    return order


@dataclass
class Session:
    gcloud: Command
    addresses: Mapping[str, str] = field(default_factory=dict)
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    approved: frozenset[str] = frozenset()
    googles: dict[tuple[str, str], Google] = field(default_factory=dict)

    @contextlib.contextmanager
    def allowed(self, plan: Plan, approval: Approval) -> Iterator[Session]:
        """Uma sessão que pode mudar a conta, só dentro deste bloco, só com o que está neste plano e só com o login de quem o viu. A de sempre
        continua sem poder."""
        gcloud = dataclasses.replace(self.gcloud)
        with gcloud.allowed(plan, approval):
            person = self.person()
            if person != plan.account.person:
                raise NotApproved(f"This plan is for {plan.account.person}, and the sign-in of Google Cloud is now {person}. Review it again.")
            yield dataclasses.replace(self, gcloud=gcloud, approved=frozenset(plan.files[COMMANDS].splitlines()))

    def person(self) -> str:
        """Quem está com o login ativo no `gcloud`."""
        person = signed_in(self.gcloud.run, "auth", "list", "--filter=status:ACTIVE", "--format=value(account)", "--quiet").strip()
        if not person:
            raise SignInNeeded("Sign in to Google Cloud.", [self.gcloud.program, "auth", "login"])
        return person

    def google(self, account: Account) -> Google:
        """Todo pedido diz a pessoa e o projeto: os que o `gcloud` usa por padrão podem ser outros."""
        who = account.person, account.id
        if who not in self.googles:
            token = of_person(self.gcloud, account.person, self.now)
            self.googles[who] = Google(token, self.addresses, account.id, sleep=self.sleep)
        return self.googles[who]

    def check(self, orders: Iterable[Order]) -> None:
        """Antes do primeiro comando: descobrir no meio que falta um sim deixaria metade criada."""
        if any(str(order) not in self.approved for order in orders):
            raise NotApproved(CHANGED)

    def change(self, order: Order, stdin: str = "") -> None:
        self.check([order])
        signed_in(self.gcloud.run, *order.arguments, stdin=stdin, changes=True, timeout=order.timeout)

    def patiently(self, step: Callable[[], One], say: Say, until: float = 0) -> One:
        """Repete por alguns minutos o que passa sozinho. `until`: a hora de desistir, quando vários passos dividem a mesma paciência."""
        until, wait = until or self.now() + PATIENCE, 5
        while True:
            try:
                return step()
            except PlaceError as error:
                if not _passes(error) or self.now() + wait > until:
                    raise
                say(f"{reason(error)} This usually passes by itself. Trying again in {wait} seconds.")
            self.sleep(wait)
            wait = min(30, wait * 2)

    def connect(self, deployment: Deployment) -> Place:
        return ports.place(self.google(deployment.account), deployment.pipeline, deployment.names, deployment.version, now=self.now)


def _passes(error: PlaceError) -> bool:
    if isinstance(error, CommandFailed):
        return bool(_PASSES.search(error.said))
    return isinstance(error, Unavailable) or isinstance(error, Refused) and error.status in (403, 404)


def together(google: Google, ask: Callable[[One], Other], things: Iterable[One], width: int = 8) -> list[Other]:
    """Várias perguntas ao mesmo tempo, com as respostas na ordem das perguntas. Cada thread fecha no fim a conexão que abriu."""
    things = list(things)
    found: dict[int, Other] = {}
    left = iter(range(len(things)))

    def some() -> None:
        try:
            for place in left:
                found[place] = ask(things[place])
        finally:
            google.close()

    with ThreadPoolExecutor(width) as pool:
        for one in [pool.submit(contextvars.copy_context().run, some) for _ in range(min(width, len(things)))]:
            one.result()
    return [found[place] for place in range(len(things))]


def reason(error: PlaceError) -> str:
    """O que o Google disse, sem o nome do comando na frente nem os detalhes técnicos depois. Termina com ponto."""
    said = str(error)
    if isinstance(error, CommandFailed):
        parts = re.split(r"^ERROR: (?:\(gcloud[\w.-]*\) )?", error.said, flags=re.MULTILINE)
        said = _NOISE.sub("", parts[min(1, len(parts) - 1)])  # quando há dois erros, o primeiro diz o motivo
    said = " ".join(said.split())[:400].rstrip(" .")
    return f"{said}." if said else "Google Cloud did not say why."
