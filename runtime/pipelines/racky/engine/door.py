"""A porta da rua: recebe os avisos dos apps e só diz "recebi" depois que a fila guardou.

O endereço é `<base>/in/<fonte>/<chave>`. O que só a porta sabe mora no cofre, em `webhook-<fonte>`:
{"key", "address", "secret", "registered", "events"}. É da fonte, e não da conexão: duas fontes com o mesmo login têm cada uma o seu.
`secret` é o que o app deu ao cadastrar o endereço; quando ele muda, o anterior continua valendo ao lado do novo, porque há aviso no caminho.
`registered` é o que o app respondeu, e só existe enquanto o endereço está lá. `old` são os cadastros já trocados que ainda falta tirar.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from racky import clean, model, values
from racky.connect import signatures
from racky.engine.books import Tally
from racky.engine.kit import day, digest, legible
from racky.ports import PlaceError, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

LIMIT = 1024 * 1024  # bytes de um aviso, quando o conector não diz outro limite
TRUST = 300          # segundos que a porta usa o que leu do cofre
AGAIN = 30           # uma recusa faz ler o cofre de novo, mas não mais que uma vez a cada tantos segundos
_PRIVATE = re.compile(r"auth|cookie|token|secret|signature|\bsig\b|passw|api[-_]?key|^key$|session|hmac", re.IGNORECASE)


class Asked(Protocol):
    """O pedido como o lugar entrega."""

    method: str
    path: str
    query: Mapping[str, str]
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class WebRequest:
    method: str
    path: str
    query: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


@dataclass(frozen=True, slots=True)
class WebResponse:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


class Door:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self._known: dict[str, tuple[float, str, dict[str, Any]]] = {}  # fonte → (quando li, chave, segredos)

    # Receber -----------------------------------------------------------------------------------------------------------------------
    def receive(self, request: Asked) -> WebResponse:
        node, key = self._which(request.path)
        if node is None:
            return WebResponse(404)
        receives = self._receives(node)
        refused = None
        try:
            for again in (False, True):  # o segredo pode ter mudado depois da última leitura
                ours, known = self._papers(node, again)
                if not ours or not hmac.compare_digest(ours.encode(), key.encode()):
                    continue
                if len(request.body) > int(receives.get("limit") or LIMIT):
                    return WebResponse(413)
                if request.method.upper() == "HEAD":  # só confere se o endereço existe: não traz aviso
                    return WebResponse(200)
                try:
                    hello = signatures.hello(receives, request, known, self._kit.now())
                    if hello:
                        if hello.secret and not (hook := self.hook(node)).get("secret"):  # há app que só o diz no aperto de mão, e vale o primeiro
                            self._save(node, {**hook, "secret": [hello.secret]})
                        return WebResponse(hello.status, hello.headers, hello.body)
                    signatures.verify(receives, request, known, self._kit.now())
                except signatures.Refused as error:
                    refused = error
                    continue
                self._kit.queue.send([self.event(node, request)])
                return WebResponse(200)
            if refused is None:
                return WebResponse(404)
            self._refuse(node, refused)
        except PlaceError:
            return WebResponse(503, {"retry-after": "30"})  # não ficou guardado: o app manda de novo
        return WebResponse(refused.status)

    def event(self, node: model.Node, request: Asked) -> dict[str, Any]:
        """A mensagem da fila: o aviso inteiro, sem nada que sirva de credencial."""
        now, receives = self._kit.now(), self._receives(node)
        headers = {str(name).lower(): str(value) for name, value in request.headers.items()}
        body = _content(request.body, headers.get("content-type", ""))

        def said(where: str) -> Any:
            place, _, path = where.partition(":")
            return headers.get(path.lower()) if place == "header" else clean.pick(body, path) if place == "body" else None

        type, time = str(said(receives.get("type") or "") or ""), said(receives.get("time") or "")
        ids = [said(where) for where in (receives.get("id") or "").split(" + ")]  # com dois, o app conta de novo do 1 em cada canal
        # Sem id, é o mesmo aviso quando diz a mesma coisa: "pedido 7 mudou" e "pedido 7 apagado" podem ter o mesmo corpo.
        same = values.dumps([type, str(time or ""), sorted(request.query.items())]).encode() + request.body
        id = "-".join(map(str, ids)) if all(ids) else hashlib.sha256(same).hexdigest()
        return {"t": "event", "source": node.id, "id": id, "n": secrets.token_hex(6), "type": type, "at": _moment(time, now), "got": now,
                "method": request.method.upper(), "address": f"/in/{node.id}", "headers": _public(headers),
                "query": _public(request.query), "body": body, "file": f"raw/{node.id}/{day(now)}/{_file(id)}.json"}

    def _receives(self, node: model.Node) -> dict[str, Any]:
        """Como o app prova quem é, e onde diz o quê. O conector `webhook` não conhece o app: o que foi escolhido no nó vale no lugar do dele."""
        chosen = {name: node.config[name] for name in ("signature", "type", "id", "time") if node.config.get(name)} if node.connector == "webhook" else {}
        return {**(self._engine.pipeline.connectors[node.connector or ""].receives or {}), **chosen}

    def _which(self, path: str) -> tuple[model.Node | None, str]:
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "in":
            return None, ""
        return next((node for node in self._engine.pipeline.of("source") if node.id == parts[1] and node.webhook), None), parts[2]

    def _papers(self, node: model.Node, again: bool) -> tuple[str, dict[str, Any]]:
        """A chave do endereço e os segredos da prova. Ficam na memória: receber um aviso não pode custar uma leitura do cofre."""
        now = self._kit.now()
        at, key, known = self._known.get(node.id, (float("-inf"), "", {}))
        if now - at >= (AGAIN if again else TRUST):
            hook = self.hook(node)
            connection = self._kit.secrets.get(node.connection) if node.connection else None
            known = {**(connection or {}), "address": hook.get("address")}
            if hook.get("secret"):
                known["webhook_secret"] = hook["secret"]
            key = hook.get("key", "")
            self._known[node.id] = now, key, known
        return key, known

    def _refuse(self, node: model.Node, refused: signatures.Refused) -> None:
        """Conta. Quando o que falta é do nosso lado, o cartão da fonte diz o quê; o próximo aviso aceito limpa."""
        now = self._kit.now()
        tally = Tally(self._kit.day())
        tally.count("refused")
        if refused.status < 500:
            return self._engine.desk.note(tally.data)
        tally.node(node.id, now, calls=0, door=refused.reason)
        with self._kit.telling():  # para o relógio somar já no próximo minuto
            self._engine.desk.note(tally.data)

    # Cadastrar ---------------------------------------------------------------------------------------------------------------------
    def address(self, node: model.Node, base: str) -> str:
        """O endereço para dar ao app. A chave nasce aqui, uma vez só: publicar de novo não muda o endereço."""
        hook = self.hook(node)
        key = hook.get("key") or secrets.token_urlsafe(24)
        address = f"{base.rstrip('/')}/in/{node.id}/{key}"
        if hook.get("address") != address:
            self._kit.secrets.put(_vault(node), {**hook, "key": key, "address": address})
        return address

    def register(self, node: model.Node, base: str, deadline: float) -> str:
        """Põe o endereço no app, quando o conector sabe fazer isso sozinho, para os eventos das tabelas pedidas. Repetir não cria dois, e o que um
        cadastro novo deixou para trás é tirado."""
        address = self.address(node, base)
        connector = self._engine.pipeline.connectors[node.connector or ""]
        if (connector.receives or {}).get("register") == "api":
            made = dict(self._engine.hands.call(node, "register", deadline, address=address) or {})
            hook = self.hook(node)
            new, old, before = made.pop("secret", None), hook.get("secret") or [], hook.get("registered")
            hook |= {"registered": made, "events": events(connector, node), "secret": [new, *(one for one in old if one != new)][:2] if new else old,
                     "old": [*hook.get("old", ()), *([before] if before and not _ids(before) & _ids(made) else [])]}
            self._save(node, hook)
            for left in hook.pop("old"):
                self._engine.hands.call(node, "unregister", deadline, registered=left, address=hook["address"])
            self._save(node, hook)
        return address

    def unregister(self, node: model.Node, deadline: float) -> None:
        """Tira o endereço do app. O endereço em si continua o mesmo, para o caso de a fonte voltar."""
        hook = self.hook(node)
        if hook.get("registered"):
            for left in (*hook.get("old", ()), hook["registered"]):
                self._engine.hands.call(node, "unregister", deadline, registered=left, address=hook["address"])
            self._save(node, {name: hook[name] for name in ("key", "address")})

    def hook(self, node: model.Node) -> dict[str, Any]:
        """O que o cofre tem deste cadastro."""
        return self._kit.secrets.get(_vault(node)) or {}

    def _save(self, node: model.Node, hook: dict[str, Any]) -> None:
        self._kit.secrets.put(_vault(node), hook)
        self._known.pop(node.id, None)


def events(connector: model.Connector, node: model.Node) -> list[str]:
    """O que se pede ao app: os eventos das tabelas que este pipeline quer. Mudou, cadastra de novo."""
    return sorted({event for table in node.tables for event in connector.gives[table].get("events") or (table,)})


def _vault(node: model.Node) -> str:
    return f"webhook-{node.id}"


def _ids(registered: Mapping[str, Any]) -> set[str]:
    """Um app dá um número por cadastro; a Shopify, um por evento, e quem ficou aparece nos dois."""
    id = registered.get("id")
    return set(map(str, id if isinstance(id, list) else [id]))


def _file(id: str) -> str:
    """O nome do arquivo cru. Um id com barra viraria uma pasta, e trocar a barra faria dois ids darem no mesmo arquivo."""
    return safe_key(id) if "/" not in id and not id.startswith(".") else digest(id, size=32)


def _public(given: Mapping[str, str]) -> dict[str, str]:
    return {name: str(value) for name, value in given.items() if not _PRIVATE.search(name)}


def _content(data: bytes, type: str) -> Any:
    """O corpo como objeto quando é JSON ou formulário; senão, o texto."""
    text = data.decode("utf-8", "replace")
    if type.startswith("application/x-www-form-urlencoded"):
        return dict(urllib.parse.parse_qsl(text, keep_blank_values=True))
    try:
        found = json.loads(text, parse_constant=lambda _: None)  # NaN não é JSON e não passaria pela fila
    except (ValueError, RecursionError):
        return text
    return legible(found) if "\\ud" in text.lower() else found


def _moment(given: Any, now: float) -> float:
    """A hora que o app disse, nunca depois de agora. Quando ele só manda segundos inteiros, quem chegou depois vale mais no mesmo segundo."""
    try:
        said = clean.time(given)
    except ValueError:
        said = None
    at = said.timestamp() if said else now
    if at >= now:
        return now
    return at if at % 1 else round(at + min(math.log1p(now - at) / 15, 0.99), 6)  # menos de um segundo, e sempre crescendo com o atraso
