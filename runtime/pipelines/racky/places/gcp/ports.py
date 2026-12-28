"""Os contratos de `racky.ports` no Google Cloud: Cloud Storage, Firestore, Pub/Sub, Secret Manager e Cloud Run jobs, por HTTP com token.

O mesmo `Place` serve dentro da nuvem (conta de serviço) e no Mac (login da pessoa): só muda o `Token`.
"""

from __future__ import annotations

import base64
import datetime as dt
import email
import hashlib
import json
import math
import re
import secrets
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky.places import repair
from racky.places.gcp import names as naming
from racky.places.gcp.api import Google, Refused
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, Place, PlaceError, Unavailable, newest_first_key
from racky.values import dumps

Clock = Callable[[], float]
_HALF = re.compile("[\ud800-\udfff]")
_PARALLEL = 8  # chamadas ao mesmo tempo ao Firestore e ao Cloud Storage


def place(google: Google, pipeline: str, names: Mapping[str, str], version: str = "", *, now: Clock = time.time, keep: float = 0,
          measures: bool = True) -> Place:
    """`names` é o que `names.names` deu na criação: o mesmo em `Deployment.names` e em `RACKY_NAMES`. `version` é a do código que foi
    publicado. `keep`: segundos que um segredo lido fica na memória, só para quem nunca troca um. `measures`: se a fila pode perguntar ao
    Cloud Monitoring quantas mensagens esperam."""
    files = StorageFiles(google, names["bucket"])
    state = FirestoreState(google, f"projects/{names['project']}/databases/{names['database']}/documents", pipeline, now)
    queue = PubSubQueue(google, files, state, names, now, measures)
    jobs = RunJobs(google, files, names) if any(name.startswith("job:") for name in names) else None
    info = {"region": names["region"], "address": names.get("address", ""), "worker": "Cloud Run", "version": version,
            "parallel": _PARALLEL}
    return Place("gcp", pipeline, files, state, queue, ManagerSecrets(google, names, keep), jobs, info)


def text_of(value: Any) -> str:
    """JSON que volta idêntico. Meio emoji (existe em texto cortado por um app) não cabe em UTF-8 e vai escapado."""
    return _HALF.sub(lambda found: f"\\u{ord(found[0]):04x}", dumps(value))


