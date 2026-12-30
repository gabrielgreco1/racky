"""Uma AWS pequena em 127.0.0.1 que recusa o que a de verdade recusaria: assinatura errada, campo que não existe, condição sem uso.

A assinatura é conferida por um código separado do nosso, sobre os bytes que chegaram na conexão. O comportamento cobre só o que o Racky
usa. O relógio é nosso (`now`), para passar o tempo sem dormir. `lost` faz uma operação acontecer e a resposta se perder.
"""

from __future__ import annotations

import base64
import collections
import datetime as dt
import hashlib
import hmac
import http.server
import json
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as xml
from typing import Any
from xml.sax.saxutils import escape

from tests.helpers import Local

ID, SECRET, TOKEN = "ASIAFAKEFAKEFAKE", "fake/secret+key", "fake-token/with+signs=="
REGION, ACCOUNT = "us-east-1", "123456789012"

FIELDS = {  # os campos que cada operação aceita aqui, e depois da barra os obrigatórios
    "dynamodb.GetItem": "ConsistentRead | TableName Key",
    "dynamodb.PutItem": "ConditionExpression ExpressionAttributeNames ExpressionAttributeValues | TableName Item",
    "dynamodb.DeleteItem": "ConditionExpression ExpressionAttributeNames ExpressionAttributeValues | TableName Key",
    "dynamodb.UpdateItem": "UpdateExpression ConditionExpression ExpressionAttributeNames ExpressionAttributeValues ReturnValues "
                           "ReturnValuesOnConditionCheckFailure | TableName Key",
    "dynamodb.Query": "ExpressionAttributeNames ExpressionAttributeValues ConsistentRead Limit ExclusiveStartKey "
                      "| TableName KeyConditionExpression",
    "sqs.SendMessageBatch": "| QueueUrl Entries",
    "sqs.ReceiveMessage": "MaxNumberOfMessages VisibilityTimeout WaitTimeSeconds MessageSystemAttributeNames | QueueUrl",
    "sqs.DeleteMessage": "| QueueUrl ReceiptHandle",
    "sqs.ChangeMessageVisibility": "| QueueUrl ReceiptHandle VisibilityTimeout",
    "sqs.ChangeMessageVisibilityBatch": "| QueueUrl Entries",
    "sqs.GetQueueAttributes": "AttributeNames | QueueUrl",
    "ssm.GetParameters": "WithDecryption | Names",
    "ssm.DeleteParameters": "| Names",
    "ssm.PutParameter": "Type Tier Overwrite Tags | Name Value",
    "ecs.RunTask": "cluster launchType count clientToken propagateTags overrides networkConfiguration | taskDefinition",
    "ecs.DescribeTasks": "cluster | tasks",
    "ecs.StopTask": "cluster reason | task",
    "ecs.ListTasks": "cluster desiredStatus |",
    "logs.FilterLogEvents": "logGroupName startTime filterPattern limit nextToken |",
}
Answer = tuple[str, int, bytes, dict[str, str]]  # operação, status, corpo e cabeçalhos

TARGETS = {"DynamoDB_20120810": ("dynamodb", "1.0"), "AmazonSQS": ("sqs", "1.0"), "AmazonSSM": ("ssm", "1.1"),
           "AmazonEC2ContainerServiceV20141113": ("ecs", "1.1"), "Logs_20140328": ("logs", "1.1")}


class Wrong(Exception):
    def __init__(self, status: int, kind: str, message: str = "", **more: Any):
        self.status, self.kind, self.message, self.more = status, kind, message, more
        super().__init__(f"{status} {kind}: {message}")


