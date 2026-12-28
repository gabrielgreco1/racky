"""O Azure de mentira: os serviços que o pipeline usa, num servidor em 127.0.0.1, tão exigentes quanto os de verdade.

Cada serviço fica numa pasta do mesmo endereço (`/blob`, `/queue`, `/table`, `/vault`, `/arm`, `/logs`, `/identity`), e as filas do
conserto com o Mac fechado, que ficam em outra conta de armazenamento, em `/orders`. Confere o token (para
qual serviço ele foi dado, de quem, se venceu), os cabeçalhos obrigatórios, os limites de tamanho e o formato exato do pedido. As regras e
os códigos de erro são os da documentação do Azure; o que ela não aceita, aqui também é erro. Com `strict`, também confere a permissão: só
entra nos dados quem o molde deixou entrar.

    with FakeAzure() as cloud:
        here = ports.place("shop", cloud.addresses, cloud.signer())
"""

from __future__ import annotations

import base64
import dataclasses
import email.utils
import fnmatch
import http.server
import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection
from typing import Any
from unittest import mock

from racky.http import Client
from racky.places.azure import ports
from racky.places.azure.ports import Addresses
from racky.places.azure.sign import Signer, Token
from racky.ports import Place
from tests.fakes.azure.account import Account
from tests.fakes.azure.arm import Arm, Logs
from tests.fakes.azure.storage import Blob, Queue, Table
from tests.fakes.azure.vault import Vault
from tests.fakes.azure.wire import Answer, Asked, Refused
from tests.helpers import Local

PERSON = "11111111-aaaa-4bbb-8ccc-222222222222"    # oid de quem está logado no `az`
EMAIL = "ana@acme.example"
IDENTITY = "33333333-dddd-4eee-8fff-444444444444"  # client id da identidade do pipeline
TENANT = "55555555-0000-4000-8000-666666666666"
SECRET = "local-header-only-this-process-knows"
AUDIENCE = {"blob": "https://storage.azure.com/", "queue": "https://storage.azure.com/", "table": "https://storage.azure.com/",
            "orders": "https://storage.azure.com/", "claude": "https://ai.azure.com",
            "vault": "https://vault.azure.net", "arm": "https://management.azure.com/", "logs": "https://api.loganalytics.azure.com"}
# Os papéis prontos que abrem cada serviço, pela lista da Microsoft.
ROLES = {"blob": {"b7e6dc6d-f1e8-4753-8033-0f276bb0955b", "ba92f5b4-2d11-453d-a403-e96b0029c9fe"},
         "queue": {"974c5e8b-45b9-4653-ba55-5f855dd0fb88"},
         "table": {"0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"}, "vault": {"b86a8fe4-44ce-4948-aee5-eccb2c155cd7"},
         "claude": {"a97b65f3-24c7-4388-baec-2e87135dc908"}, "jobs": {"b9a307c4-5aa3-4b52-ba60-2b17c136cd7b"}}

STORES = ("blob", "queue", "table", "orders")
# O que cada papel pronto deixa fazer com uma fila, pela lista da Microsoft.
ON_QUEUE = {"c6a89b2d-59bc-44d0-9896-0f6e12d7b80a": {"add"}, "8a0f0c08-91a1-4084-bc3d-661d67233fed": {"peek", "take"},
            "19e7f393-937e-4f77-808e-94535e297925": {"peek", "count"},
            "974c5e8b-45b9-4653-ba55-5f855dd0fb88": {"add", "peek", "take", "count", "clear", "change", "make"}}


