"""Blob Storage, Storage Queue e Table Storage de mentira, com as regras da documentação."""

from __future__ import annotations

import base64
import email.utils
import hashlib
import json
import posixpath
import re
import uuid
import xml.etree.ElementTree as xml
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape

from tests.fakes.azure.wire import Answer, Asked, Refused

Clock = Callable[[], float]


# Arquivos ----------------------------------------------------------------------------------------------------------------------------
@dataclass
class OneBlob:
    data: bytes
    type: str
    meta: dict[str, str]
    at: float


@dataclass
class Blob:
    now: Clock
    boxes: dict[str, dict[str, OneBlob]] = field(default_factory=lambda: {"files": {}, "deploy": {}})
    page: int = 5000

    def answer(self, asked: Asked) -> Answer:
        path = posixpath.normpath("/" + asked.path)  # o Azure resolve `.` e `..` antes de olhar o contêiner
        if path != "/" + asked.path or any(part.endswith(".") for part in path.split("/")):
            raise Refused(400, "InvalidUri", f"{asked.path} is not a blob address")
        box, _, name = path[1:].partition("/")
        if box not in self.boxes:
            raise Refused(404, "ContainerNotFound")
        kept = self.boxes[box]
        if not name:
            if asked.method != "GET" or asked.query.get("restype") != "container" or asked.query.get("comp") != "list":
                raise Refused(400, "InvalidQueryParameterValue")
            return self._list(kept, asked.query)
        if asked.method == "PUT":
            return self._put(kept, name, asked)
        if name not in kept:
            raise Refused(404, "BlobNotFound")
        if asked.method == "DELETE":
            del kept[name]
            return Answer(202)
        one = kept[name]
        return Answer(200, one.data, {"content-type": one.type, "etag": f'"{hashlib.md5(one.data).hexdigest()}"', **one.meta})

    def _put(self, kept: dict[str, OneBlob], name: str, asked: Asked) -> Answer:
        if asked.headers.get("x-ms-blob-type") != "BlockBlob" or "content-length" not in asked.headers:
            raise Refused(400, "MissingRequiredHeader")
        if asked.headers.get("if-none-match", "*") != "*":
            raise Refused(400, "InvalidHeaderValue")
        if "if-none-match" in asked.headers and name in kept:
            raise Refused(409, "BlobAlreadyExists")
        meta = {header: value for header, value in asked.headers.items() if header.startswith("x-ms-meta-")}
        kept[name] = OneBlob(asked.body, asked.headers.get("content-type", "application/octet-stream"), meta, self.now())
        return Answer(201, headers={"etag": '"0x1"'})

    def _list(self, kept: dict[str, OneBlob], ask: dict[str, str]) -> Answer:
        if set(ask) - {"restype", "comp", "prefix", "marker", "maxresults", "startFrom"}:
            raise Refused(400, "UnsupportedQueryParameter")
        most, prefix = int(ask.get("maxresults", 5000)), ask.get("prefix", "")
        if not 1 <= most <= 5000 or not ask.get("startFrom", prefix).startswith(prefix):
            raise Refused(400, "OutOfRangeQueryParameterValue")
        names = [name for name in sorted(kept) if name.startswith(prefix) and name >= ask.get("marker", ask.get("startFrom", ""))]
        shown, more = names[:min(most, self.page)], names[min(most, self.page):]
        blobs = "".join(
            f"<Blob><Name>{escape(name)}</Name>"
            f"<Properties><Last-Modified>{email.utils.formatdate(kept[name].at, usegmt=True)}</Last-Modified>"
            f"<Content-Length>{len(kept[name].data)}</Content-Length></Properties></Blob>" for name in shown)
        text = (f'<?xml version="1.0" encoding="utf-8"?>'
                '<EnumerationResults ServiceEndpoint="https://x.blob.core.windows.net/" ContainerName="files">'
                f"<Prefix>{escape(prefix)}</Prefix><Blobs>{blobs}</Blobs>"
                f"<NextMarker>{escape(more[0]) if more else ''}</NextMarker></EnumerationResults>")
        return Answer(200, text, {"content-type": "application/xml"})


# Fila --------------------------------------------------------------------------------------------------------------------------------
@dataclass
class OneMessage:
    text: str
    shown: float            # quando volta a aparecer
    ends: float | None      # quando o Azure apaga
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    receipt: str = ""
    count: int = 0