def verify(method: str, target: str, headers: dict[str, str], body: bytes) -> str:
    """O serviço que o pedido assinou. Refaz a conta da AWS a partir do que chegou na conexão."""
    found = re.fullmatch(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([a-z0-9-]+)/([a-z0-9]+)/aws4_request, "
                         r"SignedHeaders=([a-z0-9;-]+), Signature=([0-9a-f]{64})", headers.get("authorization", ""))
    if not found:
        raise Wrong(403, "IncompleteSignature", "no signature")
    id, day, region, service, names, given = found.groups()
    stamp = headers.get("x-amz-date", "")
    at = dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    if id != ID or headers.get("x-amz-security-token") != TOKEN:
        raise Wrong(403, "UnrecognizedClientException", "The security token included in the request is invalid.")
    if stamp[:8] != day or region != REGION or abs(at - time.time()) > 900:
        raise Wrong(403, "RequestTimeTooSkewed", "date or region")
    must = {"host", *(name for name in headers if name.startswith("x-amz-"))}
    if not must <= set(names.split(";")) or names.split(";") != sorted(names.split(";")):
        raise Wrong(403, "SignatureDoesNotMatch", f"must sign {must}")
    path, _, query = target.partition("?")
    digest = hashlib.sha256(body).hexdigest()
    if service == "s3":
        if headers.get("x-amz-content-sha256") != digest:
            raise Wrong(400, "XAmzContentSHA256Mismatch", "The provided 'x-amz-content-sha256' header does not match what was computed.")
    else:
        path = _encode(path, "/")
    pairs = [pair.split("=", 1) if "=" in pair else [pair, ""] for pair in query.split("&") if pair]
    clean = sorted([_encode(urllib.parse.unquote(name)), _encode(urllib.parse.unquote(value))] for name, value in pairs)
    lines = [method, path, "&".join("=".join(pair) for pair in clean)]
    lines += [f"{name}:{re.sub(' +', ' ', headers[name].strip())}" for name in names.split(";")] + ["", names, digest]
    text = f"AWS4-HMAC-SHA256\n{stamp}\n{day}/{region}/{service}/aws4_request\n" + hashlib.sha256("\n".join(lines).encode()).hexdigest()
    key = b"AWS4" + SECRET.encode()
    for word in (day, region, service, "aws4_request"):
        key = hmac.digest(key, word.encode(), "sha256")
    if not hmac.compare_digest(hmac.new(key, text.encode(), "sha256").hexdigest(), given):
        raise Wrong(403, "SignatureDoesNotMatch", "The request signature we calculated does not match the signature you provided.")
    return service


def _encode(text: str, keep: str = "") -> str:
    return "".join(c if c.isascii() and (c.isalnum() or c in "-_.~" + keep) else "".join(f"%{b:02X}" for b in c.encode()) for c in text)


class Rule:
    """As expressões do DynamoDB que usamos. Nome ou valor que sobra, que falta ou que é palavra solta é erro, como lá."""

    def __init__(self, names: dict[str, str], values: dict[str, Any]):
        self.names, self.values = names, values
        self.used: set[str] = set()

    def words(self, text: str) -> list[str]:
        return re.findall(r"attribute_not_exists|AND|OR|BETWEEN|SET|ADD|[#:]\w+|<>|<=|>=|[()=<>,]|\S+", text)

    def finish(self) -> None:
        extra = (set(self.names) | set(self.values)) - self.used
        if extra:
            raise Wrong(400, "ValidationException", f"unused in expressions: keys: {extra}")

    def look(self, word: str, item: dict[str, Any]) -> Any:
        self.used.add(word)
        if word.startswith("#") and word in self.names:
            return _plain(item.get(self.names[word]))
        if word.startswith(":") and word in self.values:
            return _plain(self.values[word])
        raise Wrong(400, "ValidationException", f"Invalid expression: {word} is not a known name or value")

    def true(self, text: str, item: dict[str, Any]) -> bool:
        self._left = self.words(text)
        result = self._any(item)
        if self._left:
            raise Wrong(400, "ValidationException", f"Syntax error near {self._left[0]}")
        return result

    def _any(self, item: dict[str, Any]) -> bool:
        result = self._all(item)
        while self._left[:1] == ["OR"]:
            self._left.pop(0)
            other = self._all(item)
            result = result or other
        return result

    def _all(self, item: dict[str, Any]) -> bool:
        result = self._one(item)
        while self._left[:1] == ["AND"]:
            self._left.pop(0)
            other = self._one(item)
            result = result and other
        return result

    def _one(self, item: dict[str, Any]) -> bool:
        word = self._left.pop(0)
        if word == "(":
            result = self._any(item)
            if self._left.pop(0) != ")":
                raise Wrong(400, "ValidationException", "missing )")
            return result
        if word == "attribute_not_exists":
            _, name, _ = self._left.pop(0), self._left.pop(0), self._left.pop(0)
            return self.look(name, item) is None
        left, sign = self.look(word, item), self._left.pop(0)
        right = self.look(self._left.pop(0), item)
        if sign == "BETWEEN":
            assert self._left.pop(0) == "AND"
            last = self.look(self._left.pop(0), item)
            return left is not None and right <= left <= last
        if left is None or type(left) is not type(right):
            return sign == "<>"
        return {"=": left == right, "<>": left != right, "<=": left <= right, ">": left > right}[sign]