def holds(condition: str, action: str, part: str, box: str, path: str) -> bool:
    """A condição de uma permissão, com as palavras que `fix.py` usa. Uma palavra que não é da linguagem do Azure é um erro."""
    here = {"containers:name": box, "containers/blobs:path": path}

    def asks(found: re.Match[str]) -> str:
        if found["what"]:
            return str(found["value"] == (action if found["what"] == "ActionMatches" else part))
        said, wanted = here[found["where"].removeprefix("Microsoft.Storage/storageAccounts/blobServices/")], found["wanted"]
        if found["where"].endswith("path") and not said:
            return "False"  # listar não tem caminho
        if found["how"] == "StringNotEquals":
            return str(said != wanted)
        return str(fnmatch.fnmatchcase(said, wanted) == (found["how"] == "StringLike"))
    text = re.sub(r"(?P<what>ActionMatches|SubOperationMatches)\{'(?P<value>[^']+)'\}|"
                  r"@Resource\[(?P<where>[^\]]+)\] (?P<how>StringLike|StringNotLike|StringNotEquals) '(?P<wanted>[^']*)'", asks, condition)
    text = text.replace("!(", " not (").replace(" AND ", " and ").replace(" OR ", " or ").replace("NOT ", "not ")
    if re.sub(r"\b(True|False|and|or|not)\b|[() ]", "", text):
        raise AssertionError(f"Azure does not understand this condition: {text}")
    return bool(eval(text.strip()))


def _does_there(asked: Asked) -> str:
    """O que o pedido faz com uma fila, com as palavras de `ON_QUEUE`."""
    _, inside, rest = asked.path.partition("/")
    if not inside:
        return "count" if asked.method == "GET" else "make"
    if asked.method == "GET":
        return "peek" if asked.query.get("peekonly") == "true" else "take"
    return {"POST": "add", "PUT": "change"}.get(asked.method) or ("take" if "/" in rest else "clear")


