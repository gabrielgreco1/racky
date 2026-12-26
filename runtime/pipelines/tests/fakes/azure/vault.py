"""Key Vault de mentira: guarda versões, e prende por uma semana o nome do que foi apagado, como o de verdade."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tests.fakes.azure.wire import Answer, Asked, Refused


@dataclass
class Vault:
    secrets: dict[str, list[str]] = field(default_factory=dict)
    held: set[str] = field(default_factory=set)

    def answer(self, asked: Asked) -> Answer:
        found = re.fullmatch(r"secrets/([0-9a-zA-Z-]{1,127})", asked.path)
        if not found or asked.query != {"api-version": "7.4"}:
            raise Refused(400, "BadParameter", asked.path)
        name = found[1].lower()  # o cofre não diferencia maiúscula
        if asked.method == "PUT":
            body = asked.json()
            if name in self.held:
                raise Refused(409, "Conflict", "Secret is currently in a deleted but recoverable state")
            if len(body["value"].encode()) > 25_600:
                raise Refused(400, "BadParameter", "The secret is too long")
            self.secrets.setdefault(name, []).append(body["value"])
        elif asked.method not in ("GET", "DELETE"):
            raise Refused(405, "MethodNotAllowed")
        elif name not in self.secrets:
            raise Refused(404, "SecretNotFound")
        elif asked.method == "DELETE":
            self.held.add(name)
            return Answer(200, {"recoveryId": f"https://x.vault.azure.net/deletedsecrets/{name}", "value": self.secrets.pop(name)[-1]})
        return Answer(200, {"value": self.secrets[name][-1],
                            "id": f"https://x.vault.azure.net/secrets/{found[1]}/{len(self.secrets[name])}"})