@dataclass
class Queue:
    now: Clock
    queues: dict[str, list[OneMessage]] = field(default_factory=lambda: {"work": [], "work-poison": []})

    def answer(self, asked: Asked) -> Answer:
        name, _, rest = asked.path.partition("/")
        if name not in self.queues:
            raise Refused(404, "QueueNotFound")
        kept = self.queues[name] = [one for one in self.queues[name] if one.ends is None or one.ends > self.now()]
        if not rest:
            if asked.method != "GET" or asked.query != {"comp": "metadata"}:
                raise Refused(400, "InvalidQueryParameterValue")
            return Answer(200, headers={"x-ms-approximate-messages-count": str(len(kept))})
        folder, _, id = rest.partition("/")
        if folder != "messages":
            raise Refused(400, "InvalidUri")
        if id:
            return self._one(kept, id, asked)
        return self._put(kept, asked) if asked.method == "POST" else self._get(kept, asked)

    def _put(self, kept: list[OneMessage], asked: Asked) -> Answer:
        root = xml.fromstring(asked.body)
        text = root.findtext("MessageText") or ""
        if root.tag != "QueueMessage" or len(text.encode()) > 65_536:
            raise Refused(413, "RequestBodyTooLarge")
        base64.b64decode(text, validate=True)  # o host.json diz base64: outra coisa o Functions não abre
        hidden, life = int(asked.query.get("visibilitytimeout", 0)), int(asked.query.get("messagettl", 604_800))
        if not 0 <= hidden <= 604_800 or life == 0 or life < -1 or (life > 0 and hidden >= life):
            raise Refused(400, "OutOfRangeQueryParameterValue")
        kept.append(OneMessage(text, self.now() + hidden, None if life == -1 else self.now() + life))
        return Answer(201, self._xml([kept[-1]], ""), {"content-type": "application/xml"})

    def _get(self, kept: list[OneMessage], asked: Asked) -> Answer:
        most = int(asked.query.get("numofmessages", 1))
        if not 1 <= most <= 32:
            raise Refused(400, "OutOfRangeQueryParameterValue")
        shown = [one for one in kept if one.shown <= self.now()][:most]
        if asked.query.get("peekonly") == "true":
            if "visibilitytimeout" in asked.query:
                raise Refused(400, "InvalidQueryParameterValue")
            return Answer(200, self._xml(shown, "peek"), {"content-type": "application/xml"})
        hidden = int(asked.query.get("visibilitytimeout", 30))
        if not 1 <= hidden <= 604_800:
            raise Refused(400, "OutOfRangeQueryParameterValue")
        for one in shown:
            one.shown, one.receipt, one.count = self.now() + hidden, base64.b64encode(uuid.uuid4().bytes).decode(), one.count + 1
        return Answer(200, self._xml(shown, "get"), {"content-type": "application/xml"})

    def _one(self, kept: list[OneMessage], id: str, asked: Asked) -> Answer:
        one = next((one for one in kept if one.id == id), None)
        if one is None:
            raise Refused(404, "MessageNotFound")
        if asked.query.get("popreceipt") != one.receipt:
            raise Refused(400, "PopReceiptMismatch")
        if asked.method == "DELETE":
            kept.remove(one)
            return Answer(204)
        hidden = int(asked.query["visibilitytimeout"])
        if asked.method != "PUT" or not 0 <= hidden <= 604_800:
            raise Refused(400, "OutOfRangeQueryParameterValue")
        one.shown, one.receipt = self.now() + hidden, base64.b64encode(uuid.uuid4().bytes).decode()
        return Answer(204, headers={"x-ms-popreceipt": one.receipt})

    @staticmethod
    def _xml(messages: list[OneMessage], how: str) -> str:
        def one(message: OneMessage) -> str:
            taken = f"<PopReceipt>{message.receipt}</PopReceipt>" if how != "peek" else ""
            seen = f"<DequeueCount>{message.count}</DequeueCount><MessageText>{message.text}</MessageText>" if how else ""
            return f"<QueueMessage><MessageId>{message.id}</MessageId>{taken}{seen}</QueueMessage>"
        return f'<?xml version="1.0" encoding="utf-8"?><QueueMessagesList>{"".join(map(one, messages))}</QueueMessagesList>'


# Tabela ------------------------------------------------------------------------------------------------------------------------------
_ENTITY = re.compile(r"state\(PartitionKey='((?:[^']|'')*)',RowKey='((?:[^']|'')*)'\)")
_BAD_KEY = re.compile("[/\\\\#?\x00-\x1f\x7f-\x9f]")
_RULE = re.compile(r"(PartitionKey|RowKey|expires) (eq|gt|ge|lt|le) (?:'((?:[^']|'')*)'|(-?[0-9]+(?:\.[0-9]+)?))")
_COMPARE = {"eq": lambda a, b: a == b, "gt": lambda a, b: a > b, "ge": lambda a, b: a >= b,
            "lt": lambda a, b: a < b, "le": lambda a, b: a <= b}


