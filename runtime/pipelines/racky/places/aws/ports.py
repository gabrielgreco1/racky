"""Os contratos de `racky.ports` na AWS: S3, DynamoDB, SQS, Parameter Store, Fargate e Lambda, por HTTP com a nossa assinatura.

O mesmo `Place` serve dentro da nuvem (papel da função ou da tarefa) e no Mac (login da pessoa): só muda o `Login`.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import secrets
import time
import urllib.parse
import xml.etree.ElementTree as xml
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

from racky.http import Response
from racky.places import repair
from racky.places.aws.api import Access, Refused
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, Place, PlaceError, Unavailable
from racky.values import dumps

Clock = Callable[[], float]
_ODD = re.compile("[\ud800-\udfff\ufffe\uffff]")


def place(access: Access, pipeline: str, names: Mapping[str, str], *, now: Clock = time.time, keep: float = 0,
          info: Mapping[str, Any] | None = None) -> Place:
    """`names` são os nomes que a criação devolveu: os mesmos em `Deployment.names` e nas variáveis `RACKY_*` da função."""
    files = S3Files(access, names["bucket"])
    queue = SqsQueue(access, names["queue"], names["dead"], files, now)
    jobs: FargateJobs | FixJobs | None = FargateJobs(access, files, names) if names.get("cluster") else None
    if names.get("think"):
        jobs = FixJobs(access, names, jobs, now)
    state = DynamoState(access, names["table"], now)
    return Place("aws", pipeline, files, state, queue, SsmSecrets(access, pipeline, keep), jobs, dict(info or {}))


def labels(pipeline: str) -> dict[str, str]:
    """Os rótulos de tudo que é criado. Sem eles o Racky não apaga nem troca."""
    return {"racky-managed": "true", "racky-pipeline": pipeline}


def text_of(value: Any) -> str:
    """JSON que volta idêntico. O que o DynamoDB e a SQS não guardam como letra (meio emoji, U+FFFE) vai escapado."""
    return _ODD.sub(lambda found: f"\\u{ord(found[0]):04x}", dumps(value))


def _some(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    return (items[start:start + size] for start in range(0, len(items), size))


class S3Files:
    _MARK = "x-amz-meta-racky"

    def __init__(self, access: Access, bucket: str):
        self._access = access
        self._bucket = f"{access.endpoint}/{bucket}" if access.endpoint else f"https://{bucket}.s3.{access.region}.amazonaws.com"

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        mine = secrets.token_hex(8)
        headers = {"content-type": type, **({"if-none-match": "*", self._MARK: mine} if if_absent else {})}
        response = self._send("PUT", key, headers=headers, data=data, timeout=self._access.timeout + len(data) / 1e5)  # o prazo é do envio inteiro
        if response.status == 412:  # já existe; com a nossa marca, quem gravou fomos nós e só a resposta se perdeu
            return self._ours(key, mine)
        if response.status != 200:
            raise Refused("PutObject", response)
        return True

    def get(self, key: str) -> bytes | None:
        response = self._send("GET", key)
        if response.status == 200:
            return response.body
        error = Refused("GetObject", response)
        if error.kind == "NoSuchKey":
            return None
        raise error

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        found: list[FileInfo] = []
        ask = {"list-type": "2", "prefix": prefix, "start-after": after or None}
        while len(found) < limit:
            page = self._page("ListObjects", "GET", params={**ask, "max-keys": str(min(1000, limit - len(found)))})
            for one in page.iterfind("{*}Contents"):
                at = dt.datetime.fromisoformat(one.findtext("{*}LastModified", ""))
                found.append(FileInfo(one.findtext("{*}Key", ""), int(one.findtext("{*}Size", "0")), at.timestamp()))
            ask["continuation-token"] = page.findtext("{*}NextContinuationToken")
            if not ask["continuation-token"]:
                break
        return found

    def delete(self, keys: Iterable[str]) -> None:
        for some in _some(list(keys), 1000):
            objects = "".join(f"<Object><Key>{escape(key)}</Key></Object>" for key in some)
            body = f'<Delete xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Quiet>true</Quiet>{objects}</Delete>'.encode()
            proof = base64.b64encode(hashlib.md5(body, usedforsecurity=False).digest()).decode()  # o S3 exige neste pedido
            headers = {"content-type": "application/xml", "content-md5": proof}
            page = self._page("DeleteObjects", "POST", params={"delete": ""}, data=body, headers=headers)
            error = page.find("{*}Error")
            if error is not None:
                raise PlaceError(f"AWS did not delete {error.findtext('{*}Key')}: {error.findtext('{*}Message')}")

    def _ours(self, key: str, mark: str) -> bool:
        return self._send("HEAD", key).headers.get(self._MARK) == mark

    def _send(self, method: str, key: str, **options: Any) -> Response:
        return self._access.send("s3", method, f"{self._bucket}/{urllib.parse.quote(key)}", **options)

    def _page(self, operation: str, method: str, **options: Any) -> xml.Element:
        response = self._access.send("s3", method, f"{self._bucket}/", **options)
        if response.status != 200:
            raise Refused(operation, response)
        return xml.fromstring(response.body)


class FixFiles(S3Files):
    """Para o pensador e o juiz, que não podem listar: a AWS não diz a eles que um arquivo não existe, diz que é proibido. As pastas de cada
    um são conferidas antes (`repair.Drawer`), então aqui proibido é o que ainda não chegou."""

    def get(self, key: str) -> bytes | None:
        try:
            return super().get(key)
        except Refused as error:
            if error.kind == "AccessDenied":
                return None
            raise

    def _ours(self, key: str, mark: str) -> bool:
        """Quem não lê o que grava não sabe de quem é o que já está lá. Na dúvida é de outro: parar é melhor que pagar duas vezes."""
        return False


class DynamoState:
    """Um item por documento: `part` e `key` são a chave. `put` guarda o JSON inteiro em `data`; `add` usa um número por campo, `n:<campo>`.

    `version` é uma marca sorteada a cada gravação. Além de dizer se o documento mudou, ela reconhece a nossa própria gravação quando a
    resposta se perde e o pedido repete: sem isso um `put(ABSENT)` repetido diria que outro ganhou, e um `add` repetido somaria duas vezes.
    """

    _NAMES = {"#part": "part", "#key": "key", "#version": "version", "#expires": "expires"}
    _FRESH = "(attribute_not_exists(#expires) OR #expires > :now)"

    def __init__(self, access: Access, table: str, now: Clock = time.time):
        self._access = access
        self._table = table
        self._now = now

    def get(self, part: str, key: str) -> Doc | None:
        item = self._call("GetItem", Key=_id(part, key), ConsistentRead=True).get("Item")
        return self._doc(item) if item else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        mine = secrets.token_hex(8)
        item = {**_id(part, key), "data": {"S": text_of(data)}, "version": {"S": mine}, **self._expires(ttl)}
        self._write("PutItem", expect, "attribute_not_exists(#part) OR #expires <= :now OR #version = :mine",
                    f"(#version = :expected AND {self._FRESH}) OR #version = :mine", mine, Item=item)
        return mine

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        mine = secrets.token_hex(8)
        numbers = {f"n:{name}": {"N": str(amount)} for name, amount in amounts.items()}
        fields = {"version": {"S": mine}, **self._expires(ttl)}
        while True:
            try:
                return _numbers(self._sum(_id(part, key), fields, numbers))
            except Refused as error:
                old = error.answer.get("Item") or {}
                if error.kind != "ConditionalCheckFailedException":
                    raise
                if old.get("version") == fields["version"]:  # a soma já tinha entrado; só a resposta se perdeu
                    return _numbers(old)
            try:  # venceu: recomeça do zero, a não ser que outro tenha recomeçado antes
                item = {**_id(part, key), **fields, **numbers}
                self._write("PutItem", old["version"]["S"], "", "#version = :expected", mine, Item=item)
            except Conflict:
                continue
            return dict(amounts)

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        gone = "attribute_not_exists(#part) OR #expires <= :now"
        self._write("DeleteItem", expect, gone, f"{gone} OR #version = :expected", "", Key=_id(part, key))

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        if until is not None and until <= after:
            return []
        rule, values = "#part = :part", {":part": {"S": part}}
        if after:
            values[":after"] = {"S": after}
        if until is not None:
            values[":until"] = {"S": until}
        if after and until is not None:
            rule += " AND #key BETWEEN :after AND :until"  # só cabe uma condição na chave: esta traz `after` junto, e ele sai abaixo
        elif after or until is not None:
            rule += " AND #key > :after" if after else " AND #key <= :until"
        found: list[Doc] = []
        ask: dict[str, Any] = {"KeyConditionExpression": rule, "ExpressionAttributeValues": values, "ConsistentRead": True}
        ask["ExpressionAttributeNames"] = {name: self._NAMES[name] for name in ("#part", "#key") if name in rule}
        while len(found) < limit:
            page = self._call("Query", **ask, Limit=limit - len(found) + 1)
            fresh = [self._doc(item) for item in page["Items"] if item["key"]["S"] != after]
            found += [doc for doc in fresh if doc]
            ask["ExclusiveStartKey"] = page.get("LastEvaluatedKey")
            if not ask["ExclusiveStartKey"]:
                break
        return found[:limit]

    def tidy(self, now: float) -> int:
        """O DynamoDB apaga sozinho pelo campo `expires`, sem cobrar a gravação."""
        return 0

    def _sum(self, id: dict[str, Any], fields: dict[str, Any], numbers: dict[str, Any]) -> dict[str, Any]:
        names = {"#version": "version", "#expires": "expires", **{f"#n{i}": name for i, name in enumerate(numbers)}}
        values = {":version": fields["version"], ":now": self._time(), **{f":n{i}": number for i, number in enumerate(numbers.values())}}
        change = "SET #version = :version"
        if "expires" in fields:
            change += ", #expires = :expires"
            values[":expires"] = fields["expires"]
        if numbers:
            change += " ADD " + ", ".join(f"#n{i} :n{i}" for i in range(len(numbers)))
        rule = f"(attribute_not_exists(#version) OR #version <> :version) AND {self._FRESH}"
        answer = self._call("UpdateItem", Key=id, UpdateExpression=change, ConditionExpression=rule, ExpressionAttributeNames=names,
                            ExpressionAttributeValues=values, ReturnValues="ALL_NEW", ReturnValuesOnConditionCheckFailure="ALL_OLD")
        return answer["Attributes"]

    def _write(self, operation: str, expect: Any, absent: str, same: str, mine: str, **fields: Any) -> None:
        """Grava com a condição que `expect` pede: nenhuma, `absent` ou `same`."""
        rule = "" if expect is ANY else absent if expect is ABSENT else same
        if rule:
            values = {":mine": {"S": mine}, ":now": self._time(), ":expected": {"S": str(expect)}}
            fields["ConditionExpression"] = rule
            fields["ExpressionAttributeNames"] = {name: full for name, full in self._NAMES.items() if name in rule}
            fields["ExpressionAttributeValues"] = {name: value for name, value in values.items() if re.search(f"{name}\\b", rule)}
        try:
            self._call(operation, **fields)
        except Refused as error:
            if error.kind == "ConditionalCheckFailedException":
                raise Conflict("The document changed since it was read.") from None
            raise

    def _doc(self, item: Mapping[str, Any]) -> Doc | None:
        if "expires" in item and float(item["expires"]["N"]) <= self._now():
            return None  # o banco apaga depois, às vezes horas depois
        data = json.loads(item["data"]["S"]) if "data" in item else _numbers(item)
        return Doc(item["key"]["S"], data, item["version"]["S"])

    def _expires(self, ttl: int | None) -> dict[str, Any]:
        return {} if ttl is None else {"expires": {"N": str(math.ceil(self._now() + ttl))}}

    def _time(self) -> dict[str, str]:
        return {"N": str(int(self._now()))}

    def _call(self, operation: str, **fields: Any) -> dict[str, Any]:
        return self._access.call("dynamodb", operation, TableName=self._table, **fields)


def _id(part: str, key: str) -> dict[str, Any]:
    return {"part": {"S": part}, "key": {"S": key}}


def _numbers(item: Mapping[str, Any]) -> dict[str, Any]:
    return {name[2:]: json.loads(value["N"]) for name, value in item.items() if name.startswith("n:")}


@dataclass(slots=True)
class Handle:
    """Como confirmar uma mensagem."""

    receipt: str
    file: str = ""
    given: bool = False  # veio num lote da Lambda: ela mesma apaga as que `entry.work` não devolver como falha
    ready: bool = True   # False: chegou antes da hora, ou outro processo já terminou esta
    done: bool = False   # não precisa voltar
    waits: bool = False  # vai voltar, e já se sabe quando


class SqsQueue:
    """Fila comum com fila morta. A mensagem é o próprio JSON; o que não cabe ou espera mais de 15 minutos vai num envelope `racky`."""

    INLINE = 900_000      # bytes; a SQS aceita 1 MiB por mensagem e por lote
    LONGEST = 43_200      # a SQS não esconde uma mensagem por mais de 12 horas
    _LATER = 900          # nem atrasa a entrega de uma nova por mais de 15 minutos
    _TROUBLE = 3          # entregas depois das quais uma mensagem pode ser a que derruba a função

    def __init__(self, access: Access, url: str, dead: str, files: S3Files, now: Clock = time.time):
        self._access = access
        self._url = url
        self._dead = dead
        self._files = files
        self._now = now

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        self._send([self._wrap(body, delay) for body in bodies], min(delay, self._LATER))

    def receive(self, limit: int, lease: int) -> list[Message]:
        got = self._take(self._url, limit, lease)
        messages = [self._open(m["MessageId"], m["Body"], Handle(m["ReceiptHandle"]), _times(m)) for m in got]
        return [message for message in messages if message.handle.ready]

    def given(self, records: Sequence[Mapping[str, Any]]) -> list[Message]:
        """O lote que a Lambda entregou, com as menos repetidas na frente. Só as `handle.ready` são para trabalhar agora.

        Uma mensagem que derruba a função leva o lote junto, e as outras nove iriam com ela para a fila morta. Por isso, quando alguma já
        voltou várias vezes, cada uma é apagada assim que termina, sem esperar o fim do lote.
        """
        times = {record["messageId"]: int(record["attributes"]["ApproximateReceiveCount"]) for record in records}
        calm = max(times.values(), default=0) <= self._TROUBLE
        return [self._open(record["messageId"], record["body"], Handle(record["receiptHandle"], given=calm), times[record["messageId"]])
                for record in sorted(records, key=lambda record: times[record["messageId"]])]

    def hold(self, messages: Sequence[Message], seconds: int) -> None:
        """Esconde o lote da Lambda só por este tempo. Sem isto, o que uma função morta segurava só voltaria no fim do prazo da fila, que é
        seis vezes o tempo dela. Uma que a SQS não mudar fica com o prazo da fila."""
        self._hide_all(self._url, [message.handle.receipt for message in messages], seconds)

    def ack(self, message: Message) -> None:
        handle: Handle = message.handle
        handle.done = True
        if not handle.given:
            self._call("DeleteMessage", self._url, ReceiptHandle=handle.receipt)
        if handle.file:
            self._files.delete([handle.file])

    def retry(self, message: Message, delay: int) -> None:
        message.handle.waits = True
        self._hide(message.handle.receipt, delay)

    def depth(self) -> Depth:
        alive, dead = self._counts(self._url), self._counts(self._dead)
        return Depth(alive[0] + alive[1], alive[2], sum(dead))

    def dead(self, limit: int) -> list[Message]:
        found: dict[str, Message] = {}
        receipts = []
        while len(found) < limit:
            got = self._take(self._dead, limit - len(found), 20)
            new = [m for m in got if m["MessageId"] not in found]
            receipts += [m["ReceiptHandle"] for m in got]
            for m in new:
                body, _ = self._unwrap(m["Body"])
                found[m["MessageId"]] = Message(m["MessageId"], body or {}, None, _times(m))
            if not new:
                break
        self._hide_all(self._dead, receipts, 0)  # só olhamos: volta a aparecer já, e a próxima olhada vê as mesmas
        return list(found.values())

    def redrive(self, limit: int) -> int:
        moved = 0
        while moved < limit:
            got = self._take(self._dead, limit - moved, 60)
            if not got:
                break
            self._send([m["Body"] for m in got], 0)  # primeiro guarda, depois apaga: morrer no meio repete, nunca perde
            for m in got:
                self._call("DeleteMessage", self._dead, ReceiptHandle=m["ReceiptHandle"])
            moved += len(got)
        return moved

    def _wrap(self, body: Mapping[str, Any], delay: int) -> str:
        text = text_of(body)
        note: dict[str, Any] = {"after": math.ceil(self._now() + delay)} if delay > self._LATER else {}
        if len(text.encode()) > self.INLINE:
            note["file"] = f"queue/{secrets.token_hex(12)}.json"
            self._files.put(note["file"], text.encode(), type="application/json")
            return text_of({"racky": note})
        return f'{{"racky":{text_of(note)},"body":{text}}}' if note else text

    def _unwrap(self, text: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """O corpo e o recado do envelope. Corpo None: o arquivo já foi apagado, então alguém terminou esta mensagem."""
        body = json.loads(text)
        note = body.get("racky")
        if note is None:
            return body, {}
        if "file" not in note:
            return body["body"], note
        data = self._files.get(note["file"])
        return None if data is None else json.loads(data), note

    def _open(self, id: str, text: str, handle: Handle, times: int) -> Message:
        body, note = self._unwrap(text)
        handle.file = note.get("file", "")
        if "after" in note:  # a volta da espera não foi uma tentativa
            times = max(1, times - 1)
        message = Message(id, body or {}, handle, times)
        early = note.get("after", 0) - self._now()
        handle.ready = early <= 0 and body is not None
        if early > 0:
            self.retry(message, math.ceil(early))
        elif body is None:
            self.ack(message)
        return message

    def _send(self, texts: Sequence[str], delay: int) -> None:
        waiting = [{"Id": str(i), "MessageBody": text, "DelaySeconds": delay} for i, text in enumerate(texts)]
        for attempt in range(self._access.tries):
            if attempt:
                self._access.sleep(0.2 * 2 ** attempt)
            waiting = [entry for batch in _batches(waiting) for entry in self._send_batch(batch)]
            if not waiting:
                return
        raise Unavailable(f"AWS did not keep {len(waiting)} of {len(texts)} messages.")

    def _send_batch(self, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """O que não ficou guardado e vale repetir. A SQS responde 200 mesmo quando recusa uma parte do lote."""
        failed = {one["Id"]: one for one in self._call("SendMessageBatch", self._url, Entries=entries).get("Failed") or ()}
        for one in failed.values():
            if one.get("SenderFault"):
                raise PlaceError(f"AWS refused a message: {one.get('Message') or one.get('Code')}")
        return [entry for entry in entries if entry["Id"] in failed]

    def _take(self, url: str, limit: int, lease: int) -> list[dict[str, Any]]:
        # Um segundo de espera faz a SQS olhar todos os servidores dela; sem espera ela olha alguns e pode dizer que não há nada.
        return self._call("ReceiveMessage", url, MaxNumberOfMessages=min(10, limit), VisibilityTimeout=lease, WaitTimeSeconds=1,
                          MessageSystemAttributeNames=["ApproximateReceiveCount"]).get("Messages") or []

    def _hide_all(self, url: str, receipts: Sequence[str], seconds: int) -> None:
        for some in _some(receipts, 10):
            entries = [{"Id": str(i), "ReceiptHandle": receipt, "VisibilityTimeout": seconds} for i, receipt in enumerate(some)]
            self._call("ChangeMessageVisibilityBatch", url, Entries=entries)

    def _hide(self, receipt: str, seconds: int) -> None:
        seconds = max(0, min(int(seconds), self.LONGEST))
        try:
            self._call("ChangeMessageVisibility", self._url, ReceiptHandle=receipt, VisibilityTimeout=seconds)
        except Refused as error:
            if error.kind not in ("MessageNotInflight", "ReceiptHandleIsInvalid"):  # o prazo já acabou: ela já voltou sozinha
                raise

    def _counts(self, url: str) -> list[int]:
        """Esperando, atrasadas e em trabalho."""
        names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesDelayed", "ApproximateNumberOfMessagesNotVisible"]
        found = self._call("GetQueueAttributes", url, AttributeNames=names)["Attributes"]
        return [int(found[name]) for name in names]

    def _call(self, operation: str, url: str, **fields: Any) -> dict[str, Any]:
        return self._access.call("sqs", operation, QueueUrl=url, **fields)


def _times(message: Mapping[str, Any]) -> int:
    return int(message["Attributes"]["ApproximateReceiveCount"])


def _batches(entries: Sequence[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """Até 10 mensagens e 1 MiB por pedido."""
    batch: list[dict[str, Any]] = []
    size = 0
    for entry in entries:
        weight = len(entry["MessageBody"].encode())
        if batch and (len(batch) == 10 or size + weight > 1_000_000):
            yield batch
            batch, size = [], 0
        batch.append(entry)
        size += weight
    if batch:
        yield batch


class SsmSecrets:
    """Um SecureString por conexão em `/racky/<pipeline>/<conexão>`. `keep`: por quantos segundos reaproveita o que leu.

    Um parâmetro grátis guarda 4 KB. O que passa disso vai em partes, `<conexão>.<marca>.1`, `.2`..., e `<conexão>` guarda quantas são. Ela é
    gravada por último: quem lê no meio de uma troca acha o documento de antes, inteiro.

    Só quem recebe webhooks reaproveita: o Parameter Store responde 40 leituras por segundo por conta. Quem trabalha lê sempre, porque
    outro processo pode ter acabado de trocar o token.
    """

    MAX, PIECE = 64 * 1024, 4096

    def __init__(self, access: Access, pipeline: str, keep: float = 0):
        self._access = access
        self._folder = f"/racky/{pipeline}/"
        self._labels = [{"Key": name, "Value": value} for name, value in labels(pipeline).items()]
        self._keep = keep
        self._held: dict[str, tuple[float, str]] = {}

    def get(self, name: str) -> dict[str, Any] | None:
        until, text = self._held.get(name, (0.0, ""))
        if time.monotonic() >= until:
            found = self._read(name)
            if found is None:
                return None
            text = found
            if self._keep:
                self._held[name] = (time.monotonic() + self._keep, text)
        return json.loads(text)

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        text = text_of(value)
        if len(text.encode()) > self.MAX:
            raise PlaceError(f"The credential {name} is over 64 KB, more than Racky keeps.")
        before = _parts(name, self._values([name]).get(name, "{}"))
        if len(text.encode()) > self.PIECE:
            text, mark = json.dumps(json.loads(text), separators=(",", ":")), secrets.token_hex(4)  # só ASCII: um corte nunca divide uma letra
            pieces = [text[start:start + self.PIECE] for start in range(0, len(text), self.PIECE)]
            text = text_of({"racky": {"mark": mark, "parts": len(pieces)}})
            for part, piece in zip(_parts(name, text), pieces, strict=True):
                self._write(part, piece)
        self._write(name, text)
        self._held.pop(name, None)
        for some in _some(before, 10):  # a credencial nova já vale; o que não sair agora sai com o pipeline, pelo nome
            with contextlib.suppress(PlaceError):
                self._access.call("ssm", "DeleteParameters", Names=[self._folder + part for part in some])

    def _read(self, name: str) -> str | None:
        for _ in range(3):
            text = self._values([name]).get(name)
            parts = _parts(name, text or "{}")
            if not parts:
                return text
            found = self._values(parts)
            if len(found) == len(parts):
                return "".join(found[part] for part in parts)
        raise Unavailable(f"The credential {name} is being changed right now.", 5)  # as partes que ele dizia já deram lugar a outras

    def _values(self, names: Sequence[str]) -> dict[str, str]:
        """O que existe destes nomes."""
        found = []
        for some in _some(names, 10):
            try:
                found += self._access.call("ssm", "GetParameters", Names=[self._folder + name for name in some], WithDecryption=True)["Parameters"]
            except Refused as error:
                raise PlaceError(f"AWS did not give the credential {names[0]}: {error.kind}.") from None
        return {one["Name"].removeprefix(self._folder): one["Value"] for one in found}

    def _write(self, name: str, text: str) -> None:
        given = {"Name": self._folder + name, "Value": text, "Type": "SecureString", "Tier": "Standard"}
        try:
            try:  # nasce já com o rótulo: sem ele, o Racky não o apagaria depois
                self._access.call("ssm", "PutParameter", **given, Tags=self._labels)
            except Refused as error:
                if error.kind != "ParameterAlreadyExists":
                    raise
                self._access.call("ssm", "PutParameter", **given, Overwrite=True)  # com rótulo, a AWS não grava por cima
        except Refused as error:  # o texto da AWS pode repetir o valor
            raise PlaceError(f"AWS did not store the credential {name}: {error.kind}.") from None


def _parts(name: str, text: str) -> list[str]:
    """As partes de uma credencial grande, na ordem. Vazio quando ela cabe num parâmetro só."""
    said = json.loads(text).get("racky") or {}
    return [f"{name}.{said['mark']}.{number + 1}" for number in range(said.get("parts", 0))]


def whose(parameter: str) -> str:
    """De que credencial é este parâmetro: dela mesma ou de uma parte."""
    return re.sub(r"\.[0-9a-f]{8}\.\d+$", "", parameter)


class FargateJobs:
    """Cada `start` é uma tarefa nova no Fargate. `names["tasks"]` diz o molde de cada nó: `{"hotels": "racky-hotel-prices-browser"}`."""

    _STARTING = frozenset({"PROVISIONING", "PENDING", "ACTIVATING"})
    _EACH = 2  # tarefas ao mesmo tempo por nó: uma corrida que se repete sem fim não vira cem máquinas ligadas

    def __init__(self, access: Access, files: S3Files, names: Mapping[str, str]):
        self._access = access
        self._files = files
        self._cluster = names["cluster"]
        self._tasks: dict[str, str] = json.loads(names["tasks"])
        self._network = {"subnets": names["subnets"].split(","), "securityGroups": [names["group"]], "assignPublicIp": "ENABLED"}

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        busy, most = len(self.running()), self._EACH * len(self._tasks)
        if busy >= most:
            raise Unavailable(f"{busy} jobs of this pipeline are still running on AWS, the most Racky starts at once.", 60)
        mark = secrets.token_hex(16)
        text = text_of(payload)
        if len(text) > 4000:  # a AWS aceita 8 KB de mudanças por tarefa
            key = f"queue/job-{mark}.json"
            self._files.put(key, text.encode(), type="application/json")
            text = text_of({"racky": {"file": key}})
        given = [{"name": "RACKY_NODE", "value": node}, {"name": "RACKY_JOB", "value": text}]
        change = {"containerOverrides": [{"name": "job", "environment": given}]}
        answer = self._access.call("ecs", "RunTask", cluster=self._cluster, taskDefinition=self._tasks[node], launchType="FARGATE", count=1,
                                   clientToken=mark, propagateTags="TASK_DEFINITION", overrides=change,
                                   networkConfiguration={"awsvpcConfiguration": self._network})
        if not answer.get("tasks"):
            reason = (answer.get("failures") or [{}])[0].get("reason") or "no reason given"
            raise Unavailable(f"AWS did not start the job for {node}: {reason}.")
        return answer["tasks"][0]["taskArn"].rpartition("/")[2]

    def state(self, job: str) -> str:
        answer = self._access.call("ecs", "DescribeTasks", cluster=self._cluster, tasks=[job])
        if not answer.get("tasks"):
            return "gone"  # a AWS esquece uma tarefa cerca de uma hora depois do fim
        task = answer["tasks"][0]
        if task["lastStatus"] in self._STARTING:
            return "starting"
        if task["lastStatus"] != "STOPPED":
            return "running"
        ours = [one for one in task["containers"] if one["name"] == "job"]  # a conta pode pôr outros junto, como o vigia do GuardDuty
        return "done" if ours and ours[0].get("exitCode") == 0 else "failed"

    def running(self) -> list[str]:
        """As tarefas ligadas ou ligando, até 100."""
        return [arn.rpartition("/")[2] for arn in self._access.call("ecs", "ListTasks", cluster=self._cluster)["taskArns"]]

    def stop(self, job: str) -> None:
        try:
            self._access.call("ecs", "StopTask", cluster=self._cluster, task=job, reason="Stopped by Racky")
        except Refused as error:
            if error.kind != "InvalidParameterException":  # já acabou e a AWS esqueceu
                raise


class FixJobs:
    """O pensador e o juiz são funções: a AWS aceita o pedido, roda uma vez e não conta como foi. O resto vai para o Fargate, se há um."""

    def __init__(self, access: Access, names: Mapping[str, str], others: FargateJobs | None, now: Clock = time.time):
        self._access, self._others, self._now = access, others, now
        self._functions = {repair.THINK: names["think"], repair.JUDGE: names["judge"]}

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        """O id diz até quando ela pode estar rodando: o que espera para começar, mais o tempo dela."""
        if node not in self._functions:
            if self._others is None:
                raise PlaceError(f"This pipeline has nothing on AWS that runs {node}.")
            return self._others.start(node, payload)
        url = f"{self._access.address('lambda')}/2015-03-31/functions/{self._functions[node]}/invocations"
        until = math.ceil(self._now() + repair.WAITS + repair.SECONDS[node])
        try:
            self._access.ask("Invoke", "lambda", "POST", url, headers={"x-amz-invocation-type": "Event"}, json=payload)
        except Refused as error:
            if error.kind == "ResourceConflictException":  # a AWS ainda está pondo a função no ar, ou religando a rede dela
                raise Unavailable(f"AWS is still getting {self._functions[node]} ready.", 60) from None
            raise
        return f"{node}-{until}-{secrets.token_hex(4)}"

    def state(self, job: str) -> str:
        if not job.startswith("@"):
            return self._others.state(job) if self._others else "gone"
        return "running" if self._now() < int(job.split("-")[1]) else "gone"

    def running(self) -> list[str]:
        """As tarefas do Fargate. A função acaba sozinha, e não segura quem apaga o pipeline."""
        return self._others.running() if self._others else []

    def stop(self, job: str) -> None:
        """Uma função que já começou não para antes do tempo dela."""
        if self._others and not job.startswith("@"):
            self._others.stop(job)