def _plain(value: Any) -> Any:
    if value is None:
        return None
    (kind, inner), = value.items()
    if kind == "N":
        return float(inner)
    if kind == "S" and isinstance(inner, str):
        return inner
    raise Wrong(400, "ValidationException", f"type {kind}")


class FakeAws:
    """Use com `with`. `url` é o endereço; `clock` anda com `pass_time`."""

    def __init__(self) -> None:
        self.ahead = 0.0
        self.lock = threading.RLock()
        self.seen: list[tuple[str, dict[str, Any]]] = []             # operação e o pedido
        self.lost: collections.Counter[str] = collections.Counter()  # operação: quantas respostas perder
        self.refuse: dict[str, list[Wrong]] = {}                     # operação: os próximos erros
        self.objects: dict[str, tuple[bytes, float, dict[str, str]]] = {}
        self.theirs: dict[str, dict[str, tuple[bytes, float, dict[str, str]]]] = {}  # os outros buckets da conta
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.queues: dict[str, list[dict[str, Any]]] = {}
        self.parameters: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.log_events: dict[str, list[dict[str, Any]]] = {}
        self.functions: dict[str, Any] = {}                          # "PUT /caminho" (expressão regular): função que recebe o corpo
        self.later = "never"                                         # as funções que aceitam um pedido sem esperar a resposta
        self.calls: list[tuple[str, dict[str, Any]]] = []            # esses pedidos: a função e o que ela recebe
        self.rights: Any = None                                      # `stacks.Rights`: o papel de quem está pedindo
        self.door: Any = lambda method, target, headers, body: (404, {}, b"")  # quem atende no endereço público da função
        self.count = 0

    def now(self) -> float:
        return time.time() + self.ahead

    def pass_time(self, seconds: float) -> None:
        self.ahead += seconds

    def names(self) -> dict[str, str]:
        """Os nomes que a criação teria devolvido."""
        return dict(self.called)

    def call_it(self, names: dict[str, str]) -> None:
        """Troca os nomes do que existe aqui: os de um molde de verdade no lugar dos de sempre."""
        self.called = names
        self.queues = {names[queue].rpartition("/")[2]: [] for queue in ("queue", "dead")}

    def record(self, service: str, operation: str, fields: dict[str, Any]) -> None:
        """Anota o pedido e recusa o que o papel não deixa ou o que o teste mandou recusar."""
        self.seen.append((operation, fields))
        if self.rights:
            self.rights(service, operation, fields)
        if self.refuse.get(operation):
            raise self.refuse[operation].pop(0)

    # Conexão ---------------------------------------------------------------------------------------------------------------------
    def __enter__(self) -> "FakeAws":
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True  # sem isto cada resposta espera 40 ms por uma confirmação da rede

            def _run(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                name, status, content, more = outer.reply(self.command, self.path, headers, body)
                if outer.lost[name] > 0:
                    outer.lost[name] -= 1
                    self.close_connection = True
                    return
                self.send_response(status)
                for header, value in {"content-length": str(len(content)), **more}.items():
                    self.send_header(header, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)

            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _run

            def log_message(self, *_: Any) -> None: pass

        self._server = Local(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self.call_it({
            "bucket": "data", "table": "state", "queue": f"{self.url}/{ACCOUNT}/work", "dead": f"{self.url}/{ACCOUNT}/dead",
            "cluster": "cluster", "subnets": "subnet-1,subnet-2", "group": "sg-1", "tasks": json.dumps({"hotels": "racky-x-browser"}),
            "receive": "racky-x-receive", "work": "racky-x-work", "address": f"{self.url}/door/"})
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def reply(self, method: str, target: str, headers: dict[str, str], body: bytes) -> Answer:
        if target == "/role":  # quem dá a credencial a uma tarefa do Fargate
            keys = {"AccessKeyId": ID, "SecretAccessKey": SECRET, "Token": TOKEN, "Expiration": _iso(self.now() + 21_600)}
            return "", 200, json.dumps(keys).encode(), {}
        if target.startswith("/door/"):  # o endereço público não pede assinatura
            status, more, content = self.door(method, target.removeprefix("/door"), headers, body)
            return "", status, content, more
        try:
            service = verify(method, target, headers, body)
            if service in ("lambda", "bedrock"):  # sem a trava: a função que roda também conversa com esta AWS
                return self.function(service, method, target, body, headers)
            with self.lock:
                return self.answer(service, method, target, headers, body)
        except Wrong as error:
            return "", error.status, self.wrong(error, headers), {}

    def wrong(self, error: Wrong, headers: dict[str, str]) -> bytes:
        if "x-amz-target" in headers:
            return json.dumps({"__type": f"com.amazonaws.fake#{error.kind}", "message": error.message, **error.more}).encode()
        text = f"<Error><Code>{error.kind}</Code><Message>{escape(error.message)}</Message></Error>"
        return f'<?xml version="1.0" encoding="UTF-8"?>\n{text}'.encode()

    def answer(self, service: str, method: str, target: str, headers: dict[str, str], body: bytes) -> Answer:
        if service == "s3":
            return self.s3(method, target, headers, body)
        if service == "monitoring":
            return self.monitoring(headers, body)
        prefix, _, operation = headers.get("x-amz-target", "").partition(".")
        known, version = TARGETS.get(prefix, ("", ""))
        if known != service or headers.get("content-type") != f"application/x-amz-json-{version}" or method != "POST" or target != "/":
            raise Wrong(400, "UnknownOperationException", f"{service} {operation}")
        fields = json.loads(body)
        self.check(f"{service}.{operation}", fields)
        self.record(service, operation, fields)
        return operation, 200, json.dumps(getattr(self, f"{service}_{operation}")(fields)).encode(), {}

    def check(self, operation: str, fields: dict[str, Any]) -> None:
        allowed, _, needed = FIELDS[operation].partition("|")
        unknown = set(fields) - set(allowed.split()) - set(needed.split())
        if unknown or not set(needed.split()) <= set(fields):
            raise Wrong(400, "ValidationException", f"{operation}: unknown {unknown}, or missing one of {needed}")

    # S3 --------------------------------------------------------------------------------------------------------------------------
    def s3(self, method: str, target: str, headers: dict[str, str], body: bytes) -> Answer:
        path, _, raw = target.partition("?")
        named, _, rest = headers["host"].partition(f".s3.{REGION}.amazonaws.com")
        _, bucket, key = path.split("/", 2) if named + rest == headers["host"] else ("", named, path[1:])
        objects = self.objects if bucket == self.called["bucket"] else self.theirs.get(bucket)
        if objects is None:
            raise Wrong(404, "NoSuchBucket", target)
        if _encode(urllib.parse.unquote(key), "/") != key:
            raise Wrong(403, "SignatureDoesNotMatch", target)
        key, query = urllib.parse.unquote(key), dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
        name = {"PUT": "PutObject", "HEAD": "HeadObject", "POST": "DeleteObjects"}.get(method, "GetObject" if key else "ListObjects")
        gone = [one.text or "" for one in xml.fromstring(body).iterfind("{*}Object/{*}Key")] if name == "DeleteObjects" else []
        self.record("s3", name, {"bucket": bucket, "key": key, "keys": gone or [key], **query, **headers})
        if name == "PutObject":
            if "if-none-match" in headers and headers["if-none-match"] != "*":
                raise Wrong(501, "NotImplemented", "if-none-match")
            old = _etag(objects[key][0]) if key in objects else ""
            if "if-none-match" in headers and old or headers.get("if-match", old) != old:
                raise Wrong(412, "PreconditionFailed", "At least one of the pre-conditions you specified did not hold")
            kept = {name: headers[name] for name in headers if name.startswith(("content-type", "x-amz-meta-"))}
            objects[key] = (body, self.now(), kept)
            return name, 200, b"", {}
        if name in ("GetObject", "HeadObject"):
            if key not in objects:  # quem não pode listar não fica sabendo que o arquivo não existe
                if self.rights and not self.rights.lists(bucket):
                    raise Wrong(403, "AccessDenied", "Access Denied")
                raise Wrong(404, "NoSuchKey", "The specified key does not exist.")
            return name, 200, objects[key][0], {**objects[key][2], "etag": _etag(objects[key][0])}
        if name == "ListObjects":
            return name, 200, self._list(query, objects), {"content-type": "application/xml"}
        if base64.b64encode(hashlib.md5(body).digest()).decode() != headers.get("content-md5") or "delete" not in query:
            raise Wrong(400, "InvalidRequest", "Missing required header for this request: Content-MD5")
        assert xml.fromstring(body).tag == "{http://s3.amazonaws.com/doc/2006-03-01/}Delete" and len(gone) <= 1000
        for one in gone:
            objects.pop(one, None)
        return name, 200, b'<DeleteResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"></DeleteResult>', {}

    def _list(self, query: dict[str, str], objects: dict[str, tuple[bytes, float, dict[str, str]]]) -> bytes:
        assert query.pop("list-type") == "2" and set(query) <= {"prefix", "start-after", "max-keys", "continuation-token"}, query
        after, most = query.get("continuation-token") or query.get("start-after", ""), min(1000, int(query["max-keys"]))
        keys = sorted(key for key in objects if key.startswith(query["prefix"]) and key > after)
        rows = "".join(f"<Contents><Key>{escape(key)}</Key><LastModified>{_iso(objects[key][1])}</LastModified>"
                       f"<Size>{len(objects[key][0])}</Size></Contents>" for key in keys[:most])
        more = f"<NextContinuationToken>{escape(keys[most - 1])}</NextContinuationToken>" if len(keys) > most else ""
        return f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{more}{rows}</ListBucketResult>'.encode()

    # DynamoDB --------------------------------------------------------------------------------------------------------------------
    def _key(self, fields: dict[str, Any], where: str) -> tuple[str, str]:
        if fields["TableName"] != self.called["table"]:
            raise Wrong(400, "ResourceNotFoundException", "Requested resource not found")
        part, key = fields[where]["part"]["S"], fields[where]["key"]["S"]
        if not part or not key or (where == "Key" and len(fields[where]) != 2):
            raise Wrong(400, "ValidationException", "The provided key element does not match the schema")
        return part, key

    def _guard(self, fields: dict[str, Any], old: dict[str, Any], *extra: str) -> Rule:
        rule = Rule(fields.get("ExpressionAttributeNames", {}), fields.get("ExpressionAttributeValues", {}))
        if "ExpressionAttributeNames" in fields and not rule.names or "ExpressionAttributeValues" in fields and not rule.values:
            raise Wrong(400, "ValidationException", "ExpressionAttributeNames must not be empty")
        fine = rule.true(fields["ConditionExpression"], old) if "ConditionExpression" in fields else True
        for text in extra:
            rule.used |= {word for word in rule.words(text) if word[0] in "#:"}
        rule.finish()
        if not fine:
            shown = {"Item": old} if fields.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD" and old else {}
            raise Wrong(400, "ConditionalCheckFailedException", "The conditional request failed", **shown)
        return rule

    def dynamodb_GetItem(self, fields: dict[str, Any]) -> dict[str, Any]:
        item = self.items.get(self._key(fields, "Key"))
        return {"Item": item} if item else {}

    def dynamodb_PutItem(self, fields: dict[str, Any]) -> dict[str, Any]:
        id = self._key(fields, "Item")
        self._guard(fields, self.items.get(id, {}))
        if len(json.dumps(fields["Item"])) > 400 * 1024:
            raise Wrong(400, "ValidationException", "Item size has exceeded the maximum allowed size")
        for value in fields["Item"].values():
            _plain(value)
        self.items[id] = fields["Item"]
        return {}

    def dynamodb_DeleteItem(self, fields: dict[str, Any]) -> dict[str, Any]:
        id = self._key(fields, "Key")
        self._guard(fields, self.items.get(id, {}))
        self.items.pop(id, None)
        return {}

    def dynamodb_UpdateItem(self, fields: dict[str, Any]) -> dict[str, Any]:
        id = self._key(fields, "Key")
        rule = self._guard(fields, self.items.get(id, {}), fields["UpdateExpression"])
        item = dict(self.items.get(id) or fields["Key"])
        words, doing = rule.words(fields["UpdateExpression"]), ""
        while words:
            word = words.pop(0)
            if word in ("SET", "ADD"):
                doing = word
            elif word != ",":
                name = rule.names[word]
                if doing == "SET":
                    assert words.pop(0) == "="
                    item[name] = rule.values[words.pop(0)]
                else:
                    item[name] = {"N": str(int(item.get(name, {"N": "0"})["N"]) + int(rule.values[words.pop(0)]["N"]))}
        self.items[id] = item
        return {"Attributes": item} if fields["ReturnValues"] == "ALL_NEW" else {}

    def dynamodb_Query(self, fields: dict[str, Any]) -> dict[str, Any]:
        rule = Rule(fields["ExpressionAttributeNames"], fields["ExpressionAttributeValues"])
        rows = [item for _, item in sorted(self.items.items()) if rule.true(fields["KeyConditionExpression"], item)]
        if not self.items:
            rule.true(fields["KeyConditionExpression"], {"part": {"S": "x"}, "key": {"S": "x"}})
        rule.finish()
        if "ExclusiveStartKey" in fields:
            rows = [item for item in rows if item["key"]["S"] > fields["ExclusiveStartKey"]["key"]["S"]]
        page = rows[:min(fields["Limit"], 3)]  # páginas curtas de propósito: quem lê só a primeira perde documento
        last = {"LastEvaluatedKey": {name: page[-1][name] for name in ("part", "key")}} if len(rows) > len(page) else {}
        return {"Items": page, "Count": len(page), **last}

    # SQS -------------------------------------------------------------------------------------------------------------------------
    def _queue(self, fields: dict[str, Any]) -> list[dict[str, Any]]:
        name = fields["QueueUrl"].removeprefix(f"{self.url}/{ACCOUNT}/")
        if name not in self.queues:
            raise Wrong(400, "QueueDoesNotExist", "The specified queue does not exist.")
        return self.queues[name]

    def _held(self, fields: dict[str, Any], receipt: str) -> dict[str, Any]:
        for message in self._queue(fields):
            if message["receipt"] == receipt:
                return message
        raise Wrong(400, "ReceiptHandleIsInvalid", "The input receipt handle is invalid.")

    def sqs_SendMessageBatch(self, fields: dict[str, Any]) -> dict[str, Any]:
        entries = fields["Entries"]
        ids = [entry["Id"] for entry in entries]
        if not 1 <= len(entries) <= 10 or len(set(ids)) != len(ids):
            raise Wrong(400, "TooManyEntriesInBatchRequest", "")
        if sum(len(entry["MessageBody"].encode()) for entry in entries) > 1_048_576:
            raise Wrong(400, "BatchRequestTooLong", "")
        done, failed = [], []
        for entry in entries:
            if not 0 <= entry.get("DelaySeconds", 0) <= 900 or re.search("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", entry["MessageBody"]):
                raise Wrong(400, "InvalidParameterValue", "delay or characters")
            if self.refuse.get("one message"):
                self.refuse["one message"].pop()
                failed.append({"Id": entry["Id"], "SenderFault": False, "Code": "InternalError", "Message": "try again"})
                continue
            self.count += 1
            self._queue(fields).append({"id": f"m-{self.count}", "body": entry["MessageBody"], "times": 0, "receipt": "",
                                        "from": self.now() + entry.get("DelaySeconds", 0)})
            done.append({"Id": entry["Id"], "MessageId": f"m-{self.count}", "MD5OfMessageBody": ""})
        return {"Successful": done, "Failed": failed}

    def sqs_ReceiveMessage(self, fields: dict[str, Any]) -> dict[str, Any]:
        if not 1 <= fields["MaxNumberOfMessages"] <= 10:
            raise Wrong(400, "InvalidParameterValue", "MaxNumberOfMessages")
        ready = [message for message in self._queue(fields) if message["from"] <= self.now()][:fields["MaxNumberOfMessages"]]
        for message in ready:
            self.count += 1
            message.update(times=message["times"] + 1, receipt=f"r-{self.count}", **{"from": self.now() + fields["VisibilityTimeout"]})
        return {"Messages": [self.shown(message) for message in ready]} if ready else {}

    def shown(self, message: dict[str, Any]) -> dict[str, Any]:
        return {"MessageId": message["id"], "ReceiptHandle": message["receipt"], "Body": message["body"],
                "Attributes": {"ApproximateReceiveCount": str(message["times"])}}

    def sqs_DeleteMessage(self, fields: dict[str, Any]) -> dict[str, Any]:
        self._queue(fields)[:] = [message for message in self._queue(fields) if message["receipt"] != fields["ReceiptHandle"]]
        return {}

    def sqs_ChangeMessageVisibility(self, fields: dict[str, Any]) -> dict[str, Any]:
        message = self._held(fields, fields["ReceiptHandle"])
        if message["from"] <= self.now():
            raise Wrong(400, "MessageNotInflight", "")
        if not 0 <= fields["VisibilityTimeout"] <= 43_200:
            raise Wrong(400, "InvalidParameterValue", "VisibilityTimeout")
        message["from"] = self.now() + fields["VisibilityTimeout"]
        return {}

    def sqs_ChangeMessageVisibilityBatch(self, fields: dict[str, Any]) -> dict[str, Any]:
        for entry in fields["Entries"]:
            self.sqs_ChangeMessageVisibility({"QueueUrl": fields["QueueUrl"], **entry})
        return {"Successful": [{"Id": entry["Id"]} for entry in fields["Entries"]], "Failed": []}

    def sqs_GetQueueAttributes(self, fields: dict[str, Any]) -> dict[str, Any]:
        queue, now = self._queue(fields), self.now()
        found = {"ApproximateNumberOfMessages": sum(m["from"] <= now for m in queue),
                 "ApproximateNumberOfMessagesDelayed": sum(m["from"] > now and not m["times"] for m in queue),
                 "ApproximateNumberOfMessagesNotVisible": sum(m["from"] > now and m["times"] > 0 for m in queue)}
        return {"Attributes": {name: str(found[name]) for name in fields["AttributeNames"]}}

    # Parameter Store -------------------------------------------------------------------------------------------------------------
    def ssm_GetParameters(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Não diz erro pelos que faltam, e devolve na ordem que quer."""
        names = self._ten(fields)
        found = [{"Name": name, "Type": self.parameters[name]["Type"], "Value": self.parameters[name]["Value"] if fields.get("WithDecryption") else "AQEC"}
                 for name in sorted(names, reverse=True) if name in self.parameters]
        return {"Parameters": found, "InvalidParameters": [name for name in names if name not in self.parameters]}

    def ssm_DeleteParameters(self, fields: dict[str, Any]) -> dict[str, Any]:
        gone = [name for name in self._ten(fields) if self.parameters.pop(name, None)]
        return {"DeletedParameters": gone, "InvalidParameters": sorted(set(fields["Names"]) - set(gone))}

    def _ten(self, fields: dict[str, Any]) -> list[str]:
        if not 1 <= len(fields["Names"]) <= 10:
            raise Wrong(400, "ValidationException", "Member must have length less than or equal to 10")
        return fields["Names"]

    def ssm_PutParameter(self, fields: dict[str, Any]) -> dict[str, Any]:
        size, name = len(fields["Value"].encode()), re.fullmatch(r"(/[a-zA-Z0-9_.-]+)+", fields["Name"])
        if fields["Type"] != "SecureString" or not name or fields["Tier"] != "Standard" or size > 4096:
            raise Wrong(400, "ValidationException", f"Value '{fields['Value']}' at 'value' failed to satisfy constraint")
        if fields.get("Overwrite") and "Tags" in fields:
            raise Wrong(400, "ValidationException", "Invalid request: tags and overwrite can't be used together.")
        if fields["Name"] in self.parameters and not fields.get("Overwrite"):
            raise Wrong(400, "ParameterAlreadyExists", "The parameter already exists.")
        tags = {tag["Key"]: tag["Value"] for tag in fields.get("Tags", ())}
        old = self.parameters.get(fields["Name"], {"times": 0, "tags": tags})
        self.parameters[fields["Name"]] = {**fields, "times": old["times"] + 1, "tags": old["tags"]}
        return {"Version": old["times"] + 1, "Tier": "Standard"}

    # Fargate e Lambda --------------------------------------------------------------------------------------------------------------
    def ecs_RunTask(self, fields: dict[str, Any]) -> dict[str, Any]:
        if fields["taskDefinition"] not in json.loads(self.called["tasks"]).values() or len(json.dumps(fields["overrides"])) > 8192:
            raise Wrong(400, "InvalidParameterException", "task or overrides")
        known = [task for task in self.tasks.values() if task["clientToken"] == fields["clientToken"]]
        if not known:
            self.count += 1
            id = f"{self.count:032x}"
            arn = f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/{fields['cluster']}/{id}"
            self.tasks[id] = {"taskArn": arn, "lastStatus": "PROVISIONING", "containers": [{"name": "job"}], **fields}
            known = [self.tasks[id]]
        return {"tasks": known, "failures": []}

    def ecs_DescribeTasks(self, fields: dict[str, Any]) -> dict[str, Any]:
        found = [self.tasks[id] for id in fields["tasks"] if id in self.tasks]
        return {"tasks": found, "failures": [{"arn": id, "reason": "MISSING"} for id in fields["tasks"] if id not in self.tasks]}

    def ecs_StopTask(self, fields: dict[str, Any]) -> dict[str, Any]:
        task = self.tasks.get(fields["task"].rpartition("/")[2])
        if not task:
            raise Wrong(400, "InvalidParameterException", "The referenced task was not found.")
        task.update(lastStatus="STOPPED", stoppedReason=fields["reason"])
        return {"task": task}

    def ecs_ListTasks(self, fields: dict[str, Any]) -> dict[str, Any]:
        return {"taskArns": [task["taskArn"] for task in self.tasks.values() if task["lastStatus"] != "STOPPED"]}

    def logs_FilterLogEvents(self, fields: dict[str, Any]) -> dict[str, Any]:
        if fields["logGroupName"] not in self.log_events:
            raise Wrong(400, "ResourceNotFoundException", "The specified log group does not exist.")
        rows = [row for row in self.log_events[fields["logGroupName"]] if row["timestamp"] >= fields["startTime"]]
        first = int(fields.get("nextToken", "0"))
        more = {"nextToken": str(first + 2)} if len(rows) > first + 2 else {}
        return {"events": rows[first:first + 2], **more}

    def function(self, service: str, method: str, target: str, body: bytes, headers: dict[str, str]) -> Answer:
        fields = json.loads(body or b"{}")
        self.record(service, f"{method} {target}", fields)
        if headers.get("x-amz-invocation-type") == "Event":  # a AWS só diz que guardou o pedido; quem roda é `Host.fixes`
            if not re.fullmatch(self.later, target):
                raise Wrong(404, "ResourceNotFoundException", "Function not found")
            self.calls.append((target.split("/")[3], fields))
            return target, 202, b"", {}
        for pattern, act in self.functions.items():
            if re.fullmatch(pattern, f"{method} {target}"):
                status, answer, *more = act(fields)
                return target, status, json.dumps(answer).encode(), more[0] if more else {}
        return target, 404, b'{"Message": "Function not found"}', {"x-amzn-errortype": "ResourceNotFoundException:"}

    def monitoring(self, headers: dict[str, str], body: bytes) -> Answer:
        """O CloudWatch fala por formulário e responde em XML."""
        fields = dict(urllib.parse.parse_qsl(body.decode(), strict_parsing=True))
        operation = fields.pop("Action")
        if headers["content-type"] != "application/x-www-form-urlencoded" or fields.pop("Version") != "2010-08-01":
            raise Wrong(400, "InvalidAction", operation)
        if operation != "SetAlarmState" or set(fields) != {"AlarmName", "StateValue", "StateReason"}:
            raise Wrong(400, "ValidationError", str(fields))
        self.record("monitoring", operation, fields)
        return operation, 200, b"<SetAlarmStateResponse></SetAlarmStateResponse>", {}


def _etag(body: bytes) -> str:
    return f'"{hashlib.md5(body).hexdigest()}"'


def _iso(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
