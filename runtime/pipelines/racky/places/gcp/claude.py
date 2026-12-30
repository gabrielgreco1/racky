"""O endereço do Claude na Agent Platform (a antiga Vertex AI), com o token da conta de serviço de quem pede: nenhuma chave de API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from racky.http import Request
from racky.places import repair
from racky.places.gcp.token import Token

if TYPE_CHECKING:
    from racky.repair.claude import Endpoint

HOST = "https://aiplatform.googleapis.com/v1"
WHERE = "global"  # o Google escolhe a região a cada pedido: sem o acréscimo no preço que uma região fixa tem


def endpoint(token: Token, project: str) -> Endpoint:
    from racky.repair.claude import Endpoint

    def headers(method: str, url: str, body: bytes) -> dict[str, str]:
        request = Request(method, url, {}, body)
        token(request)
        return request.headers
    model = f"projects/{project}/locations/{WHERE}/publishers/anthropic/models/{repair.MODEL}"
    return Endpoint(f"{HOST}/{model}:rawPredict", "vertex", headers)
