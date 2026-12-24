"""Key Vault de mentira: guarda versões, como o de verdade."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from tests.fakes.azure.wire import Answer, Asked, Refused


@dataclass
class Vault:
    secrets: dict[str, list[str]] = field(default_factory=dict)

    def answer(self, asked: Asked) -> Answer:
        found = re.fullmatch(r"secrets/([0-9a-zA-Z-]{1,127})", asked.path)
        if not found or asked.query != {"api-version": "7.4"}:
            raise Refused(400, "BadParameter", asked.path)
        name = found[1].lower()  # o cofre não diferencia maiúscula
        if asked.method == "PUT":
            body = asked.json()
            if len(body["value"].encode()) > 25_600:
                raise Refused(400, "BadParameter", "The secret is too long")
            self.secrets.setdefault(name, []).append(body["value"])
        elif asked.method != "GET":
            raise Refused(405, "MethodNotAllowed")
        elif name not in self.secrets:
            raise Refused(404, "SecretNotFound")
        return Answer(200, {"value": self.secrets[name][-1],
                            "id": f"https://x.vault.azure.net/secrets/{found[1]}/{len(self.secrets[name])}"})
