"""O `az` da pessoa e o que se faz com o login dela: rodar comando, ler a assinatura e abrir o `Place` de um pipeline que já existe."""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from racky.places.azure import fix, ports
from racky.places.azure.arm import Arm
from racky.places.azure.listing import Person
from racky.places.azure.names import address
from racky.places.azure.sign import MANAGEMENT, Signer, ask_az, signed_in
from racky.places.base import Account, Approval, Command, CommandFailed, Deployment, NotApproved, Plan
from racky.ports import Place, PlaceError


@dataclass
class Session:
    az: Command
    addresses: Callable[[str, str], ports.Addresses] = ports.Addresses.of
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    signers: dict[str, Signer] = field(default_factory=dict)  # um por assinatura
    arms: dict[str, Arm] = field(default_factory=dict)

    @contextlib.contextmanager
    def allowed(self, plan: Plan, approval: Approval) -> Iterator[Session]:
        """Uma sessão que pode mudar a conta, só para este plano e só dentro do bloco. A de sempre continua sem poder.

        Ela não herda nenhum token: a pessoa pode ter entrado com outra conta depois do plano, e quem o `az` usaria agora é essa."""
        az = dataclasses.replace(self.az)
        with az.allowed(plan, approval):
            new = dataclasses.replace(self, az=az, signers={}, arms={})
            try:
                same = new.person(plan.account).id == plan.facts["person"]["id"]
            except CommandFailed:  # a conta de agora não alcança esta assinatura
                same = False
            if not same:
                raise NotApproved(f"Azure is signed in with another account now. Sign in as {plan.facts['person']['name']}, or make a new plan.")
            yield new

    def run(self, *arguments: str, account: str, **options: Any) -> Any:
        """Todo comando diz a assinatura: a padrão da pessoa pode ser outra."""
        return ask_az(self.az, *arguments, "--subscription", account, **options)

    def signer(self, account: str) -> Signer:
        if account not in self.signers:
            self.signers[account] = Signer(signed_in(self.az, account), self.now)
        return self.signers[account]

    def arm(self, account: str) -> Arm:
        if account not in self.arms:
            self.arms[account] = Arm(self.addresses("", "").management, self.signer(account).bearer(MANAGEMENT), account)
        return self.arms[account]

    def person(self, account: Account) -> Person:
        """Quem está logado, lido do próprio token: assim não é preciso perguntar nada ao diretório da empresa."""
        try:
            middle = self.signer(account.id).token(MANAGEMENT).split(".")[1]
            said = json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)))
            return Person(said["oid"], "ServicePrincipal" if said.get("idtyp") == "app" else "User", account.person)
        except (ValueError, LookupError):
            raise PlaceError("Azure gave a sign-in Racky does not understand.") from None

    def connect(self, deployment: Deployment) -> Place:
        names, account = deployment.names, deployment.account.id
        queues = self.addresses(names["queues"], "").queue if "queues" in names else ""
        return ports.place(deployment.pipeline, self.addresses(names["storage"], names["vault"]), self.signer(account),
                           job=address(account, names, "job") if "job" in names else "", fixes=queues,
                           version=deployment.version, now=self.now,
                           info={"address": deployment.address, "region": deployment.region})


# Os dois jeitos do `az` de escrever um erro que tem outro dentro: JSON, às vezes dentro de outro JSON, e uma linha "Message:" por erro.
_INNER = (re.compile(r'\\*"[Mm]essage\\*"\s*:\s*\\*"(.+?)\\*"\s*[,}]'), re.compile(r"^\s*Message: (.+)$", re.M))


def reason(error: PlaceError) -> str:
    """A frase mais de dentro do erro do Azure: a de fora só diz que algo falhou. Sempre uma frase inteira, com ponto no fim."""
    text = str(error)
    if isinstance(error, CommandFailed):
        lines = error.said.strip().splitlines() or [f"{error.args[0]}"]
        first = next((line.removeprefix("ERROR: ") for line in lines if line.startswith("ERROR: ")), lines[-1])
        text = next((found[-1] for found in (inner.findall(error.said) for inner in _INNER) if found), first)
    text = " ".join(text.split())
    text = text if len(text) <= 400 else f"{text[:397]}..."
    return text if text.endswith((".", "!", "?")) else f"{text}."