def token(audience: str, who: str, expires: float) -> str:
    """Um JWT com a forma dos do Entra e assinatura de mentira."""
    said = {"aud": audience, "iss": f"https://sts.windows.net/{TENANT}/", "oid": who, "idtyp": "user" if who == PERSON else "app", "iat": 0,
            "nbf": 0, "exp": int(expires), "tid": TENANT}
    parts = ({"typ": "JWT", "alg": "RS256"}, said)
    return ".".join(base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=") for part in parts) + ".c2lnbmF0dXJl"


def read(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


@dataclass
class Claude:
    """O recurso do Foundry da pessoa: quem o alcança recebe o que o teste puser em `says`."""

    says: Callable[[dict[str, Any]], dict[str, Any]] = lambda body: {}

    def answer(self, asked: Asked) -> Answer:
        if (asked.method, asked.path) != ("POST", "anthropic/v1/messages"):
            raise Refused(404, "DeploymentNotFound")
        return Answer(200, self.says(json.loads(asked.body)))


@dataclass
class FakeAzure:
    seen: list[Asked] = field(default_factory=list)
    ahead: float = 0.0                                                      # quanto o relógio daqui está adiantado
    lose: Callable[[Asked], bool] = field(default=lambda asked: False)      # faz o pedido e some com a resposta
    refuse: Callable[[Asked], Answer | None] = field(default=lambda asked: None)  # responde isto em vez de fazer
    strict: bool = False
    others: list[dict[str, Any]] = field(default_factory=list)              # as outras assinaturas do `az account list`
    tenant: str = TENANT
    email: str = EMAIL

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self.blob, self.queue, self.table = Blob(self.now), Queue(self.now), Table(self.now)
        self.orders = Queue(self.now, {"think": [], "judge": []})
        self.vault, self.arm, self.logs = Vault(), Arm(self), Logs()
        self.account, self.claude = Account(IDENTITY), Claude()
        self.cli: Any = None  # quem põe é `cli.installed`

    def now(self) -> float:
        return time.time() + self.ahead

    def pass_time(self, seconds: float) -> None:
        self.ahead += seconds

    @property
    def addresses(self) -> Addresses:
        return Addresses(*(f"{self.url}/{name}" for name in ("blob", "queue", "table", "vault", "arm", "logs")))

    def addresses_of(self, storage: str, vault: str) -> Addresses:
        """Como `Addresses.of`: um nome que não existe na assinatura não responde, como no DNS."""
        there, nowhere = {"", *(one["name"] for one in self.account.resources.values())}, "http://127.0.0.1:1"
        found = self.addresses if storage in there else dataclasses.replace(self.addresses, blob=nowhere, queue=nowhere, table=nowhere)
        if self.lines and storage == self.lines.split("/")[8]:
            found = dataclasses.replace(found, blob=nowhere, queue=f"{self.url}/orders", table=nowhere)
        return found if vault in there else dataclasses.replace(found, vault=nowhere)

    @property
    def lines(self) -> str:
        """O endereço da conta das filas do conserto, com `/queueservices/default/queues/` no fim. "" quando ela não existe."""
        found = next((id for id in self.account.resources if id.endswith("/queueservices/default/queues/think")), "")
        return found.removesuffix("think")

    @property
    def identity(self) -> dict[str, str]:
        """O ambiente que o Functions e o Container Apps dão ao processo."""
        return {"IDENTITY_ENDPOINT": f"{self.url}/identity/token", "IDENTITY_HEADER": SECRET, "AZURE_CLIENT_ID": IDENTITY}

    def token(self, audience: str, expires: float) -> str:
        """O que o `az` da pessoa recebe."""
        return token(audience, PERSON, expires)

    def signer(self, who: str = PERSON) -> Signer:
        return Signer(lambda resource: Token(token(resource, who, self.now() + 3600), self.now() + 3600), self.now)

    def asked(self, service: str, method: str = "") -> list[Asked]:
        return [one for one in self.seen if one.service == service and method in ("", one.method)]

    # Servidor --------------------------------------------------------------------------------------------------------------------
    def answer(self, asked: Asked) -> Answer:
        if asked.service == "identity":
            return self._identity(asked)
        if asked.service == "az":
            return self.cli.answer(asked)
        service = getattr(self, asked.service, None) if asked.service in AUDIENCE else None
        if service is None:
            raise Refused(404, "NotFound")
        self._check(asked)
        said = self.refuse(asked)
        if said:
            return said
        with self._lock:
            return service.answer(asked)

    def _identity(self, asked: Asked) -> Answer:
        identities = "Microsoft.ManagedIdentity/userAssignedIdentities"
        names = [one["name"] for one in self.account.resources.values() if one["type"] == identities]
        people = {IDENTITY: self.account.principal, **dict(self.account.who(name) for name in names)}
        client = asked.query.get("client_id")
        if asked.headers.get("x-identity-header") != SECRET or client not in people:
            raise Refused(400, "invalid_request")
        if asked.query.get("api-version") != "2019-08-01" or asked.query.get("resource") not in AUDIENCE.values():
            raise Refused(400, "invalid_scope")
        expires = int(self.now() + 86_400)
        said = {"access_token": token(asked.query["resource"], people[client], expires), "expires_on": str(expires),
                "resource": asked.query["resource"], "token_type": "Bearer", "client_id": client}
        return Answer(200, said)

    def _check(self, asked: Asked) -> None:
        kind, _, value = asked.headers.get("authorization", "").partition(" ")
        if kind != "Bearer" or value.count(".") != 2:
            raise Refused(401, "NoAuthenticationInformation")
        said = read(value)
        if said["aud"] != AUDIENCE[asked.service] or said["exp"] < self.now():
            raise Refused(401, "InvalidAuthenticationInfo")
        if self.strict and not self._allowed(said["oid"], asked):
            raise Refused(403, "AuthorizationPermissionMismatch" if asked.service in STORES else "Forbidden")
        if asked.service in STORES:
            sent = email.utils.parsedate_to_datetime(asked.headers.get("x-ms-date", "Thu, 01 Jan 1970 00:00:00 GMT")).timestamp()
            if abs(time.time() - sent) > 900:
                raise Refused(403, "AuthenticationFailed")
            if asked.headers.get("x-ms-version", "") < "2017-11-09":  # token só vale desta versão em diante
                raise Refused(401, "InvalidAuthenticationInfo")

    def _allowed(self, who: str, asked: Asked) -> bool:
        """Pelas permissões que existem na assinatura. A pessoa é dona dela: mexe em todo recurso, mas não nos dados sem um papel."""
        if asked.service == "logs" or asked.service == "arm" and who == PERSON:
            return True
        if asked.service == "orders":
            return bool(self.lines) and self.on_queue(who, f"{self.lines}{asked.path.partition('/')[0]}", _does_there(asked))
        parts = ("/" + asked.path).lower().split("/")
        what, at = (asked.service, "") if asked.service != "arm" else (parts[7], "/".join(parts[:9]))
        if asked.service == "blob" and any(self._custom(one["properties"], asked) for one in self.account.resources.values() if one["type"]
                                           == "Microsoft.Authorization/roleAssignments" and one["properties"]["principalId"] == who):
            return True
        return any(one["properties"]["principalId"] == who and one["properties"]["roleDefinitionId"].rpartition("/")[2] in ROLES.get(what, ())
                   and id.startswith(at) and (what != "blob" or self._held(one["properties"], asked))
                   for id, one in list(self.account.resources.items()) if one["type"] == "Microsoft.Authorization/roleAssignments")

    def on_queue(self, who: str, at: str, does: str) -> bool:
        """Esta identidade tem, nesta fila ou acima dela, um papel que deixa fazer isto?"""
        given = {id: one["properties"] for id, one in list(self.account.resources.items())
                 if one["type"] == "Microsoft.Authorization/roleAssignments" and one["properties"]["principalId"] == who}
        return any(does in ON_QUEUE.get(one["roleDefinitionId"].rpartition("/")[2], ())
                   and f"{at}/".startswith(id.partition("/providers/microsoft.authorization/")[0] + "/") for id, one in given.items())

    def _custom(self, given: dict[str, Any], asked: Asked) -> bool:
        """Uma permissão com um papel feito para isto, e com a condição dela."""
        role = self.account.resources.get(given["roleDefinitionId"].lower())
        if role is None:
            return False
        return self._does(asked) in role["properties"]["permissions"][0]["dataActions"] and self._held(given, asked)

    def _held(self, given: dict[str, Any], asked: Asked) -> bool:
        box, _, name = asked.path.partition("/")
        return "condition" not in given or holds(given["condition"], self._does(asked), "" if name else "Blob.List", box, name)

    def _does(self, asked: Asked) -> str:
        box, _, name = asked.path.partition("/")
        there = name in self.blob.boxes.get(box, {})
        action = {"GET": "read", "HEAD": "read", "DELETE": "delete"}.get(asked.method) or ("write" if there else "add/action")
        return f"Microsoft.Storage/storageAccounts/blobServices/containers/blobs/{action}"

    def __enter__(self) -> FakeAzure:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True  # no Linux, sem isto cada resposta espera 40 ms por uma confirmação da rede

            def _run(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                asked = Asked.of(self.command, self.path, {name.lower(): value for name, value in self.headers.items()}, body)
                outer.seen.append(asked)
                try:
                    said = outer.answer(asked)
                except Refused as refused:
                    said = refused.answer(asked)
                if outer.lose(asked):
                    self.close_connection = True
                    return
                content, headers = said.content()
                self.send_response(said.status)
                for name, value in {**headers, **({} if said.status in (204, 304) else {"content-length": str(len(content))})}.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD" and said.status != 204:
                    self.wfile.write(content)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_MERGE = _run

            def log_message(self, *_: Any) -> None: pass

        self._server = Local(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def clients() -> Iterator[None]:
    """Todo cliente que nascer aqui dentro não espera entre as tentativas, e no fim fecham as conexões dele, de qualquer thread."""
    opened = []

    class Quiet(Client):
        def __post_init__(self) -> None:
            super().__post_init__()
            self.sleep = lambda seconds: None

        def _connection(self, *asked: Any) -> tuple[HTTPConnection, bool]:
            found = super()._connection(*asked)
            opened.append(found[0])
            return found
    with mock.patch.object(ports, "Client", Quiet):
        yield
    for one in set(opened):
        one.close()


def quiet(place: Place) -> Place:
    """Sem espera entre as tentativas: um teste não dorme."""
    for part in _services(place):
        part._service._client.sleep = lambda seconds: None
    return place


def close(place: Place) -> None:
    """As conexões que esta thread abriu."""
    for part in _services(place):
        part._service._client.close()


def _services(place: Place) -> list[Any]:
    return [part for part in (place.files, place.state, place.queue, place.secrets, place.jobs) if part]