@dataclass
class Table:
    now: Clock
    rows: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    page: int = 1000
    _count: int = 0

    def answer(self, asked: Asked) -> Answer:
        if asked.headers.get("dataserviceversion") != "3.0;NetFx" or asked.headers.get("maxdataserviceversion") != "3.0;NetFx":
            raise Refused(400, "InvalidHeaderValue", "DataServiceVersion")
        if asked.headers.get("accept") != "application/json;odata=fullmetadata":  # só assim o ETag vem no corpo
            raise Refused(415, "AtomFormatNotSupported")
        if asked.path == "state" and asked.method == "POST":
            return self._insert(asked)
        if asked.path == "state()" and asked.method == "GET":
            return self._query(asked.query)
        found = _ENTITY.fullmatch(asked.path)
        if not found:
            raise Refused(404, "TableNotFound" if "state" not in asked.path else "ResourceNotFound")
        return self._entity((found[1].replace("''", "'"), found[2].replace("''", "'")), asked)

    def _entity(self, at: tuple[str, str], asked: Asked) -> Answer:
        row, match = self.rows.get(at), asked.headers.get("if-match")
        if asked.method == "PUT" and match is None:
            return self._save(at, asked)
        if asked.method == "DELETE" and match is None:
            raise Refused(400, "MissingRequiredHeader", "If-Match")
        if row is None:
            raise Refused(404, "ResourceNotFound")
        if match not in (None, "*", row["odata.etag"]):
            raise Refused(412, "UpdateConditionNotSatisfied")
        if asked.method == "PUT":
            return self._save(at, asked)
        if asked.method == "DELETE":
            del self.rows[at]
            return Answer(204)
        return Answer(200, row)

    def _insert(self, asked: Asked) -> Answer:
        body = asked.json()
        at = body["PartitionKey"], body["RowKey"]
        if asked.headers.get("prefer") != "return-no-content":
            raise Refused(400, "InvalidHeaderValue", "Prefer")
        if at in self.rows:
            raise Refused(409, "EntityAlreadyExists")
        return self._save(at, asked)

    def _save(self, at: tuple[str, str], asked: Asked) -> Answer:
        body = asked.json()
        if (body["PartitionKey"], body["RowKey"]) != at:
            raise Refused(400, "PropertiesNeedValue")
        for key in at:
            if _BAD_KEY.search(key) or len(key.encode("utf-16-le")) > 1024 * 2:
                raise Refused(400, "OutOfRangeInput" if _BAD_KEY.search(key) else "KeyValueTooLarge")
        values = {name: value for name, value in body.items() if "@" not in name}
        if len(values) > 255 or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", name) for name in values):
            raise Refused(400, "TooManyProperties")
        sizes = [len(value.encode("utf-16-le")) for value in values.values() if isinstance(value, str)]
        if max(sizes) > 65_536:
            raise Refused(400, "PropertyValueTooLarge")
        if sum(sizes) > 1_048_576:
            raise Refused(400, "EntityTooLarge")
        if "expires" in values and (body.get("expires@odata.type") != "Edm.Double" or not isinstance(values["expires"], float)):
            raise Refused(400, "InvalidInput", "expires")
        self._count += 1
        etag = f"W/\"datetime'2026-12-23T20%3A00%3A00.{self._count:07d}Z'\""
        self.rows[at] = {"odata.etag": etag, **body, "Timestamp": "2026-12-23T20:00:00Z"}
        return Answer(204, headers={"etag": etag, "preference-applied": "return-no-content"})

    def _query(self, ask: dict[str, str]) -> Answer:
        if set(ask) - {"$filter", "$top", "$select", "NextPartitionKey", "NextRowKey"} or not 1 <= int(ask.get("$top", 1000)) <= 1000:
            raise Refused(400, "InvalidInput")
        proof = hashlib.sha256(json.dumps([ask.get(name) for name in ("$filter", "$top", "$select")]).encode()).hexdigest()[:8]
        start = ("", "")
        if "NextPartitionKey" in ask:
            given, _, part = ask["NextPartitionKey"].partition("!")
            if given != proof:
                raise Refused(400, "InvalidInput", "the question changed between pages")
            start = part, ask.get("NextRowKey", "")
        rules = [self._rule(text) for text in ask["$filter"].split(" and ")]
        found = [at for at in sorted(self.rows) if at >= start and all(rule(self.rows[at]) for rule in rules)]
        most = min(int(ask.get("$top", 1000)), self.page)
        select = set(ask["$select"].split(",")) if "$select" in ask else None
        value = [{name: said for name, said in self.rows[at].items()
                  if select is None or name.split("@")[0] in select or name.startswith("odata.")}
                 for at in found[:most]]
        more = found[most:]
        headers = {"x-ms-continuation-NextPartitionKey": f"{proof}!{more[0][0]}",
                   "x-ms-continuation-NextRowKey": more[0][1]} if more else {}
        return Answer(200, {"odata.metadata": "https://x.table.core.windows.net/$metadata#state", "value": value}, headers)

    @staticmethod
    def _rule(text: str) -> Callable[[dict[str, Any]], bool]:
        found = _RULE.fullmatch(text)
        if not found:
            raise Refused(400, "InvalidInput", text)
        name, how, word, number = found.groups()
        value = float(number) if number else word.replace("''", "'")
        return lambda row: name in row and _COMPARE[how](row[name], value)