def _some(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    return (items[start:start + size] for start in range(0, len(items), size))


class StorageFiles:
    def __init__(self, google: Google, bucket: str):
        self._google = google
        self._bucket = bucket

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        ask = {"uploadType": "media", "name": key, "ifGenerationMatch": "0" if if_absent else None, "fields": "name"}
        try:
            self._google.call("storage", "POST", f"upload/storage/v1/b/{self._bucket}/o", params=ask, data=data,
                              headers={"content-type": type}, timeout=120)
        except Refused as error:
            if error.status != 412:
                raise
            return error.repeated and self.holds(key, data)  # a nossa primeira tentativa pode ter gravado sem a resposta chegar
        return True

    def get(self, key: str) -> bytes | None:
        try:
            return self._google.call("storage", "GET", self._path(key), params={"alt": "media"}, timeout=120).body
        except Refused as error:
            if _absent(error):
                return None
            raise

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        found: list[FileInfo] = []
        ask = {"prefix": prefix, "startOffset": after or None, "fields": "items(name,size,updated),nextPageToken"}
        while len(found) < limit:
            size = min(1000, limit - len(found) + 1)  # `startOffset` traz o próprio `after` junto
            page = self._google.call("storage", "GET", f"storage/v1/b/{self._bucket}/o", params={**ask, "maxResults": str(size)}).json()
            found += [FileInfo(one["name"], int(one["size"]), _seconds(one["updated"]))
                      for one in page.get("items", ()) if one["name"] != after]
            ask["pageToken"] = page.get("nextPageToken")
            if not ask["pageToken"]:
                break
        return found[:limit]

    def delete(self, keys: Iterable[str]) -> None:
        waiting = list(keys)
        for attempt in range(1, self._google.tries + 1):
            waiting = [key for some in _some(waiting, 100) for key in self._delete(some)]
            if not waiting:
                return
            self._google.wait(attempt)
        raise Unavailable(f"Cloud Storage did not delete {len(waiting)} files.")

    def _delete(self, keys: Sequence[str]) -> list[str]:
        """Até 100 num pedido só. Devolve as que o Google pediu para tentar de novo: ele responde uma por uma, na mesma ordem."""
        mark = f"racky{secrets.token_hex(16)}"
        head = f"--{mark}\r\ncontent-type: application/http\r\n\r\n"
        parts = "".join(f"{head}DELETE /{self._path(key)} HTTP/1.1\r\n\r\n\r\n" for key in keys)
        answer = self._google.call("storage", "POST", "batch/storage/v1", data=f"{parts}--{mark}--\r\n",
                                   headers={"content-type": f"multipart/mixed; boundary={mark}"})
        said = email.message_from_bytes(b"content-type: " + answer.headers["content-type"].encode() + b"\r\n\r\n" + answer.body)
        again = []
        for key, part in zip(keys, said.get_payload(), strict=True):
            status = int(part.get_payload().split(None, 2)[1])
            if status == 429 or status >= 500:
                again.append(key)
            elif status >= 300 and status != 404:
                raise PlaceError(f"Cloud Storage did not delete {key}: it answered {status}.")
        return again

    def holds(self, key: str, data: bytes) -> bool:
        """Se o arquivo está lá, com exatamente este conteúdo."""
        try:
            stored = self._google.call("storage", "GET", self._path(key), params={"fields": "md5Hash"}).json()
        except Refused as error:
            if _absent(error):
                return False
            raise
        return stored.get("md5Hash") == base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()

    def _path(self, key: str) -> str:
        return f"storage/v1/b/{self._bucket}/o/{urllib.parse.quote(key, safe='')}"


class FixFiles(StorageFiles):
    """Para o pensador e o juiz, que não podem listar: o Google não diz a eles que um arquivo não existe, diz que é proibido. As pastas de
    cada um são conferidas antes (`repair.Drawer`), então aqui proibido é o que ainda não chegou."""

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        """Só criam: por cima de um arquivo que já está lá, o Google pode dizer que falta a permissão de apagar, e não que ele existe."""
        try:
            return super().put(key, data, if_absent=if_absent, type=type)
        except Refused as error:
            if if_absent and error.status == 403 and "storage.objects.delete" in str(error):
                return False
            raise

    def get(self, key: str) -> bytes | None:
        try:
            return super().get(key)
        except Refused as error:
            if error.status == 403:
                return None
            raise

    def holds(self, key: str, data: bytes) -> bool:
        """Quem não lê o que grava não sabe de quem é o que já está lá. Na dúvida é de outro: parar é melhor que pagar duas vezes."""
        return False


def _absent(error: Refused) -> bool:
    """Falta o arquivo. Se falta o bucket, nada está certo."""
    return error.status == 404 and "bucket does not exist" not in str(error)


class FirestoreState:
    """Um documento em `racky/<pipeline>/parts/<part>/racky-<pipeline>/<key>`. O banco é de todos os pipelines do projeto; o grupo de coleções, só
    deste: é por ele que o vencido some sozinho e que apagar o pipeline leva tudo de uma vez. `put` guarda o JSON inteiro em `data`; `add` soma no
    mapa `sum`, um número por nome.

    A versão é a hora da última gravação, mais o prazo quando há um. O Firestore não muda essa hora quando a gravação não muda nada: por
    isso cada uma leva uma marca sorteada. Ela também reconhece a nossa própria gravação quando a resposta se perde e o pedido repete: sem
    isso um `put(ABSENT)` repetido diria que outro ganhou, e um `add` repetido somaria duas vezes.
    """

    _CHANGED = frozenset({"ALREADY_EXISTS", "FAILED_PRECONDITION", "NOT_FOUND"})  # o documento não estava como a condição pedia

    def __init__(self, google: Google, root: str, pipeline: str, now: Clock = time.time):
        self._google = google
        self._root = root
        self._parts, self._group = f"racky/{pipeline}/parts", f"racky-{pipeline}"
        self._now = now

    def get(self, part: str, key: str) -> Doc | None:
        found = self._read(self._name(part, key))
        return _doc(found) if found and self._alive(found) else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        name, mark = self._name(part, key), secrets.token_hex(8)
        fields = {"data": {"stringValue": text_of(data)}, **self._marks(mark, ttl)}
        rule = None if expect is ANY else {"exists": False} if expect is ABSENT else self._same(expect)
        while True:
            try:
                written = self._commit({"update": {"name": name, "fields": fields}}, rule)
                return _version({"fields": fields, **written})
            except Refused as error:
                if rule is None or error.kind not in self._CHANGED:
                    raise
            found = self._read(name)
            if found and _mark(found) == mark:
                return _version(found)
            if expect is not ABSENT or (found and self._alive(found)):
                raise Conflict("The document changed since it was read.")
            rule = {"updateTime": found["updateTime"]} if found else {"exists": False}  # venceu, mas o Firestore ainda não apagou

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        name, mark = self._name(part, key), secrets.token_hex(8)
        problem: PlaceError = Unavailable("Firestore is too busy to add now.")
        for attempt in range(1, self._google.tries + 1):
            found = self._read(name)
            if found and _mark(found) == mark:  # a soma já tinha entrado; só a resposta se perdeu
                return _doc(found).data
            unchanged = {"updateTime": found["updateTime"]} if found else {"exists": False}
            try:
                if found and not self._alive(found):
                    return self._start_again(name, unchanged, amounts, self._marks(mark, ttl))
                # A condição só na primeira vez: ela recusa a cópia que o cliente HTTP manda quando uma conexão cai. Se outros estão
                # somando ao mesmo tempo ela atrapalha, e a soma sem condição também não perde nada.
                sums = self._sum(name, unchanged if attempt == 1 else None, amounts, self._marks(mark, ttl))
                return {**(_doc(found).data if found else {}), **sums}
            except Unavailable as error:
                problem = error
                self._google.wait(attempt)
            except Refused as error:
                if error.kind not in self._CHANGED:
                    raise
        raise problem

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        name = self._name(part, key)
        try:
            self._commit({"delete": name}, None if expect is ANY else {"updateTime": expect.partition("~")[0]})
        except Refused as error:
            if expect is ANY or error.kind not in self._CHANGED:
                raise
            found = self._read(name)
            if found and self._alive(found):
                raise Conflict("The document changed since it was read.") from None

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        found: list[Doc] = []
        size = limit
        while len(found) < limit:
            page = self._page(part, after, until, size)
            found += [_doc(one) for one in page if self._alive(one)]
            if len(page) < size:
                break
            after, size = _key(page[-1]["name"]), max(100, size)  # os vencidos que ainda não saíram podem vir em bando
        return found[:limit]

    def tidy(self, now: float) -> int:
        """O Firestore apaga sozinho pelo campo `expires`, quase sempre no mesmo dia."""
        return 0

    def forget(self, part: str, keys: Iterable[str]) -> None:
        """Apaga vários de uma vez. Só a fila usa."""
        for some in _some(list(keys), 100):
            self._call("commit", json={"writes": [{"delete": self._name(part, key)} for key in some]})

    def count(self, part: str) -> int:
        """Quantos há, sem ler um por um. Só a fila usa: nas partes dela nada vence."""
        ask = {"structuredQuery": {"from": [{"collectionId": self._group}]}, "aggregations": [{"alias": "n", "count": {}}]}
        answer = self._call("runAggregationQuery", part, json={"structuredAggregationQuery": ask}).json()
        return next(int(one["result"]["aggregateFields"]["n"]["integerValue"]) for one in answer if "result" in one)

    def _sum(self, name: str, rule: Mapping[str, Any] | None, amounts: Mapping[str, int], marks: Mapping[str, Any]) -> dict[str, int]:
        sums = [{"fieldPath": f"sum.{_quoted(field)}", "increment": _whole(amount)} for field, amount in amounts.items()]
        write = {"update": {"name": name, "fields": marks}, "updateMask": {"fieldPaths": sorted(marks)}, "updateTransforms": sums}
        after = self._commit(write, rule, repeat=False).get("transformResults", ())
        return {field: int(value["integerValue"]) for field, value in zip(amounts, after, strict=True)}

    def _start_again(self, name: str, rule: Mapping[str, Any], amounts: Mapping[str, int], marks: Mapping[str, Any]) -> dict[str, int]:
        sums = {"mapValue": {"fields": {field: _whole(amount) for field, amount in amounts.items()}}}
        self._commit({"update": {"name": name, "fields": {"sum": sums, **marks}}}, rule)
        return dict(amounts)

    def _page(self, part: str, after: str, until: str | None, size: int) -> list[dict[str, Any]]:
        edges = [("GREATER_THAN", after), ("LESS_THAN_OR_EQUAL", until)]
        rules = [{"fieldFilter": {"field": {"fieldPath": "__name__"}, "op": op, "value": {"referenceValue": self._name(part, edge)}}}
                 for op, edge in edges if edge]
        ask: dict[str, Any] = {"from": [{"collectionId": self._group}], "limit": size,
                               "orderBy": [{"field": {"fieldPath": "__name__"}, "direction": "ASCENDING"}]}
        if rules:
            ask["where"] = {"compositeFilter": {"op": "AND", "filters": rules}}
        return [one["document"] for one in self._call("runQuery", part, json={"structuredQuery": ask}).json() if "document" in one]

    def _read(self, name: str) -> dict[str, Any] | None:
        """O documento como o Firestore guarda, vencido ou não."""
        return next((one["found"] for one in self._call("batchGet", json={"documents": [name]}).json() if "found" in one), None)

    def _commit(self, write: Mapping[str, Any], rule: Mapping[str, Any] | None = None, *, repeat: bool = True) -> dict[str, Any]:
        full = {**write, "currentDocument": rule} if rule else write
        return self._call("commit", json={"writes": [full]}, repeat=repeat).json()["writeResults"][0]

    def _call(self, verb: str, part: str = "", **options: Any) -> Any:
        """Todo pedido é um POST: a chave, que pode ser um e-mail, vai no corpo e nunca no endereço."""
        inside = f"/{self._parts}/{urllib.parse.quote(_id(part), safe='')}" if part else ""
        return self._google.call("firestore", "POST", f"{self._root}{inside}:{verb}", **options)

    def _name(self, part: str, key: str) -> str:
        return f"{self._root}/{self._parts}/{_id(part)}/{self._group}/{_id(key)}"

    def _same(self, version: str) -> dict[str, str]:
        stamp, _, end = version.partition("~")
        if end and _seconds(end) <= self._now():
            raise Conflict("The document expired since it was read.")
        return {"updateTime": stamp}

    def _alive(self, found: Mapping[str, Any]) -> bool:
        end = _end(found)
        return not end or _seconds(end) > self._now()

    def _marks(self, mark: str, ttl: int | None) -> dict[str, Any]:
        if ttl is None:
            return {"mark": {"stringValue": mark}}
        end = dt.datetime.fromtimestamp(math.ceil(self._now() + ttl), dt.timezone.utc)
        return {"mark": {"stringValue": mark}, "expires": {"timestampValue": end.strftime("%Y-%m-%dT%H:%M:%SZ")}}


def _id(key: str) -> str:
    """A chave como nome de documento, na mesma ordem. Barra não pode; `.`, `..` e `__x__` também não, e a letra da frente resolve."""
    return "k" + key.replace(".", "..").replace("/", ".~")


def _key(name: str) -> str:
    return re.sub(r"\.([.~])", lambda found: "." if found[1] == "." else "/", name.rpartition("/")[2][1:])


def _doc(found: Mapping[str, Any]) -> Doc:
    fields = found["fields"]
    if "data" in fields:
        data = json.loads(fields["data"]["stringValue"])
    else:
        sums = fields.get("sum", {}).get("mapValue", {}).get("fields", {})
        data = {field: int(value["integerValue"]) for field, value in sums.items()}
    return Doc(_key(found["name"]), data, _version(found))


def _version(found: Mapping[str, Any]) -> str:
    end = _end(found)
    return f"{found['updateTime']}~{end}" if end else found["updateTime"]


def _end(found: Mapping[str, Any]) -> str:
    return found["fields"].get("expires", {}).get("timestampValue", "")


def _mark(found: Mapping[str, Any]) -> str:
    return found["fields"]["mark"]["stringValue"]


def _whole(amount: int) -> dict[str, str]:
    return {"integerValue": str(amount)}


def _quoted(field: str) -> str:
    """Nome de campo com qualquer letra dentro de um caminho do Firestore."""
    return "`" + field.replace("\\", "\\\\").replace("`", "\\`") + "`"


def _seconds(stamp: str) -> float:
    return dt.datetime.fromisoformat(stamp).timestamp()


class Foreign(PlaceError):
    """Uma mensagem que alguém publicou à mão no tópico. Tentar de novo daria sempre no mesmo."""


@dataclass(slots=True)
class Handle:
    """Como confirmar uma mensagem. Sem `receipt` ela chegou por push, e quem confirma é a resposta HTTP do `entry`: ele olha `done`."""

    receipt: str = ""
    file: str = ""
    done: bool = False


class PubSubQueue:
    """Um tópico com entrega por push. O que o Pub/Sub não sabe fazer fica no State: esperar (`later`) e guardar o que morreu (`dead`).

    Toda mensagem é um envelope JSON, igual no tópico e no State: `{"body": {...}}` ou, quando é grande, `{"file": "queue/<id>.json"}`.
    `tries` são as entregas de antes da última espera, que o Pub/Sub não conhece: para ele a mensagem que volta é nova.
    """

    INLINE = 250_000   # bytes: cabe no State, mesmo com todas as aspas escapadas
    _BATCH = 7_000_000  # letras de base64 por pedido; o Pub/Sub aceita 10 MB

    def __init__(self, google: Google, files: StorageFiles, state: FirestoreState, names: Mapping[str, str], now: Clock = time.time,
                 measures: bool = True):
        self._google = google
        self._files = files
        self._state = state
        self._project = names["project"]
        self._name = names["topic"]
        self._now = now
        self._measures = measures

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        self._give([self._wrap(body) for body in bodies], delay)

    def receive(self, limit: int, lease: int) -> list[Message]:
        """Só para testes: uma assinatura com push não aceita este pedido."""
        self.due()
        ask = {"maxMessages": limit, "returnImmediately": True}
        got = self._subscription("pull", ask).get("receivedMessages", [])
        if got:
            self._subscription("modifyAckDeadline", {"ackIds": [one["ackId"] for one in got], "ackDeadlineSeconds": lease})
        opened = [self._open(one, Handle(one["ackId"])) for one in got]
        return [message for message in opened if message]

    def given(self, envelope: Mapping[str, Any]) -> Message | None:
        """A mensagem que o Pub/Sub entregou por push. None: alguém já terminou esta."""
        return self._open(envelope, Handle())

    def ack(self, message: Message) -> None:
        self._confirm(message.handle)
        if message.handle.file:
            self._files.delete([message.handle.file])

    def retry(self, message: Message, delay: int) -> None:
        file = message.handle.file
        self._give([{**({"file": file} if file else {"body": message.body}), "tries": message.deliveries}], delay)
        self._confirm(message.handle)

    def due(self) -> int:
        """O relógio chama: o que já esperou volta para o tópico. Publica e só depois apaga: morrer no meio repete, nunca perde."""
        moved = 0
        while docs := self._state.list("later", until=_due(self._now() + 0.001)):
            self._publish([doc.data for doc in docs])
            self._state.forget("later", [doc.key for doc in docs])
            moved += len(docs)
        return moved

    def bury(self, envelope: Mapping[str, Any]) -> None:
        """O Pub/Sub desistiu de entregar esta ao trabalho. Fica no State até alguém mandar de volta."""
        message = envelope["message"]
        times = int(message.get("attributes", {}).get("CloudPubSubDeadLetterSourceDeliveryCount", 1))
        packet = _packet(message)
        key = newest_first_key(_seconds(message["publishTime"]), message["messageId"])
        self._state.put("dead", key, {**packet, "tries": packet.get("tries", 0) + times})

    def depth(self) -> Depth:
        """O Pub/Sub conta com alguns minutos de atraso; o que espera a hora (`later`) e o que morreu é exato."""
        later, dead = self._state.count("later"), self._state.count("dead")
        if not self._measures:
            return Depth(later, 0, dead)
        alive, working = self._measure("num_unacked_messages_by_region"), self._measure("num_outstanding_messages")
        return Depth(max(0, alive - working) + later, working, dead)

    def dead(self, limit: int) -> list[Message]:
        return [Message(doc.key, self._body(doc.data) or {}, None, doc.data["tries"]) for doc in self._state.list("dead", limit=limit)]

    def redrive(self, limit: int) -> int:
        docs = self._state.list("dead", limit=limit)
        self._publish([{**doc.data, "tries": 0} for doc in docs])
        self._state.forget("dead", [doc.key for doc in docs])
        return len(docs)

    def _wrap(self, body: Mapping[str, Any]) -> dict[str, Any]:
        data = text_of(body).encode()
        if len(data) <= self.INLINE:
            return {"body": body}
        file = f"queue/{secrets.token_hex(12)}.json"
        self._files.put(file, data, type="application/json")
        return {"file": file}

    def _give(self, packets: Sequence[Mapping[str, Any]], delay: int) -> None:
        if delay <= 0:
            return self._publish(packets)
        due = _due(self._now() + delay)
        for i, packet in enumerate(packets):
            self._state.put("later", f"{due}-{i:04d}-{secrets.token_hex(8)}", packet)

    def _publish(self, packets: Sequence[Mapping[str, Any]]) -> None:
        for some in _batches([base64.b64encode(text_of(packet).encode()).decode() for packet in packets], self._BATCH):
            self._google.call("pubsub", "POST", f"projects/{self._project}/topics/{self._name}:publish",
                              json={"messages": [{"data": data} for data in some]})

    def _open(self, envelope: Mapping[str, Any], handle: Handle) -> Message | None:
        packet = _packet(envelope["message"])
        handle.file = packet.get("file", "")
        body = self._body(packet)
        message = Message(envelope["message"]["messageId"], body or {}, handle, packet.get("tries", 0) + envelope.get("deliveryAttempt", 1))
        if body is None:
            self._confirm(handle)
            return None
        return message

    def _body(self, packet: Mapping[str, Any]) -> dict[str, Any] | None:
        """None: o arquivo já foi apagado, então alguém terminou esta mensagem."""
        if "file" not in packet:
            return packet["body"]
        data = self._files.get(packet["file"])
        return None if data is None else json.loads(data)

    def _confirm(self, handle: Handle) -> None:
        handle.done = True
        if handle.receipt:
            self._subscription("acknowledge", {"ackIds": [handle.receipt]})

    def _subscription(self, verb: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._google.call("pubsub", "POST", f"projects/{self._project}/subscriptions/{self._name}:{verb}", json=body).json() or {}

    def _measure(self, metric: str) -> int:
        """A última medida, somando as regiões. Sem medida nenhuma nos últimos minutos, a fila está parada e vazia."""
        now = self._now()
        ask = {"filter": f'metric.type="pubsub.googleapis.com/subscription/{metric}" AND resource.labels.subscription_id="{self._name}"',
               "interval.startTime": _stamp(now - 600), "interval.endTime": _stamp(now)}
        series = self._google.call("monitoring", "GET", f"projects/{self._project}/timeSeries", params=ask).json().get("timeSeries", ())
        return sum(int(one["points"][0]["value"]["int64Value"]) for one in series)


def _packet(message: Mapping[str, Any]) -> dict[str, Any]:
    try:
        packet = json.loads(base64.b64decode(message.get("data", "")))
    except ValueError:
        packet = None
    if not isinstance(packet, dict) or not (isinstance(packet.get("file"), str) or isinstance(packet.get("body"), dict)):
        raise Foreign(f"Message {message.get('messageId')} was not written by Racky.")
    return packet


def _due(at: float) -> str:
    return f"{int(at * 1000):013d}"


def _stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _batches(texts: Sequence[str], size: int) -> Iterator[list[str]]:
    """Até 1.000 mensagens e `size` letras por pedido."""
    batch: list[str] = []
    total = 0
    for text in texts:
        if batch and (len(batch) == 1000 or total + len(text) > size):
            yield batch
            batch, total = [], 0
        batch.append(text)
        total += len(text)
    if batch:
        yield batch


class ManagerSecrets:
    """Um segredo por conexão, com uma versão só: cada versão guardada é cobrada todo mês, e um app que troca o token de hora em hora
    deixaria centenas."""

    def __init__(self, google: Google, names: Mapping[str, str], keep: float = 0):
        self._google = google
        self._names = names
        self._keep = keep
        self._kept: dict[str, tuple[float, dict[str, Any] | None]] = {}

    def get(self, name: str) -> dict[str, Any] | None:
        until, value = self._kept.get(name, (0.0, None))
        if time.monotonic() < until:
            return value
        try:
            given = self._google.call("secrets", "GET", f"{self._path(name)}/versions/latest:access").json()
            value = json.loads(base64.b64decode(given["payload"]["data"]))
        except Refused as error:
            if error.status != 404:
                raise
            value = None
        if self._keep:
            self._kept[name] = (time.monotonic() + self._keep, value)
        return value

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        try:
            new = self._version(name, value)
        except Refused as error:
            if error.status != 404:
                raise
            self._create(name)
            new = self._version(name, value)
        self._kept.pop(name, None)
        number = int(new.rpartition("/")[2])
        alive = self._google.call("secrets", "GET", f"{self._path(name)}/versions", params={"filter": "state:ENABLED"}).json()
        for one in alive.get("versions", ()):
            if int(one["name"].rpartition("/")[2]) < number:  # uma mais nova que a nossa é de outro processo, e vale mais
                self._google.call("secrets", "POST", f"{one['name']}:destroy", json={})

    def _version(self, name: str, value: Mapping[str, Any]) -> str:
        data = base64.b64encode(text_of(value).encode()).decode()
        return self._google.call("secrets", "POST", f"{self._path(name)}:addVersion", json={"payload": {"data": data}}).json()["name"]

    def _create(self, name: str) -> None:
        """Só o login da pessoa pode. Dentro da nuvem todo segredo já existe: é a criação do pipeline que os faz."""
        body = {"replication": {"userManaged": {"replicas": [{"location": self._names["region"]}]}},
                "labels": {"racky-managed": "true", "racky-pipeline": self._names["base"].removeprefix("racky-")}}
        self._google.call("secrets", "POST", f"projects/{self._names['project']}/secrets", json=body,
                          params={"secretId": naming.secret(self._names["base"], name)})

    def _path(self, name: str) -> str:
        return f"projects/{self._names['project']}/secrets/{naming.secret(self._names['base'], name)}"


class RunJobs:
    """Um Cloud Run job por nó longo ou com navegador, e um para cada papel do conserto. O pedido vai num arquivo: variável de ambiente é
    pequena e aparece no console. O de um conserto vai depois de começar, num arquivo com o nome da execução, onde quem conserta lê: o motor
    não tem permissão de mudar nada ao começar um destes."""

    def __init__(self, google: Google, files: StorageFiles, names: Mapping[str, str]):
        self._google = google
        self._files = files
        self._names = names
        self._path = f"projects/{names['project']}/locations/{names['region']}/jobs"

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        job = self._names.get(f"job:{node}")
        if job is None:
            raise PlaceError(f'The step "{node}" has no container in Google Cloud yet. Update the pipeline there first.')
        order, asked = text_of(payload).encode(), dict[str, Any]()
        if node not in repair.READS:
            file = f"jobs/{secrets.token_hex(12)}.json"
            self._files.put(file, order, type="application/json")
            asked = {"overrides": {"containerOverrides": [{"env": [{"name": "RACKY_JOB", "value": file}]}]}}
        self._google.close()  # numa conexão já usada, se ela cair, o cliente HTTP refaz o pedido sozinho: seriam dois contêineres
        started = self._google.call("run", "POST", f"{self._path}/{job}:run", json=asked, repeat=False).json()
        run = started["metadata"]["name"].rpartition("/")[2]
        if node in repair.READS:
            self._files.put(f"{repair.ORDERS}{run}.json", order, type="application/json")
        return f"{job}/{run}"

    def state(self, job: str) -> str:
        try:
            run = self._google.call("run", "GET", self._execution(job)).json()
        except Refused as error:
            if error.status == 404:
                return "gone"
            raise
        if run.get("completionTime"):
            return "done" if run.get("succeededCount") else "failed"
        return "running" if run.get("runningCount") else "starting"

    def stop(self, job: str) -> None:
        try:
            self._google.call("run", "POST", f"{self._execution(job)}:cancel", json={})
        except Refused:
            if self.state(job) not in ("done", "failed", "gone"):  # quem já acabou não tem o que parar
                raise

    def _execution(self, job: str) -> str:
        name, _, run = job.partition("/")
        return f"{self._path}/{name}/executions/{run}"
