"""O endereço do Claude no recurso do Foundry da pessoa, com o token da identidade do pensador: nenhuma chave de API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from racky.http import Request
from racky.places.azure.sign import CLAUDE, Signer

if TYPE_CHECKING:
    from racky.repair.claude import Endpoint


def endpoint(signer: Signer, host: str) -> Endpoint:
    """`host` é o nome do recurso na internet. Quem escolhe o modelo é o corpo do pedido: o nome da publicação é o do modelo."""
    from racky.repair.claude import Endpoint
    sign = signer.bearer(CLAUDE)

    def headers(method: str, url: str, body: bytes) -> dict[str, str]:
        request = Request(method, url, {}, body)
        sign(request)
        return request.headers
    return Endpoint(f"https://{host}.services.ai.azure.com/anthropic/v1/messages", "foundry", headers)
