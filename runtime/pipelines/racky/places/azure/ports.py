"""Os contratos de `racky.ports` no Azure, por HTTP: Blob Storage, Table Storage, Storage Queue, Key Vault e um job do Container Apps.

O mesmo `Place` serve dentro da nuvem (identidade do pipeline) e no Mac (login da pessoa): só muda o `Signer`.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import json
import random
import re
import secrets
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as xml
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky.http import RETRY, Client, HTTPError, Request, Response, Unreachable
from racky.places import repair
from racky.places.azure.sign import MANAGEMENT, STORAGE, VAULT, Sign, Signer
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, Place, PlaceError, Unavailable
from racky.values import dumps

Clock = Callable[[], float]


class NoPermission(PlaceError):
    """O Azure reconheceu quem pede e recusou. Logo depois de criar é normal: a permissão nova leva alguns minutos para valer."""


@dataclass(frozen=True, slots=True)
class Addresses:
    """Onde cada serviço atende. Só os testes trocam."""

    blob: str
    queue: str
    table: str
    vault: str
    management: str = "https://management.azure.com"
    logs: str = "https://api.loganalytics.azure.com"

    @classmethod
    def of(cls, storage: str, vault: str) -> Addresses:
        blob, queue, table = (f"https://{storage}.{kind}.core.windows.net" for kind in ("blob", "queue", "table"))
        return cls(blob, queue, table, f"https://{vault}.vault.azure.net")


def place(pipeline: str, addresses: Addresses, signer: Signer, *, job: str = "", fixes: str = "", version: str = "",
          now: Clock = time.time, info: Mapping[str, Any] | None = None) -> Place:
    """`job` é o endereço do job no Azure (vazio quando nenhum nó pede), `fixes` o das filas dos dois jobs do conserto com o Mac fechado
    (vazio com ele desligado), e `version` a do código publicado, a mesma que o job de um nó baixa."""
    storage = signer.bearer(STORAGE)
    files = Blobs(addresses.blob, storage)
    nodes = ContainerJobs(f"{addresses.management}{job}", signer.bearer(MANAGEMENT), files, version) if job else None
    jobs = FixJobs(nodes, fixes, storage, files, now) if fixes else nodes
    return Place("azure", pipeline, files, Tables(addresses.table, storage, now=now), StorageQueue(addresses.queue, storage, files),
                 KeyVault(addresses.vault, signer.bearer(VAULT)), jobs, {"parallel": 8, "version": version, **(info or {})})


class Service:
    """Um serviço do Azure por HTTP: assina, manda, e traduz a recusa para os erros de `racky.ports`."""

    def __init__(self, title: str, address: str, sign: Sign, version: str = ""):
        def stamp(request: Request) -> None:
            if version:  # os serviços de armazenamento pedem a versão e a hora em todo pedido
                request.headers |= {"x-ms-version": version, "x-ms-date": email.utils.formatdate(usegmt=True)}
            sign(request)
        self._title = title
        self._client = Client(address, auth=stamp)

    def ask(self, method: str, path: str, *, unless: Container[str | int] = (), **options: Any) -> Response | None:
        """None quando o Azure recusa com um dos códigos (ou status) de `unless`: já existe, não existe, mudou."""
        try:
            return self._client.request(method, path, **options)
        except Unreachable as error:
            raise Unavailable(f"{self._title} did not answer: {error.reason}.") from error
        except HTTPError as error:
            code = _code(error)
            if code in unless or error.status in unless:
                return None
            said = f"{error.status} {code}".strip()
            if error.status in RETRY:
                raise Unavailable(f"{self._title} is not available now ({said}).", error.retry_after) from error
            if error.status in (401, 403):
                raise NoPermission(f"{self._title} did not give permission ({said}).") from error
            raise PlaceError(f"{self._title} refused the request ({said}).") from error


def _code(error: HTTPError) -> str:
    """O código do Azure: no cabeçalho (arquivos e fila), em JSON (tabela, cofre, contêiner) ou em XML."""
    if "x-ms-error-code" in error.headers:
        return error.headers["x-ms-error-code"]
    said = error.json()
    inner = (said.get("odata.error") or said.get("error")) if isinstance(said, dict) else None
    if isinstance(inner, dict):
        return str(inner.get("code") or "")[:80]
    found = re.search(rb"<Code>([A-Za-z]{1,80})</Code>", error.body)
    return found[1].decode() if found else ""


# Files -------------------------------------------------------------------------------------------------------------------------------
class Blobs:
    """Files num contêiner só. Um arquivo é gravado inteiro numa chamada."""

    VERSION = "2023-11-03"
    _MARK = "x-ms-meta-racky"

    def __init__(self, address: str, sign: Sign, container: str = "files"):
        self._service = Service("Blob Storage", address, sign, self.VERSION)
        self._container = container

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        mine = secrets.token_hex(8)
        headers = {"x-ms-blob-type": "BlockBlob", "content-type": type, **({"if-none-match": "*", self._MARK: mine} if if_absent else {})}
        taken = _THERE if if_absent else ()
        slow = 30 + len(data) / 200_000  # segundos: 200 KB por segundo é uma internet ruim no Mac
        if self._service.ask("PUT", self._path(key), data=data, headers=headers, unless=taken, timeout=slow):
            return True
        kept = self._service.ask("HEAD", self._path(key), unless={404})
        return kept is not None and kept.headers.get(self._MARK) == mine  # com a nossa marca, só a resposta se perdeu

    def get(self, key: str) -> bytes | None:
        found = self._service.ask("GET", self._path(key), unless={"BlobNotFound"}, timeout=120)
        return found.body if found else None

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        folder, slash, rest = prefix.rpartition("/")
        low = _blob_name(after)
        ask = {"restype": "container", "comp": "list", "prefix": _blob_name(folder) + slash + rest.rstrip("."),
               "startFrom": low if after.startswith(prefix) and after else None}
        found: list[FileInfo] = []
        while len(found) < limit:
            page = self._service.ask("GET", f"/{self._container}", params={**ask, "maxresults": min(5000, limit - len(found) + 1)})
            tree = xml.fromstring(page.body)
            for blob in tree.iterfind("Blobs/Blob"):
                name = blob.findtext("Name", "")
                key = name.replace("%2E", ".")
                if name > low and key.startswith(prefix):  # `startFrom` inclui o próprio `after`
                    at = email.utils.parsedate_to_datetime(blob.findtext("Properties/Last-Modified", ""))
                    found.append(FileInfo(key, int(blob.findtext("Properties/Content-Length", "0")), at.timestamp()))
            ask["marker"] = tree.findtext("NextMarker")
            if not ask["marker"]:
                break
        return found[:limit]

    def delete(self, keys: Iterable[str]) -> None:
        for key in keys:
            self._service.ask("DELETE", self._path(key), unless={"BlobNotFound"})

    def _path(self, key: str) -> str:
        return f"/{self._container}/{urllib.parse.quote(_blob_name(key))}"


_THERE = frozenset({"BlobAlreadyExists", "ConditionNotMet"})


def _blob_name(key: str) -> str:
    """O Azure trata `..` como pasta de cima e corta ponto no fim de pasta: um id de fora escaparia do contêiner. Ali o ponto vira `%2E`,
    que nenhuma chave usa."""
    return re.sub(r"\.+(?=/|$)", lambda dots: "%2E" * len(dots[0]), key)


class FixBlobs(Blobs):
    """Para o pensador e o juiz, que só leem de umas pastas e só criam em outras, sem poder listar nem gravar por cima. Quando abrem isto já
    leram o próprio pedido, com a mesma permissão: daí em diante, proibido quer dizer que o arquivo ainda não chegou, ou que já está lá."""

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        """Quem não lê o que grava não sabe de quem é o que já está lá. Na dúvida é de outro: parar é melhor que pagar duas vezes."""
        mark = {"if-none-match": "*"} if if_absent else {}
        try:
            done = self._service.ask("PUT", self._path(key), data=data, unless=_THERE if if_absent else (),
                                     headers={"x-ms-blob-type": "BlockBlob", "content-type": type, **mark},
                                     timeout=30 + len(data) / 200_000)
        except NoPermission:
            if if_absent:
                return False
            raise
        return done is not None

    def get(self, key: str) -> bytes | None:
        try:
            return super().get(key)
        except NoPermission:
            return None


# State -------------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Row:
    key: str
    text: str
    etag: str
    mark: str
    expires: float | None

    def gone(self, now: float) -> bool:
        return self.expires is not None and self.expires <= now

    @property
    def version(self) -> str:
        """O ETag, com o prazo na frente: assim uma versão lida antes de vencer não vale depois."""
        return f"{self.expires or ''}|{self.etag}"


class Tables:
    """State numa tabela só: `part` é a PartitionKey e `key` a RowKey. O documento é um texto JSON cortado em pedaços (`d0`, `d1`, ...).

    `mark` é sorteado a cada gravação e reconhece a nossa quando a resposta se perde e o pedido repete: sem ele um `put(ABSENT)` repetido
    diria que outro ganhou, e um `add` repetido somaria duas vezes.
    """

    VERSION = "2020-12-06"
    PIECE = 16_000          # letras; uma propriedade aceita 64 KiB em UTF-16, e um emoji ocupa o dobro
    SWEEP = 6 * 3600        # segundos entre duas varreduras de `tidy`: cada uma lê a tabela inteira
    PAGES = 20              # por chamada de `tidy`
    DELETES = 1000          # por chamada de `tidy`: uns 15 segundos
    _TRIES = 40
    _JSON = {"accept": "application/json;odata=fullmetadata", "dataserviceversion": "3.0;NetFx", "maxdataserviceversion": "3.0;NetFx"}

    def __init__(self, address: str, sign: Sign, table: str = "state", now: Clock = time.time, sleep: Callable[[float], None] = time.sleep):
        self._service = Service("Table Storage", address, sign, self.VERSION)
        self._table = table
        self._now = now
        self._sleep = sleep
        self._adding = threading.Lock()

    def get(self, part: str, key: str) -> Doc | None:
        row = self._read(part, key)
        return Doc(key, json.loads(row.text), row.version) if row and not row.gone(self._now()) else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        expires = None if ttl is None else self._now() + ttl
        if expect is ABSENT:
            return self._insert(part, key, data, expires)
        return self._replace(part, key, data, expires, None if expect is ANY else self._etag(expect))

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        """O Table Storage não tem soma atômica: lê, soma e grava com a versão lida, até dar certo."""
        with self._adding:  # as linhas de execução deste processo não disputam entre si
            for attempt in range(self._TRIES):
                now = self._now()
                row = self._read(part, key)
                fresh = row is None or row.gone(now)
                data = {} if fresh else json.loads(row.text)
                for name, amount in amounts.items():
                    data[name] = data.get(name, 0) + amount
                expires = now + ttl if ttl is not None else None if fresh else row.expires
                try:
                    if row is None:
                        self._insert(part, key, data, expires)
                    else:
                        self._replace(part, key, data, expires, row.etag)
                    return data
                except Conflict:
                    self._sleep(random.uniform(0, min(1.0, 0.02 * 2 ** attempt)))
        raise Unavailable("Table Storage is too busy to count.")

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        if not self._remove(part, key, "*" if expect is ANY else expect.partition("|")[2]):
            row = self._read(part, key)
            if row and not row.gone(self._now()):
                raise Conflict("The document changed since it was read.")

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        rule = f"PartitionKey eq '{_table_key(part)}'"
        if after:
            rule += f" and RowKey gt '{_table_key(after)}'"
        if until is not None:
            rule += f" and RowKey le '{_table_key(until)}'"
        ask = {"$filter": rule, "$top": min(1000, limit)}  # o Azure pede a mesma pergunta em todas as páginas
        found: list[Doc] = []
        following: dict[str, str] | None = {}
        while following is not None and len(found) < limit:
            rows, following = self._page({**ask, **following})
            now = self._now()
            found += [Doc(row.key, json.loads(row.text), row.version) for _, row in rows if not row.gone(now)]
        return found[:limit]

    def tidy(self, now: float) -> int:
        """Apaga o que venceu. Varre aos poucos e guarda onde parou; depois de uma varredura inteira, a próxima só em `SWEEP`."""
        kept = self.get("tidy", self._table)
        left = kept.data if kept else {"after": 0}
        if now < left["after"]:
            return 0
        at, following, count = left.get("at", float(now)), left.get("next", {}), 0
        ask = {"$filter": f"expires le {at!r}", "$top": 1000, "$select": "PartitionKey,RowKey,expires,mark"}
        for _ in range(self.PAGES):
            rows, following = self._page({**ask, **following})
            for part, row in rows:
                self._remove(part, row.key, row.etag)
            count += len(rows)
            if following is None or count >= self.DELETES:
                break
        self.put("tidy", self._table, {"after": now, "at": at, "next": following} if following else {"after": now + self.SWEEP})
        return count

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _remove(self, part: str, key: str, etag: str) -> bool:
        """False: não estava lá, ou mudou."""
        done = self._service.ask("DELETE", self._path(part, key), headers={**self._JSON, "if-match": etag}, unless=_MISSING | _CHANGED)
        return done is not None

    def _insert(self, part: str, key: str, data: Mapping[str, Any], expires: float | None) -> str:
        body = self._body(part, key, data, expires)
        for _ in range(3):
            headers = {**self._JSON, "prefer": "return-no-content"}
            done = self._service.ask("POST", f"/{self._table}", json=body, headers=headers, repeat=True, unless=_TAKEN)
            if done:
                return self._version(done, expires)
            row = self._read(part, key)
            if row and row.mark == body["mark"]:
                return row.version
            if row and row.gone(self._now()):
                return self._replace(part, key, data, expires, row.etag)
            if row:
                break
        raise Conflict("The document already exists.")

    def _replace(self, part: str, key: str, data: Mapping[str, Any], expires: float | None, etag: str | None) -> str:
        body = self._body(part, key, data, expires)
        headers = {**self._JSON, "if-match": etag}
        done = self._service.ask("PUT", self._path(part, key), json=body, headers=headers, unless=_MISSING | _CHANGED)
        if done:
            return self._version(done, expires)
        row = self._read(part, key)
        if row and row.mark == body["mark"]:
            return row.version
        raise Conflict("The document changed since it was read.")

    def _read(self, part: str, key: str) -> _Row | None:
        found = self._service.ask("GET", self._path(part, key), headers=self._JSON, unless=_MISSING)
        return self._row(found.json())[1] if found else None

    def _page(self, ask: Mapping[str, Any]) -> tuple[list[tuple[str, _Row]], dict[str, str] | None]:
        """Uma página e o que mandar para a seguinte. O Azure pode devolver página vazia com continuação."""
        page = self._service.ask("GET", f"/{self._table}()", params=ask, headers=self._JSON)
        following = {name: page.headers[f"x-ms-continuation-{name.lower()}"] for name in ("NextPartitionKey", "NextRowKey")
                     if f"x-ms-continuation-{name.lower()}" in page.headers}
        return [self._row(one) for one in page.json()["value"]], following or None

    def _path(self, part: str, key: str) -> str:
        part, key = (urllib.parse.quote(_table_key(text), safe="") for text in (part, key))
        return f"/{self._table}(PartitionKey='{part}',RowKey='{key}')"

    def _body(self, part: str, key: str, data: Mapping[str, Any], expires: float | None) -> dict[str, Any]:
        text = _text(data)
        body: dict[str, Any] = {"PartitionKey": _table_key(part), "RowKey": _table_key(key), "mark": secrets.token_hex(8)}
        if expires is not None:
            body |= {"expires": float(expires), "expires@odata.type": "Edm.Double"}
        return body | {f"d{i}": text[start:start + self.PIECE] for i, start in enumerate(range(0, len(text), self.PIECE))}

    @staticmethod
    def _row(body: Mapping[str, Any]) -> tuple[str, _Row]:
        text = "".join(body[f"d{i}"] for i in range(sum(1 for name in body if re.fullmatch(r"d\d+", name))))
        expires = float(body["expires"]) if "expires" in body else None
        return _plain_key(body["PartitionKey"]), _Row(_plain_key(body["RowKey"]), text, body["odata.etag"], body["mark"], expires)

    @staticmethod
    def _version(done: Response, expires: float | None) -> str:
        return f"{expires or ''}|{done.headers['etag']}"

    def _etag(self, version: str) -> str:
        expires, _, etag = version.partition("|")
        if expires and float(expires) <= self._now():
            raise Conflict("The document expired since it was read.")
        return etag


_TAKEN = frozenset({"EntityAlreadyExists"})
_MISSING = frozenset({"ResourceNotFound", "EntityNotFound"})
_CHANGED = frozenset({"UpdateConditionNotSatisfied", "ConditionNotMet"})
_KEY = re.compile(r"[A-Za-z0-9._:/@=+-]{1,512}")
_TO_TABLE = str.maketrans("-./", ",-.")
_FROM_TABLE = str.maketrans(",-.", "-./")
_ODD = re.compile("[\ud800-\udfff]")


def _table_key(text: str) -> str:
    """O Table Storage não aceita `/` em chave. `-`, `.` e `/` são vizinhos na tabela ASCII, e `,` vem logo antes e nunca é usado: cada um
    anda uma casa para trás, e a ordem das chaves continua a mesma."""
    if not _KEY.fullmatch(text):
        raise PlaceError(f"{text[:60]!r} is not a valid key.")
    return text.translate(_TO_TABLE)


def _plain_key(text: str) -> str:
    return text.translate(_FROM_TABLE)


def _text(value: Any) -> str:
    """JSON que volta idêntico. Meio emoji (JSON de fora pode trazer) não existe em UTF-8: vai escapado."""
    return _ODD.sub(lambda found: f"\\u{ord(found[0]):04x}", dumps(value))


# Queue -------------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Held:
    receipt: str     # vazio quando a Function entregou: aí quem confirma ou devolve é o Azure, quando ela termina
    file: str = ""   # onde está o corpo que não coube na fila


class StorageQueue:
    """A fila `work`, com `work-poison` para as mensagens que ninguém conseguiu acabar. A mensagem é `{"body": ...}` ou
    `{"file": ...}` em base64, com `tries`: quantas entregas já houve antes desta cópia."""

    VERSION = "2020-12-06"
    LARGEST = 48_000     # bytes de JSON; em base64 dá os 64 KiB que o Azure aceita
    LONGEST = 604_800    # sete dias: o máximo que uma mensagem fica escondida
    LIVES = 20           # entregas ao todo, com as cópias: quem decide segurar é o motor, bem antes
    _BATCH = 32

    def __init__(self, address: str, sign: Sign, files: Blobs, name: str = "work"):
        self._service = Service("Storage Queue", address, sign, self.VERSION)
        self._files = files
        self._name = name
        self._poison = f"{name}-poison"

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        for body in bodies:
            message = {"body": body}
            text = _text(message)
            if len(text.encode()) > self.LARGEST:
                message = {"file": f"queue/{uuid.uuid4().hex}.json"}
                self._files.put(message["file"], _text(body).encode(), type="application/json")
            self._post(self._name, message, delay)

    def receive(self, limit: int, lease: int) -> list[Message]:
        """Até 32 por chamada, o máximo do Azure."""
        found = []
        for one in self._take(self._name, limit, {"visibilitytimeout": max(1, lease)}):
            message = self.open(one.id, one.data, one.count, one.receipt)
            if message:
                found.append(message)
            else:
                self._drop(self._name, one.id, one.receipt)
        return found

    def open(self, id: str, data: bytes, count: int, receipt: str = "") -> Message | None:
        """A mensagem que o Azure entregou pela `count`ª vez. None quando não há mais o que fazer com ela: já foi trabalhada (o arquivo do
        corpo não existe mais), ou passou de `LIVES` entregas sem ninguém acabar com ela, e agora está entre as mortas."""
        message = self._message(id, data, count, receipt)
        if message and message.deliveries > self.LIVES:
            self._post(self._poison, self._copy(message))
            return None
        return message

    def ack(self, message: Message) -> None:
        held: _Held = message.handle or _Held("")  # o pedido de um job não saiu da fila, e o motor o confirma como os outros
        if held.receipt:
            self._drop(self._name, message.id, held.receipt)
        if held.file:
            self._files.delete([held.file])

    def retry(self, message: Message, delay: int) -> None:
        """A Function não deixa escolher quando a mensagem volta: grava uma cópia para a hora certa, e o Azure apaga a original."""
        held: _Held = message.handle
        if held.receipt:
            ask = {"popreceipt": held.receipt, "visibilitytimeout": min(delay, self.LONGEST)}
            self._service.ask("PUT", self._path(self._name, message.id), params=ask, unless=_LOST)
        else:
            self._post(self._name, self._copy(message), delay)

    def depth(self) -> Depth:
        """O Azure só conta o total. O que dá para ver agora está esperando; o escondido está sendo trabalhado ou espera a hora."""
        total = self._count(self._name)
        seen = len(self._take(self._name, self._BATCH, {"peekonly": "true"})) if total else 0
        waiting = total if seen == self._BATCH else min(seen, total)
        return Depth(waiting, total - waiting, self._count(self._poison))

    def dead(self, limit: int) -> list[Message]:
        """Até 32: o Azure não deixa espiar mais que isso."""
        found = (self._message(one.id, one.data, one.count) for one in self._take(self._poison, limit, {"peekonly": "true"}))
        return [message for message in found if message]

    def redrive(self, limit: int) -> int:
        moved = 0
        while moved < limit:
            taken = self._take(self._poison, limit - moved, {"visibilitytimeout": 60})
            if not taken:
                break
            for one in taken:  # primeiro guarda, depois apaga: morrer no meio repete, nunca perde
                self._post(self._name, {**_unwrap(one.data), "tries": 0})
                self._drop(self._poison, one.id, one.receipt)
            moved += len(taken)
        return moved

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _message(self, id: str, data: bytes, count: int, receipt: str = "") -> Message | None:
        said = _unwrap(data)
        body = said.get("body")
        if "file" in said:
            kept = self._files.get(said["file"])
            if kept is None:
                return None
            body = json.loads(kept)
        tries = said.get("tries")
        return Message(id, body, _Held(receipt, said.get("file", "")), (tries if type(tries) is int else 0) + count)

    @staticmethod
    def _copy(message: Message) -> dict[str, Any]:
        where = {"file": message.handle.file} if message.handle.file else {"body": message.body}
        return {**where, "tries": message.deliveries}

    def _post(self, queue: str, message: Mapping[str, Any], delay: int = 0) -> None:
        # Sem `messagettl=-1` o Azure apaga a mensagem em sete dias, lida ou não. Repetir é seguro: o motor descarta a segunda.
        _leave(self._service, queue, message, messagettl=-1, visibilitytimeout=min(max(0, delay), self.LONGEST))

    def _take(self, queue: str, limit: int, how: Mapping[str, Any]) -> list[_Raw]:
        page = self._service.ask("GET", self._path(queue), params={"numofmessages": max(1, min(limit, self._BATCH)), **how})
        return [_Raw(one.findtext("MessageId", ""), _decoded(one.findtext("MessageText", "")), one.findtext("PopReceipt", ""),
                     int(one.findtext("DequeueCount", "0"))) for one in xml.fromstring(page.body)]

    def _drop(self, queue: str, id: str, receipt: str) -> None:
        self._service.ask("DELETE", self._path(queue, id), params={"popreceipt": receipt}, unless=_LOST)

    def _count(self, queue: str) -> int:
        return int(self._service.ask("GET", f"/{queue}", params={"comp": "metadata"}).headers["x-ms-approximate-messages-count"])

    @staticmethod
    def _path(queue: str, id: str = "") -> str:
        return f"/{queue}/messages" + (f"/{urllib.parse.quote(id, safe='')}" if id else "")


def _leave(service: Service, queue: str, message: Mapping[str, Any], **ask: int) -> None:
    body = f"<QueueMessage><MessageText>{base64.b64encode(_text(message).encode()).decode()}</MessageText></QueueMessage>"
    service.ask("POST", f"/{queue}/messages", params=ask, data=body, headers={"content-type": "application/xml"}, repeat=True)


@dataclass(frozen=True, slots=True)
class _Raw:
    id: str
    data: bytes
    receipt: str
    count: int


_LOST = frozenset({"MessageNotFound", "PopReceiptMismatch"})  # o prazo acabou e a mensagem já é de outro, ou já saiu


def _decoded(text: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        return b""


def _unwrap(data: bytes) -> dict[str, Any]:
    """O que alguém pôs na fila à mão não pode quebrar a leitura das outras: vira uma mensagem vazia, e o motor diz que não a conhece."""
    try:
        said = json.loads(data)
    except ValueError:
        said = None
    return said if isinstance(said, dict) and (isinstance(said.get("body"), dict) or isinstance(said.get("file"), str)) else {"body": {}}


# Secrets -----------------------------------------------------------------------------------------------------------------------------
class KeyVault:
    """Um segredo por conexão, com o documento em JSON. Lê sempre do cofre: outro processo pode ter acabado de trocar o token.

    O documento que não cabe num segredo vai em partes, e no lugar dele fica a lista dos nomes delas, gravada por último: quem lê vê o de
    antes ou o novo, nunca metade de cada um. O nome de uma parte é sorteado porque o Azure prende por uma semana o que foi apagado.
    """

    LARGEST = 25_000  # bytes por segredo, o limite do Azure
    _API = {"api-version": "7.4"}

    def __init__(self, address: str, sign: Sign):
        self._service = Service("Key Vault", address, sign)

    def get(self, name: str) -> dict[str, Any] | None:
        for _ in range(3):
            said = json.loads(self._read(secret_name(name)) or "null")
            if not isinstance(said, list):
                return said
            parts = [self._read(one) for one in said]
            if None not in parts:
                return json.loads("".join(parts))
        raise Unavailable(f"The sign-in {name} is being changed right now.")  # alguém troca as partes mais depressa do que dá para ler

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        main, text, mark = secret_name(name), json.dumps(value), secrets.token_hex(4)  # só ASCII: cortar não parte nenhuma letra
        before = json.loads(self._read(main) or "null")
        parts = {}
        if len(text) > self.LARGEST:
            parts = {f"{main}-{mark}-{at // self.LARGEST}": text[at:at + self.LARGEST] for at in range(0, len(text), self.LARGEST)}
            text = json.dumps(list(parts))
        for secret, piece in [*parts.items(), (main, text)]:
            body = {"value": piece, "contentType": "application/json"}
            self._service.ask("PUT", f"/secrets/{secret}", params=self._API, json=body)
        for secret in before if isinstance(before, list) else ():
            self._service.ask("DELETE", f"/secrets/{secret}", params=self._API, unless={"SecretNotFound"})

    def _read(self, secret: str) -> str | None:
        found = self._service.ask("GET", f"/secrets/{secret}", params=self._API, unless={"SecretNotFound"})
        return found.json()["value"] if found else None


def secret_name(name: str) -> str:
    """O Key Vault só aceita letra, número e `-`, e não diferencia maiúscula. O nome que muda leva um resumo: dois nunca viram um."""
    if re.fullmatch(r"[a-z0-9-]{1,100}", name):
        return name
    return f"{re.sub(r'[^a-z0-9]+', '-', name.lower())[:80]}-{hashlib.sha256(name.encode()).hexdigest()[:12]}"


# Jobs --------------------------------------------------------------------------------------------------------------------------------
class ContainerJobs:
    """Um job só do Container Apps para todos os nós longos ou com navegador. O id de uma execução é o nome que o Azure dá a ela.

    O pedido (`payload`) vai num arquivo com esse nome, que o contêiner espera aparecer: assim nada passa por argumento nem ambiente.
    """

    _STATES = {"Processing": "starting", "Running": "running", "Unknown": "running", "Succeeded": "done"}
    _API = {"api-version": "2025-07-01"}
    _WAIT = 30  # tentativas de 2 segundos

    def __init__(self, address: str, sign: Sign, files: Blobs, version: str, sleep: Callable[[float], None] = time.sleep):
        self._service = Service("Container Apps", address, sign)
        self._origin = "/".join(address.split("/")[:3]) + "/"
        self._files = files
        self._version = version
        self._sleep = sleep

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        """O código é o de quem pediu: `code/` só guarda os últimos, e o que foi publicado com o app pode já ter saído."""
        if node.startswith("@"):  # nunca no contêiner que tem os logins do pipeline
            raise PlaceError("This pipeline cannot be fixed with the Mac closed yet. Review it and publish it again.")
        name = self._begin()
        order = {"node": node, "version": payload.get("code") or self._version, "payload": payload}
        self._files.put(job_file(name), _text(order).encode(), type="application/json")
        return name

    def _begin(self) -> str:
        """O Azure responde com o nome da execução na hora, ou com um endereço que o diz quando ela começar."""
        said = self._service.ask("POST", "/start", params=self._API)
        where = said.headers.get("location", "")
        for _ in range(self._WAIT):
            name = (said.json() or {}).get("name")
            if name:
                return name
            if not where.startswith(self._origin):  # o token só vai para o mesmo endereço
                break
            self._sleep(2)
            said = self._service.ask("GET", where)
        raise PlaceError("Container Apps did not say which job started.")

    def state(self, job: str) -> str:
        found = self._service.ask("GET", f"/executions/{urllib.parse.quote(job, safe='')}", params=self._API, unless={404})
        return self._STATES.get(found.json()["properties"]["status"], "failed") if found else "gone"

    def stop(self, job: str) -> None:
        self._service.ask("POST", f"/executions/{urllib.parse.quote(job, safe='')}/stop", params=self._API, unless={404})


class FixJobs:
    """O job dos nós, quando há, e os dois do conserto, que ninguém daqui começa: quem pode começar um job do Container Apps pode trocar o
    que ele roda. O motor deixa o pedido em Files e o número dele na fila do papel, e é o Azure que olha a fila e abre o contêiner. O que
    houve depois está nos dois arquivos de `mark`. O id de um pedido é `@think/<número>`.
    """

    _LATE = 60  # segundos de folga: entre a hora que se escreve e a que se lê, e entre o relógio de um e o do outro

    def __init__(self, nodes: ContainerJobs | None, queues: str, sign: Sign, files: Blobs, now: Clock = time.time):
        self.nodes = nodes
        self._service = Service("Storage Queue", queues, sign, StorageQueue.VERSION)
        self._files = files
        self._now = now

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        if node in repair.SECONDS:
            name = uuid.uuid4().hex
            order = {"payload": payload, "at": self._now()}
            self._files.put(fix_file(name), _text(order).encode(), type="application/json")
            # Passado este tempo o Azure apaga a mensagem: a que ninguém consegue ler não fica abrindo contêiner para sempre.
            _leave(self._service, _queue(node), {"order": name}, messagettl=repair.WAITS)
            return f"{node}/{name}"
        if self.nodes is None:
            raise PlaceError(f"This pipeline has no container for {node}. Review it and publish it again.")
        return self.nodes.start(node, payload)

    def state(self, job: str) -> str:
        """Quem não começou a tempo não começa mais, e quem começou e não disse o fim no tempo dele morreu no meio."""
        role, _, name = job.rpartition("/")
        if role not in repair.SECONDS:
            return self.nodes.state(name) if self.nodes else "gone"
        if ended := self._read(mark(role, name, "ended")):
            return "done" if ended["ok"] else "failed"
        if began := self._read(mark(role, name, "began")):
            return "running" if self._now() <= began["at"] + repair.SECONDS[role] + self._LATE else "gone"
        order = self._read(fix_file(name))
        return "starting" if order and self._now() <= order["at"] + repair.WAITS + self._LATE else "gone"

    def stop(self, job: str) -> None:
        """Os dois do conserto acabam sozinhos no tempo deles: parar um job é um direito que o motor não tem."""
        if self.nodes and not job.startswith("@"):
            self.nodes.stop(job)

    def check(self) -> None:
        """A permissão nas duas filas já vale? Só se sabe pondo uma mensagem: esta não pede nada, e some em um segundo."""
        for role in repair.SECONDS:
            _leave(self._service, _queue(role), {}, messagettl=1)

    def _read(self, key: str) -> dict[str, Any] | None:
        data = self._files.get(key)
        return json.loads(data) if data else None


def _queue(role: str) -> str:
    return role.removeprefix("@")


def job_file(name: str) -> str:
    return f"jobs/{name}.json"


def fix_file(name: str) -> str:
    return f"{repair.ORDERS}{name}.json"


def mark(role: str, name: str, what: str) -> str:
    """O que um dos dois conta de um pedido: `began` ou `ended`. Fica numa pasta onde só ele cria, então o motor lê e não inventa."""
    return f"{repair.WRITES[role][0]}jobs/{name}.{what}.json"
