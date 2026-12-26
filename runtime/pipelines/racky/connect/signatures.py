"""Prova de que um aviso (webhook) veio mesmo do app. Sem prova não entra nada.

`verify` e `hello` recebem o pedido como o lugar entregou (`method`, `query`, `headers` e o corpo CRU em `body`) e `secrets`: o documento
da conexão no cofre, com `webhook_secret` (texto, ou lista durante uma troca de segredo) e `address`, que o motor acrescenta. `address` é
o endereço público dado ao app, igual foi cadastrado nele. HubSpot e Twilio assinam esse endereço, e o `Host` do pedido não serve para
isso: quem escreve o `Host` é quem manda o pedido.

Em todo esquema: a assinatura é conferida antes de abrir o corpo, em tempo constante; segredo que falta recusa; e quando o app assina a
hora, ela tem que estar perto da nossa, para um aviso antigo copiado não valer de novo.

`receives["signature"]` de um conector é `{"scheme": nome}` e pode trocar qualquer opção do esquema, por exemplo `"secret": "app_secret"`
para dizer em que campo da conexão o segredo está. Para um app sem esquema pronto:
  {"scheme": "hmac", "header": "x-acme-signature", "prefix": "sha256=", "signs": "{time}.{body}", "time": "header:x-acme-time"}
  {"scheme": "token", "header": "x-gitlab-token"}     um segredo combinado, no cabeçalho
  {"scheme": "basic"}                                 o segredo é "usuario:senha"
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import re
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

_HOLE = re.compile(r"\{(body|time|method|address|header:[A-Za-z0-9_-]+)\}")
_TIME = re.compile(r"(header|part|body):\S+")
_GIVEN = re.compile(r"[\x21-\x7e]{8,500}")  # um segredo que vem de fora e vai para a tela
_LONGEST_ECHO = 4096
_KNOWN = frozenset({"account", "address", "client_id", "kind", "provider", "scopes"})  # da conexão, o que não é segredo: serviria para qualquer um assinar


class Refused(Exception):
    """O pedido não provou de onde veio. `status` é 401, ou 500 quando o que falta é do nosso lado (segredo, endereço, esquema)."""

    def __init__(self, reason: str, status: int = 401):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True, slots=True)
class Answer:
    """A resposta pronta de um aperto de mão."""

    status: int
    body: bytes = b""
    # Só texto e sem adivinhação de tipo: o que volta aqui foi escrito por quem mandou o pedido.
    headers: Mapping[str, str] = dataclasses.field(
        default_factory=lambda: {"content-type": "text/plain; charset=utf-8", "x-content-type-options": "nosniff"})
    # O Notion entrega o segredo aqui. Quem chamou guarda como `webhook_secret` e mostra à pessoa, que o cola na página do app.
    secret: str = dataclasses.field(default="", repr=False)


class Request(Protocol):
    """O pedido como o lugar entrega. Nome de cabeçalho em qualquer caixa."""

    method: str
    query: Mapping[str, str]
    headers: Mapping[str, str]
    body: bytes


def verify(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> None:
    """Volta em silêncio quando a prova vale. Fora disso lança `Refused`."""
    rule = _rule(receives)
    keys = _values(rule.secret, secrets)
    if not keys:
        raise Refused("The signing secret is missing.", 500)
    rule.prove(_Seen(request, secrets), keys, now)


def hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float | None = None) -> Answer | None:
    """O aperto de mão de quem confere o endereço antes de mandar avisos. None quando é um aviso comum; `Refused` se não provar."""
    name = receives.get("hello") or _described(receives).get("scheme")
    answer = _HELLO.get(name) if isinstance(name, str) else None
    return answer(receives, request, secrets, time.time() if now is None else now) if answer else None


def check(receives: Mapping[str, Any]) -> None:
    """Lê a assinatura de um conector sem pedido nenhum, para o erro aparecer na criação e não no primeiro aviso. Lança `Refused`."""
    _rule(receives)
    if receives.get("hello") not in (None, *_HELLO):
        raise Refused(f'"hello" must be one of {", ".join(_HELLO)}.', 500)


# Os esquemas ---------------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Hmac:
    """Um resumo do corpo feito com um segredo. Quase todo app faz isto; muda só onde cada coisa vai."""

    header: str                      # "a | b": vale o primeiro que vier
    encoding: str = "hex"            # hex ou base64
    prefix: str = ""                 # o que vem colado antes: "sha256="
    part: str = ""                   # cabeçalho "t=1,v1=abc": o nome da parte que é a assinatura. Pode vir mais de uma
    hash: str = "sha256"
    signs: str = "{body}"            # o texto assinado: {body} {time} {method} {address} {header:nome}
    time: str = ""                   # onde está a hora: header:nome, part:nome ou body:caminho
    window: float = 300
    key: str = "text"                # base64: o segredo é decodificado antes de usar
    secret: str = "webhook_secret"   # o campo da conexão. "a | b": todos os que existirem servem

    def problem(self) -> str | None:
        for option, allowed in (("encoding", ("hex", "base64")), ("hash", ("sha1", "sha256", "sha512")), ("key", ("text", "base64"))):
            if getattr(self, option) not in allowed:
                return f'"{option}" must be one of {", ".join(allowed)}.'
        if "{" in _HOLE.sub("", self.signs):
            return '"signs" can only have {body}, {time}, {method}, {address} and {header:name}.'
        if "{body}" not in self.signs:
            return '"signs" must include {body}, or anyone could change the content.'
        if self.time and not _TIME.fullmatch(self.time):
            return '"time" must be header:name, part:name or body:path.'
        from_header = self.time.startswith(("header:", "part:"))
        if from_header and "{time}" not in self.signs:
            return '"signs" must include {time}, or anyone could change the time.'
        if "{time}" in self.signs and not from_header:
            return '"time" must say which header has the time that "signs" uses.'
        return None

    def prove(self, seen: _Seen, keys: list[str], now: float) -> None:
        header = seen.header(self.header)
        given = self._signatures(header)
        if not given:
            raise Refused("The signature is missing.")
        pieces = enumerate(_HOLE.split(self.signs))  # texto fixo nos lugares pares, o que entra nos ímpares
        message = b"".join([self._piece(text, seen, header) if place % 2 else text.encode() for place, text in pieces])
        usable = [key for key in map(self._key, keys) if key]
        if not usable:  # com a chave vazia, qualquer um faz a assinatura certa
            raise Refused("The signing secret is not valid base64.", 500)
        mine = [_written(hmac.new(key, message, self.hash).digest(), self.encoding) for key in usable]
        if not any([_same(one, other) for one in mine for other in given]):
            raise Refused("The signature does not match.")
        if self.time and not _near(self._stamp(seen, header), now, self.window):
            raise Refused("The signature is too old.")

    def _signatures(self, header: str) -> list[str]:
        if self.part:
            found = [value for name, value in _pairs(header) if name == self.part]
        else:
            found = re.findall(rf"(?<!\S){re.escape(self.prefix)}(\S+)", header)
        return [value.lower() for value in found] if self.encoding == "hex" else found

    def _piece(self, name: str, seen: _Seen, header: str) -> bytes:
        match name:
            case "body": return seen.body
            case "address": text = seen.address
            case "method": text = seen.method
            case "time": text = self._stamp(seen, header)
            case _: text = seen.header(name.removeprefix("header:"))
        return text.encode("utf-8", "surrogatepass")

    def _stamp(self, seen: _Seen, header: str) -> str:
        place, _, name = self.time.partition(":")
        if place == "part":
            return dict(_pairs(header)).get(name, "")
        return seen.header(name) if place == "header" else str(_dig(_json(seen.body), name))

    def _key(self, secret: str) -> bytes:
        """O segredo em bytes, ou vazio quando não presta: durante uma troca há dois, e o outro ainda pode valer."""
        if self.key != "base64":
            return secret.encode()
        try:
            return base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        except ValueError:
            return b""


@dataclass(frozen=True)
class _HubSpot(_Hmac):
    """Igual aos outros, mas o endereço assinado tem alguns sinais da query sem o `%`, e só eles."""

    def _piece(self, name: str, seen: _Seen, header: str) -> bytes:
        if name != "address":
            return super()._piece(name, seen, header)
        path, mark, query = seen.address.partition("?")
        return (path + mark + re.sub("%(?:3A|2F|3F|40|21|24|27|28|29|2A|2C|3B)", lambda m: urllib.parse.unquote(m[0]), query)).encode()


@dataclass(frozen=True)
class _Twilio:
    """Assina o endereço e os campos do formulário em ordem. Num JSON, o endereço leva o resumo do corpo em `bodySHA256`."""

    secret: str = "webhook_secret | auth_token"

    def prove(self, seen: _Seen, keys: list[str], now: float) -> None:
        given = seen.header("x-twilio-signature")
        if not given:
            raise Refused("The signature is missing.")
        settings = dict(_pairs(seen.header("x-twilio-webhooks-signature-settings")))
        hash = {"HMAC_SHA1": "sha1", "HMAC_SHA256": "sha256"}.get((settings.get("algorithm") or "HMAC_SHA1").upper())
        if hash is None:
            raise Refused("The signature uses an algorithm that Racky does not know.")
        pairs = []
        if seen.header("content-type").lower().startswith("application/x-www-form-urlencoded"):
            pairs = urllib.parse.parse_qsl(seen.body.decode("utf-8", "replace"), keep_blank_values=True)
        # Com resumo no endereço, ele vale mesmo para corpo vazio: senão um pedido copiado passaria sem o conteúdo.
        if "bodySHA256" in seen.query or (seen.body and not pairs):
            if not _same(hashlib.sha256(seen.body).hexdigest(), seen.query.get("bodySHA256", "")):
                raise Refused("The signature does not match.")
        form = "".join(name + value for name, value in sorted(set(pairs)))
        mine = [_written(hmac.new(key.encode(), (address + form).encode(), hash).digest(), "base64")
                for key in keys for address in _with_and_without_port(seen.address)]
        if not any([_same(one, given) for one in mine]):
            raise Refused("The signature does not match.")


@dataclass(frozen=True)
class _Token:
    """Nada é assinado: o app só devolve um segredo que nós escolhemos."""

    header: str
    prefix: str = ""
    secret: str = "webhook_secret"

    def prove(self, seen: _Seen, keys: list[str], now: float) -> None:
        given = seen.header(self.header)
        if not given.startswith(self.prefix) or not any([_same(key, given[len(self.prefix):]) for key in keys]):
            raise Refused("The secret of the webhook does not match.")


@dataclass(frozen=True)
class _Basic:
    secret: str = "webhook_secret"

    def prove(self, seen: _Seen, keys: list[str], now: float) -> None:
        kind, _, given = seen.header("authorization").partition(" ")
        if kind.lower() != "basic" or not any([_same(_written(key.encode(), "base64"), given.strip()) for key in keys]):
            raise Refused("The user or the password does not match.")


@dataclass(frozen=True)
class _ClientState:
    """Microsoft Graph: o segredo que demos ao criar a assinatura volta dentro de cada aviso do corpo."""

    secret: str = "webhook_secret"

    def prove(self, seen: _Seen, keys: list[str], now: float) -> None:
        notices = _dig(_json(seen.body), "value")
        states = [_dig(notice, "clientState") for notice in notices] if isinstance(notices, list) else []
        if not states or not all([isinstance(state, str) and any([_same(key, state) for key in keys]) for state in states]):
            raise Refused("The secret of the webhook does not match.")


_Rule = _Hmac | _Twilio | _Token | _Basic | _ClientState

_READY: dict[str, _Rule] = {
    "shopify": _Hmac("x-shopify-hmac-sha256 | shopify-hmac-sha256", encoding="base64", secret="webhook_secret | client_secret"),
    "stripe": _Hmac("stripe-signature", part="v1", time="part:t", signs="{time}.{body}"),
    "github": _Hmac("x-hub-signature-256", prefix="sha256="),
    "meta": _Hmac("x-hub-signature-256", prefix="sha256=", secret="webhook_secret | app_secret | client_secret"),
    "slack": _Hmac("x-slack-signature", prefix="v0=", time="header:x-slack-request-timestamp", signs="v0:{time}:{body}",
                   secret="webhook_secret | signing_secret"),
    "hubspot": _HubSpot("x-hubspot-signature-v3", encoding="base64", time="header:x-hubspot-request-timestamp",
                        signs="{method}{address}{body}{time}", secret="webhook_secret | client_secret"),
    "linear": _Hmac("linear-signature", time="body:webhookTimestamp", window=60),
    "notion": _Hmac("x-notion-signature", prefix="sha256="),
    "twilio": _Twilio(),
    "google_channel": _Token("x-goog-channel-token"),
    "microsoft": _ClientState(),
    "basic": _Basic(),
}
_OPEN: dict[str, type[_Hmac] | type[_Token]] = {"hmac": _Hmac, "token": _Token}


def _described(receives: Mapping[str, Any]) -> dict[str, Any]:
    """A descrição da assinatura. O que não é um objeto conta como nada, e sem descrição nada entra."""
    signature = receives.get("signature")
    return dict(signature) if isinstance(signature, Mapping) else {}


def _rule(receives: Mapping[str, Any]) -> _Rule:
    options = _described(receives)
    scheme = options.pop("scheme", None)
    if scheme not in [*_READY, *_OPEN]:
        raise Refused(f'"scheme" must be one of {", ".join([*_READY, *_OPEN])}.', 500)
    kind = _OPEN.get(scheme) or type(_READY[scheme])
    known = {option.name: option.type for option in dataclasses.fields(kind)}
    for option, value in options.items():
        if option not in known:
            raise Refused(f'"{option}" is not an option of the "{scheme}" signature.', 500)
        if not isinstance(value, (int, float) if known[option] == "float" else str) or isinstance(value, bool):
            raise Refused(f'"{option}" has the wrong type.', 500)
    if scheme in _OPEN and not options.get("header"):
        raise Refused(f'The "{scheme}" signature needs a "header".', 500)
    rule = kind(**options) if scheme in _OPEN else dataclasses.replace(_READY[scheme], **options)
    if public := _KNOWN & set(_names(rule.secret)):
        raise Refused(f'"{min(public)}" is not a secret, so anyone could sign with it.', 500)
    problem = rule.problem() if isinstance(rule, _Hmac) else None
    if problem:
        raise Refused(problem, 500)
    return rule


# Os apertos de mão -----------------------------------------------------------------------------------------------------------------------


def _slack_hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> Answer | None:
    if b"url_verification" not in request.body:
        return None
    verify(receives, request, secrets, now)
    event = _json(request.body)
    return _echo(_dig(event, "challenge")) if _dig(event, "type") == "url_verification" else None


def _meta_hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> Answer | None:
    query = _Seen(request, secrets).query
    if request.method.upper() != "GET" or query.get("hub.mode") != "subscribe":
        return None
    tokens = _values("verify_token", secrets)
    if not tokens:
        raise Refused("The verify token is missing.", 500)
    if not any([_same(token, query.get("hub.verify_token", "")) for token in tokens]):
        raise Refused("The verify token does not match.")
    return _echo(query.get("hub.challenge"))


def _google_hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> Answer | None:
    if _Seen(request, secrets).header("x-goog-resource-state") != "sync":
        return None
    verify(receives, request, secrets, now)
    return Answer(200)


def _microsoft_hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> Answer | None:
    query = _Seen(request, secrets).query
    return _echo(query["validationToken"]) if request.method.upper() == "POST" and "validationToken" in query else None


def _notion_hello(receives: Mapping[str, Any], request: Request, secrets: Mapping[str, Any], now: float) -> Answer | None:
    """O primeiro pedido traz o segredo, e nada o assina. Só vale enquanto não há um guardado: depois disso, quem descobrisse o endereço
    trocaria o segredo pelo dele."""
    given = _dig(_json(request.body), "verification_token")
    if not isinstance(given, str) or not _GIVEN.fullmatch(given) or _values(_rule(receives).secret, secrets):
        return None
    return Answer(200, secret=given)


_HELLO: dict[Any, Callable[[Mapping[str, Any], Request, Mapping[str, Any], float], Answer | None]] = {
    "slack": _slack_hello, "meta": _meta_hello, "google_channel": _google_hello, "microsoft": _microsoft_hello, "notion": _notion_hello}


def _echo(text: Any) -> Answer:
    if not isinstance(text, str) or not 0 < len(text) <= _LONGEST_ECHO:
        raise Refused("The handshake has no valid text to send back.")
    return Answer(200, text.encode("utf-8", "replace"))


# Peças ----------------------------------------------------------------------------------------------------------------------------------


class _Seen:
    """O pedido, sem o que não é texto: cabeçalho de outro tipo conta como ausente."""

    def __init__(self, request: Request, secrets: Mapping[str, Any]):
        self.method = request.method.upper()
        self.body = request.body
        self.query = {name: value for name, value in (request.query or {}).items() if isinstance(value, str)}
        self._headers = {str(name).lower(): value.strip() for name, value in request.headers.items() if isinstance(value, str)}
        self._address = secrets.get("address")

    def header(self, names: str) -> str:
        return next((self._headers[name] for name in _names(names) if self._headers.get(name)), "")

    @property
    def address(self) -> str:
        """O endereço cadastrado mais o que o app acrescentou na query (a Twilio põe `bodySHA256`)."""
        if not isinstance(self._address, str) or not self._address:
            raise Refused("The public address of the webhook is missing.", 500)
        ours = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self._address).query, keep_blank_values=True))
        added = urllib.parse.urlencode({name: value for name, value in self.query.items() if name not in ours}, errors="surrogatepass")
        return self._address + (("&" if ours else "?") + added if added else "")


def _names(text: str) -> list[str]:
    return [name.strip().lower() for name in text.split("|")]


def _values(names: str, secrets: Mapping[str, Any]) -> list[str]:
    """Todos os segredos guardados com esses nomes, direto na conexão ou nos campos que a pessoa preencheu."""
    fields = secrets.get("fields")
    places = [secrets, fields] if isinstance(fields, Mapping) else [secrets]
    found = [place.get(name) for name in _names(names) for place in places]
    return [text for value in found for text in (value if isinstance(value, list) else [value]) if isinstance(text, str) and text]


def _pairs(header: str) -> Iterable[tuple[str, str]]:
    """`t=1,v1=abc` (ou com `;`) em pares, na ordem."""
    for piece in re.split("[,;]", header):
        name, _, value = piece.partition("=")
        yield name.strip(), value.strip()


def _written(digest: bytes, encoding: str) -> str:
    return digest.hex() if encoding == "hex" else base64.b64encode(digest).decode()


def _same(ours: str, theirs: str) -> bool:
    return hmac.compare_digest(ours.encode("utf-8", "surrogatepass"), theirs.encode("utf-8", "surrogatepass"))


def _near(stamp: str, now: float, window: float) -> bool:
    """A hora do app está perto da nossa. Número grande demais para segundos está em milissegundos."""
    try:
        at = float(stamp)
    except ValueError:
        return False
    return abs(now - (at / 1000 if at > 1e11 else at)) <= window


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


def _dig(value: Any, path: str) -> Any:
    for name in path.split("."):
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _with_and_without_port(address: str) -> set[str]:
    """A própria Twilio não é constante: às vezes assina com a porta, às vezes sem."""
    parts = urllib.parse.urlsplit(address)
    host = parts.netloc.partition(":")[0]
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return {parts._replace(netloc=host).geturl(), parts._replace(netloc=f"{host}:{port}").geturl()}
