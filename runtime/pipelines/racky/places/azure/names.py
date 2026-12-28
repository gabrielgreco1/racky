"""Os nomes de tudo o que um pipeline tem no Azure. Saem daqui, e não do molde: assim o plano diz o nome exato antes de criar."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Mapping

HEAVY = ("job", "environment")  # só existem quando algum nó é longo ou precisa de navegador
FIX = ("think", "judge", "fix", "queues", "think_identity", "judge_identity")  # só com o conserto na nuvem ligado, e na ordem de apagar
CHECK = "check"                 # a pergunta que `build.py` põe na fila, e onde em State `entry.py` responde
RECORD = "racky/deployment.json"  # em Files: a cópia do registro, por onde outro Mac assume o pipeline
_GUID = uuid.UUID("11fb06fb-712d-4ddd-98c7-e71bbd588830")  # a semente da função `guid()` dos moldes do Azure


def names(subscription: str, pipeline: str) -> dict[str, str]:
    """As chaves são as do tipo `Names` de `infra/main.bicep`. O mesmo pipeline na mesma assinatura tem sempre os mesmos nomes."""
    digest = hashlib.sha256(f"{subscription.lower()}/{pipeline}".encode()).hexdigest()
    base = f"racky-{pipeline}"
    return {
        "group": base,
        "identity": base,
        "storage": f"racky{digest[:16]}",  # este e os dois seguintes são únicos no mundo inteiro
        "vault": f"racky-{digest[:16]}",
        "app": f"{base}-{digest[:8]}",
        "plan": f"{base}-plan",
        "logs": f"{base}-logs",
        "insights": f"{base}-insights",
        "environment": _short(f"{base}-env", digest),
        "job": _short(base, digest),
    }


def _short(name: str, digest: str) -> str:
    """O Container Apps aceita até 32 letras e nunca dois hífens seguidos. O nome que muda leva um resumo, para dois não virarem um."""
    plain = re.sub("-+", "-", name)
    return name if name == plain and len(name) <= 32 else f"{plain[:23].rstrip('-')}-{digest[:8]}"


def fix(subscription: str, pipeline: str) -> dict[str, str]:
    """Os nomes do conserto com o Mac fechado. À parte: o molde de sempre não os conhece, e quem não liga o conserto não os tem."""
    digest, base = names(subscription, pipeline)["storage"].removeprefix("racky"), f"racky-{pipeline}"
    short = {what: _short(f"{base}-{what}", hashlib.sha256(f"{digest}/{what}".encode()).hexdigest()) for what in ("think", "judge", "fix")}
    queues = hashlib.sha256(f"{digest}/queues".encode()).hexdigest()[:16]
    return {**short, "queues": f"racky{queues}", "think_identity": f"{base}-think", "judge_identity": f"{base}-judge"}


def deployment(pipeline: str, region: str) -> str:
    """O registro do pedido no Azure. Ele prende o nome a uma região, então a região faz parte do nome."""
    return f"racky-{pipeline}-{hashlib.sha256(region.encode()).hexdigest()[:8]}"


_KINDS = {"identity": "Microsoft.ManagedIdentity/userAssignedIdentities", "storage": "Microsoft.Storage/storageAccounts",
          "vault": "Microsoft.KeyVault/vaults", "app": "Microsoft.Web/sites", "plan": "Microsoft.Web/serverfarms",
          "logs": "Microsoft.OperationalInsights/workspaces", "insights": "Microsoft.Insights/components",
          "environment": "Microsoft.App/managedEnvironments", "job": "Microsoft.App/jobs",
          "fix": "Microsoft.App/managedEnvironments", "think": "Microsoft.App/jobs", "judge": "Microsoft.App/jobs"}
_KINDS |= {"queues": _KINDS["storage"], **dict.fromkeys(("think_identity", "judge_identity"), _KINDS["identity"])}


def address(subscription: str, names: Mapping[str, str], what: str) -> str:
    """O endereço de uma coisa do pipeline na conta. `what` é uma chave de `names`."""
    group = f"/subscriptions/{subscription}/resourceGroups/{names['group']}"
    return group if what == "group" else f"{group}/providers/{_KINDS[what]}/{names[what]}"


def things(subscription: str, pipeline: str, have: Mapping[str, str]) -> list[dict[str, str]]:
    """O que `Deployment.things` diz de cada coisa inteira do pipeline. `have`: os nomes que ele tem, porque nem todo tem contêiner."""
    return [{"kind": what, "name": have[what], "id": address(subscription, have, what), "state": "made"}
            for what in (*names(subscription, pipeline), *FIX) if what in have]


def grant(scope: str, who: str, role: str) -> str:
    """O nome que o molde dá a uma permissão, com `guid(scope, who, role)`: sai sempre igual para os mesmos três."""
    return str(uuid.uuid5(_GUID, f"{scope}-{who}-{role}"))
