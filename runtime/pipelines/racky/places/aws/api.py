"""Uma chamada à AWS: assinada, repetida quando o problema passa sozinho, e com o erro traduzido para os contratos de `racky.ports`.

Tudo que usamos pode repetir sem estragar nada: onde repetir mudaria o resultado, quem chama manda uma marca própria (versão, `clientToken`)
e reconhece por ela o que já foi feito. Por isso a repetição mora só aqui, para rede, limite por segundo e 5xx.
"""

from __future__ import annotations

import json
import random
import re
import time
import xml.etree.ElementTree as xml
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from racky.http import RETRY, Client, Response, Unreachable, retry_after
from racky.places.aws.sign import Login
from racky.ports import PlaceError, Unavailable

_TARGETS = {  # serviço: versão do protocolo e o prefixo que a AWS espera em X-Amz-Target
    "dynamodb": ("1.0", "DynamoDB_20120810"),
    "sqs": ("1.0", "AmazonSQS"),
    "ssm": ("1.1", "AmazonSSM"),
    "ecs": ("1.1", "AmazonEC2ContainerServiceV20141113"),
    "logs": ("1.1", "Logs_20140328"),
}
_BUSY = frozenset({  # a AWS responde 400 ou 409 para coisas que passam sozinhas
    "ConditionalRequestConflict", "OverLimit", "ProvisionedThroughputExceededException", "RequestLimitExceeded", "RequestThrottled",
    "SlowDown", "Throttling", "ThrottlingException", "TooManyRequestsException", "TransactionConflictException",
})
_ECHO = re.compile(r"[Vv]alue '.*' at", re.DOTALL)  # a AWS repete o valor recusado: pode ser um segredo


class Refused(PlaceError):
    """A AWS entendeu e recusou. `kind` é o nome do erro dela e `answer` o corpo, quando é JSON."""

    def __init__(self, operation: str, response: Response):
        self.kind, message, self.answer = _trouble(response)
        self.kind = self.kind or str(response.status)
        super().__init__(f"AWS refused {operation}: {message or self.kind}")


@dataclass
class Access:
    """A porta para UMA conta e região. Seguro entre threads."""

    login: Login
    region: str
    endpoint: str = ""  # um emulador em 127.0.0.1, como a variável AWS_ENDPOINT_URL das ferramentas oficiais
    timeout: float = 20.0
    tries: int = 5
    sleep: Callable[[float], None] = time.sleep
    _clients: dict[str, Client] = field(default_factory=dict, repr=False)

    def call(self, service: str, operation: str, **fields: Any) -> dict[str, Any]:
        """Uma operação dos serviços que falam JSON."""
        version, target = _TARGETS[service]
        headers = {"content-type": f"application/x-amz-json-{version}", "x-amz-target": f"{target}.{operation}"}
        return self.ask(operation, service, "POST", self.address(service) + "/", headers=headers, json=fields).json() or {}

    def address(self, service: str) -> str:
        return self.endpoint or f"https://{service}.{self.region}.amazonaws.com"

    def ask(self, operation: str, service: str, method: str, url: str, **options: Any) -> Response:
        """Como `send`, mas o que a AWS recusou vira erro."""
        response = self.send(service, method, url, **options)
        if response.status >= 300:
            raise Refused(operation, response)
        return response

    def send(self, service: str, method: str, url: str, **options: Any) -> Response:
        """A resposta que não passa sozinha, seja qual for o status."""
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._client(service).request(method, url, ok=range(600), tries=1, redirects=0, **options)
            except Unreachable as error:
                problem = Unavailable(f"AWS did not answer: {error.reason}.")
            else:
                kind, message, _ = _trouble(response)
                if response.status not in RETRY and kind not in _BUSY:
                    return response
                problem = Unavailable(f"AWS asked to wait: {message or kind or response.status}", retry_after(response.headers))
            if attempt >= self.tries:
                raise problem
            self.sleep(min(8.0, 0.1 * 2 ** attempt) * (0.5 + random.random()))

    def close(self) -> None:
        """Fecha as conexões desta thread."""
        for client in self._clients.values():
            client.close()

    def _client(self, service: str) -> Client:
        client = self._clients.get(service)
        if client is None:
            client = Client(auth=self.login.signer(service, self.region), timeout=self.timeout)
            client = self._clients.setdefault(service, client)
        return client


def _trouble(response: Response) -> tuple[str, str, dict[str, Any]]:
    """Nome e texto do erro. JSON na maioria dos serviços, XML no S3, e às vezes só um cabeçalho."""
    if response.status < 400:
        return "", "", {}
    answer: dict[str, Any] = {}
    kind, message = response.headers.get("x-amzn-errortype", ""), ""
    if response.body.lstrip().startswith(b"{"):
        answer = json.loads(response.body)
        kind = answer.get("__type") or kind
        message = str(answer.get("message") or answer.get("Message") or "")
    elif response.body.lstrip().startswith(b"<"):
        root = xml.fromstring(response.body)
        kind, message = root.findtext("{*}Code") or "", root.findtext("{*}Message") or ""
    return kind.split(":")[0].rpartition("#")[2], _ECHO.sub("value at", message)[:400], answer
