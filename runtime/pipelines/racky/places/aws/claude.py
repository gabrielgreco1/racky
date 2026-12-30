"""O endereço do Claude na Amazon Bedrock, assinado com o papel de quem pede: nenhuma chave de API."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from racky.http import Request
from racky.places import repair
from racky.places.aws.sign import Login, sign

if TYPE_CHECKING:
    from racky.repair.claude import Endpoint

MODEL = f"global.anthropic.{repair.MODEL}"  # a Bedrock só atende este modelo por um endereço que passa por várias regiões


def endpoint(login: Login, region: str) -> Endpoint:
    from racky.repair.claude import Endpoint

    def headers(method: str, url: str, body: bytes) -> dict[str, str]:
        request = Request(method, url, {}, body)
        sign(request, login.keys(), "bedrock", region, time.time())
        return request.headers
    return Endpoint(f"https://bedrock-runtime.{region}.amazonaws.com/model/{MODEL}/invoke", "bedrock", headers)
