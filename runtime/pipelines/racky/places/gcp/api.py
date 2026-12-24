"""Uma chamada ao Google: com o token, repetida quando o problema passa sozinho, e com o erro traduzido para `racky.ports`."""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.http import RETRY, Client, Response, Unreachable, retry_after
from racky.places.gcp.token import Token
from racky.ports import PlaceError, Unavailable

_SERVICES = {  # como a pessoa conhece, e onde fica
    "firestore": ("Firestore", "https://firestore.googleapis.com/v1"),
    "storage": ("Cloud Storage", "https://storage.googleapis.com"),
    "pubsub": ("Pub/Sub", "https://pubsub.googleapis.com/v1"),
    "secrets": ("Secret Manager", "https://secretmanager.googleapis.com/v1"),
    "run": ("Cloud Run", "https://run.googleapis.com/v2"),
    "monitoring": ("Cloud Monitoring", "https://monitoring.googleapis.com/v3"),
    # Daqui para baixo, só o que o Mac pergunta para planejar e para mostrar a conta.
    "scheduler": ("Cloud Scheduler", "https://cloudscheduler.googleapis.com/v1"),
    "artifacts": ("Artifact Registry", "https://artifactregistry.googleapis.com/v1"),
    "iam": ("Google Cloud", "https://iam.googleapis.com/v1"),
    "projects": ("Google Cloud", "https://cloudresourcemanager.googleapis.com/v1"),
    "apis": ("Google Cloud", "https://serviceusage.googleapis.com/v1"),
    "run_v1": ("Cloud Run", "https://run.googleapis.com"),  # só ela lista todas as regiões de uma vez
    "logs": ("Cloud Logging", "https://logging.googleapis.com/v2"),
    "sql": ("Cloud SQL", "https://sqladmin.googleapis.com/v1"),
    "bigquery": ("BigQuery", "https://bigquery.googleapis.com/bigquery/v2"),
    "billing": ("Google Cloud Billing", "https://cloudbilling.googleapis.com/v1"),
    "budgets": ("Google Cloud Billing", "https://billingbudgets.googleapis.com/v1"),
}
# Com o login de uma pessoa, estes só respondem quando o pedido diz de que projeto é a cota. O próprio gcloud manda o mesmo.
_QUOTA = frozenset({"firestore", "secrets", "run", "run_v1", "monitoring", "scheduler", "artifacts", "logs", "sql", "budgets"})
# Nestes erros o Google repete o valor recusado, que pode ser um segredo.
_ECHO = re.compile(r"(\(TYPE_\w+\)|\(type\.googleapis\.com/[\w.]+\)), .*", re.DOTALL)
_LONGEST_WAIT = 30.0


class Refused(PlaceError):
    """O Google entendeu e recusou. `kind` é o nome do erro dele (NOT_FOUND, ALREADY_EXISTS...), ou o status quando ele não dá nome."""

    def __init__(self, service: str, response: Response, repeated: bool = False):
        self.status = response.status
        self.kind, message = _trouble(response)
        self.repeated = repeated  # uma tentativa anterior ficou sem resposta: talvez ela tenha dado certo
        super().__init__(f"{_SERVICES[service][0]} refused: {message or self.kind}")


@dataclass
class Google:
    """A porta para o Google com UM login. Seguro entre threads."""

    token: Token
    addresses: Mapping[str, str] = field(default_factory=dict)  # só o que não é o do Google: um emulador ou um servidor de mentira
    quota: str = ""  # o projeto que responde pela cota; vazio dentro da nuvem, onde o Google já sabe
    timeout: float = 30.0
    tries: int = 5
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        self._client = Client(auth=self.token, timeout=self.timeout, tries=1)

    def call(self, service: str, method: str, path: str, *, repeat: bool = True, **options: Any) -> Response:
        """`repeat=False` quando fazer duas vezes muda o resultado: aí só repete o que o Google garante que não fez."""
        title, address = _SERVICES[service]
        url = f"{self.addresses.get(service, address)}/{path}"
        if self.quota and service in _QUOTA:
            options["headers"] = {**options.get("headers", {}), "x-goog-user-project": self.quota}
        attempt = 0
        doubt = signed = False
        while True:
            attempt += 1
            try:
                response = self._client.request(method, url, ok=range(600), redirects=0, **options)
            except Unreachable as error:
                problem, status = Unavailable(f"{title} did not answer: {error.reason}."), 0
            else:
                status = response.status
                if status < 300:
                    return response
                if status == 401 and not signed:  # o token foi trocado ou cancelado antes da hora
                    signed = True
                    self.token.forget()
                    continue
                kind, message = _trouble(response)
                if status not in RETRY and kind != "ABORTED":
                    raise Refused(service, response, repeated=doubt)
                problem = Unavailable(f"{title} asked to wait: {message or kind}", retry_after(response.headers))
            certain = status in (409, 429)  # disputa ou limite: com certeza não fez
            if attempt >= self.tries or not (repeat or certain) or (problem.retry_after or 0) > _LONGEST_WAIT:
                raise problem
            doubt = doubt or not certain
            self.wait(attempt, problem.retry_after)

    def wait(self, attempt: int, asked: float | None = None) -> None:
        self.sleep(asked or min(8.0, 0.1 * 2 ** attempt) * (0.5 + random.random()))

    def close(self) -> None:
        """Fecha as conexões desta thread."""
        self._client.close()


def _trouble(response: Response) -> tuple[str, str]:
    """O nome e o texto do erro. Os pedidos que respondem aos pedaços (`runQuery`) devolvem o erro dentro de uma lista."""
    try:
        said = json.loads(response.body)
    except ValueError:  # quem baixa um arquivo recebe o erro em texto puro
        return str(response.status), response.text.strip()[:200] if "text/html" not in response.headers.get("content-type", "") else ""
    said = said[0] if isinstance(said, list) and said else said
    error = said.get("error") if isinstance(said, dict) else None
    if not isinstance(error, dict):
        return str(response.status), ""
    return str(error.get("status") or response.status), _ECHO.sub(r"\1", str(error.get("message") or ""))[:400]
