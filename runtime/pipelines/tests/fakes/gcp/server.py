"""O Google Cloud de mentira. Recusa o que o de verdade recusaria: token errado, campo que não existe, nome inválido, limite passado.

O comportamento vem das páginas do Google e cobre só o que o Racky usa; o do Firestore foi comparado com o emulador oficial. O relógio
é nosso (`now`), para passar o tempo sem dormir.
"""

from __future__ import annotations

import base64
import datetime as dt
import email
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from tests.fakes.gcp.firestore import Firestore, only
from tests.fakes.gcp.wire import Asked, Raw, Wire, Wrong

PROJECT, NUMBER, REGION = "demo-project", "123456789012", "us-central1"
TOKEN = "ya29.of-the-service"
PUSH = {"user-agent": "CloudPubSub-Google", "from": "noreply@google.com"}
TICK = {"user-agent": "Google-Cloud-Scheduler", "x-cloudscheduler": "true", "x-cloudscheduler-jobname": "racky-hotel-prices"}


class FakeGoogle(Wire):
    """Os dados de um pipeline que já foi criado, com os recursos de `base`. Vazio: um projeto em que não há nada."""

    def __init__(self, base: str = "racky-hotel-prices"):
        super().__init__(self._route)
        self.ahead = 0.0
        self.tokens = [TOKEN]  # os que valem agora; o último é o que os metadados entregam
        self.firestore = Firestore(self.now)
        self.objects: dict[str, dict[str, tuple[bytes, float, str]]] = {}
        self.topics: dict[str, list[dict[str, Any]]] = {}  # o que cada tópico já recebeu
        self.subscriptions: dict[str, dict[str, Any]] = {}
        if base:
            self.firestore.databases["(default)"] = {}
            self.objects[f"{NUMBER}-{base}"] = {}
            self.topics |= {base: [], f"{base}_dead": []}
            self.subscriptions |= {name: {"topic": name, "messages": []} for name in self.topics}
        self.secrets: dict[str, list[dict[str, Any]]] = {}
        self.secret_settings: dict[str, dict[str, Any]] = {}
        self.jobs: dict[str, dict[str, dict[str, Any]]] = {}               # job: execução: documento
        self.count = 0

    def now(self) -> float:
        return time.time() + self.ahead

    def pass_time(self, seconds: float) -> None:
        self.ahead += seconds

    def addresses(self) -> dict[str, str]:
        """O endereço de cada serviço aqui: o caminho depois dele é o mesmo do Google."""
        return {"firestore": f"{self.url}/firestore/v1", "storage": f"{self.url}/storage", "pubsub": f"{self.url}/pubsub/v1",
                "secrets": f"{self.url}/secrets/v1", "run": f"{self.url}/run/v2", "monitoring": f"{self.url}/monitoring/v3",
                "metadata": f"{self.url}/metadata"}

    def _route(self, asked: Asked) -> tuple[str, Any]:
        service, _, path = asked.path.lstrip("/").partition("/")
        if service == "metadata":
            return "token", self._metadata(asked, path)
        name = _operation(service, asked.method, path)
        self._enter(service, name, asked, path)
        if self.refuse.get(name):
            raise self.refuse[name].pop(0)
        if asked.body and service != "storage" and not asked.headers.get("content-type", "").startswith("application/json"):
            raise Wrong(400, "INVALID_ARGUMENT", "the body must be JSON")
        return name, getattr(self, f"_{service}")(asked, path)

    def _enter(self, service: str, name: str, asked: Asked, path: str) -> None:
        """Confere quem está pedindo."""
        if bearer(asked) not in self.tokens:
            raise Wrong(401, "UNAUTHENTICATED", "Request had invalid authentication credentials.")

    def _metadata(self, asked: Asked, path: str) -> Any:
        if asked.headers.get("metadata-flavor") != "Google":
            raise Wrong(403, "PERMISSION_DENIED", "Missing Metadata-Flavor:Google header.")
        if path == "computeMetadata/v1/project/numeric-project-id":
            return Raw(NUMBER.encode(), "application/text")
        if path != "computeMetadata/v1/instance/service-accounts/default/token":
            raise Wrong(404, "NOT_FOUND", path)
        return {"access_token": self.tokens[-1], "expires_in": 3599, "token_type": "Bearer"}

    def _firestore(self, asked: Asked, path: str) -> Any:
        path, _, verb = path.removeprefix("v1/").rpartition(":")
        return self.firestore.answer(urllib.parse.unquote(path), verb, asked.json())

    # Cloud Storage ---------------------------------------------------------------------------------------------------------------
    def _storage(self, asked: Asked, path: str) -> Any:
        if path == "batch/storage/v1":
            return self._batch(asked)
        upload, plain = re.fullmatch(r"upload/storage/v1/b/([^/]+)/o", path), re.fullmatch(r"storage/v1/b/([^/]+)/o(?:/([^/]+))?", path)
        bucket = (upload or plain or [None, ""])[1]
        if bucket not in self.objects:
            raise Wrong(404, "404", "The specified bucket does not exist.")
        held = self.objects[bucket]
        if upload and asked.method == "POST":
            return self._upload(asked, held)
        if plain and not plain[2] and asked.method == "GET":
            return self._list(asked, held)
        name = urllib.parse.unquote(plain[2])
        if asked.method == "DELETE":
            if held.pop(name, None) is None:
                raise Wrong(404, "404", f"No such object: {bucket}/{name}")
            return Raw(b"", status=204)
        if name not in held:
            missing = f"No such object: {bucket}/{name}"
            if asked.query.get("alt") == "media":
                return Raw(missing.encode(), "text/html; charset=UTF-8" if "html" in asked.query else "text/plain", 404)
            raise Wrong(404, "404", missing)
        data, at, type = held[name]
        if asked.query.get("alt") == "media":
            return Raw(data, type)
        return {"name": name, "size": str(len(data)), "md5Hash": base64.b64encode(hashlib.md5(data).digest()).decode()}

    def _upload(self, asked: Asked, held: dict[str, Any]) -> Any:
        only(asked.query, "uploadType", "name", "ifGenerationMatch", "fields")
        name = asked.query["name"]
        if asked.query["uploadType"] != "media" or not name or len(name.encode()) > 1024 or "content-type" not in asked.headers:
            raise Wrong(400, "400", "Required")
        if asked.query.get("ifGenerationMatch") == "0" and name in held:
            raise Wrong(412, "412", "At least one of the pre-conditions you specified did not hold.")
        held[name] = (asked.body, self.now(), asked.headers["content-type"])
        return {"name": name}

    def _list(self, asked: Asked, held: dict[str, Any]) -> Any:
        only(asked.query, "prefix", "startOffset", "maxResults", "pageToken", "fields", "alt", "projection", "versions")  # os três do fim, só o gcloud
        size = min(int(asked.query["maxResults"]), 1000)
        if size < 1:
            raise Wrong(400, "400", "Invalid value for maxResults")
        start = asked.query.get("pageToken", asked.query.get("startOffset", ""))
        names = sorted((name for name in held if name.startswith(asked.query.get("prefix", "")) and name >= start), key=str.encode)
        page = {"items": [{"name": name, "size": str(len(held[name][0])), "updated": stamp(held[name][1]), "generation": "1"} for name in names[:size]]}
        return {**(page if names else {}), **({"nextPageToken": names[size]} if len(names) > size else {})}

    def _batch(self, asked: Asked) -> Raw:
        """Cada parte é um pedido HTTP inteiro, só com o caminho; a resposta traz uma parte por pedido, na mesma ordem."""
        parts = email.message_from_bytes(b"content-type: " + asked.headers["content-type"].encode() + b"\r\n\r\n" + asked.body).get_payload()
        if not isinstance(parts, list) or len(parts) > 100:
            raise Wrong(400, "400", "Failed to parse batch request, or it has more than 100 calls.")
        said = []
        for part in parts:
            method, path, version = part.get_payload().splitlines()[0].split(" ")
            if part.get_content_type() != "application/http" or version != "HTTP/1.1" or not path.startswith("/storage/v1/"):
                raise Wrong(400, "400", "Failed to parse batch request.")
            try:
                if self.refuse.get("one delete"):
                    raise self.refuse["one delete"].pop(0)
                one = Asked(method, path, {}, asked.headers)
                self._enter("storage", "one delete", one, path.lstrip("/"))
                self._storage(one, path.lstrip("/"))
                said.append("HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
            except Wrong as error:
                said.append(f"HTTP/1.1 {error.status} Refused\r\nContent-Type: application/json\r\n\r\n{{}}")
        head = "--batch_x\r\nContent-Type: application/http\r\nContent-ID: <response-{}>\r\n\r\n{}\r\n"
        body = "".join(head.format(number, one) for number, one in enumerate(said))
        return Raw(f"{body}--batch_x--\r\n".encode(), "multipart/mixed; boundary=batch_x")

    # Pub/Sub ---------------------------------------------------------------------------------------------------------------------
    def _pubsub(self, asked: Asked, path: str) -> Any:
        found = re.fullmatch(rf"v1/projects/{PROJECT}/(topics|subscriptions)/([A-Za-z][\w.~+%-]{{2,254}}):(\w+)", path)
        if not found or found[2] not in getattr(self, found[1]):
            raise Wrong(404, "NOT_FOUND", f"Resource not found ({path}).")
        body = asked.json()
        if found[1] == "topics":
            return self._publish(found[2], body, len(asked.body))
        subscription = self.subscriptions[found[2]]
        if subscription.get("push") or subscription.get("pushConfig"):
            raise Wrong(400, "FAILED_PRECONDITION", "This method is not supported for this subscription type.")
        held = subscription["messages"]
        if found[3] == "pull":
            only(body, "maxMessages", "returnImmediately")
            return {"receivedMessages": taken} if (taken := self._take(held, body["maxMessages"])) else {}
        for one in held:
            if found[3] == "modifyAckDeadline" and one["receipt"] in body["ackIds"]:
                if not 0 <= body["ackDeadlineSeconds"] <= 600:
                    raise Wrong(400, "INVALID_ARGUMENT", "ackDeadlineSeconds must be from 0 to 600.")
                one["until"] = self.now() + body["ackDeadlineSeconds"]
        if found[3] == "acknowledge":
            held[:] = [one for one in held if one["receipt"] not in body["ackIds"]]
        return {}

    def _publish(self, topic: str, body: dict[str, Any], size: int) -> Any:
        only(body, "messages")
        if not 0 < len(body["messages"]) <= 1000 or size > 10_000_000:
            raise Wrong(400, "INVALID_ARGUMENT", "The value for message_count is too large, or the request is over 10 MB.")
        ids = []
        for message in body["messages"]:
            only(message, "data", "attributes", "orderingKey")
            base64.b64decode(message["data"], validate=True)
            self.count += 1
            full = {**message, "messageId": str(self.count), "publishTime": stamp(self.now())}
            self.topics[topic].append(full)
            for held in self.subscriptions.values():
                if held["topic"] == topic:
                    held["messages"].append({"message": full, "until": 0.0, "times": 0, "receipt": f"receipt-{self.count}"})
            ids.append(str(self.count))
        return {"messageIds": ids}

    def _take(self, held: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        taken = [one for one in held if one["until"] <= self.now()][:limit]
        for one in taken:
            one["until"], one["times"] = self.now() + 10, one["times"] + 1
        return [{"ackId": one["receipt"], "message": one["message"], "deliveryAttempt": one["times"]} for one in taken]

    def _monitoring(self, asked: Asked, path: str) -> Any:
        only(asked.query, "filter", "interval.startTime", "interval.endTime")
        found = re.fullmatch(r'metric\.type="pubsub\.googleapis\.com/subscription/(\w+)" AND resource\.labels\.subscription_id="([\w-]+)"',
                             asked.query["filter"])
        if path != f"v3/projects/{PROJECT}/timeSeries" or not found:
            raise Wrong(400, "INVALID_ARGUMENT", "The supplied filter does not match any time series.")
        held = self.subscriptions[found[2]]["messages"]
        out = sum(one["until"] > self.now() for one in held)
        number = {"num_unacked_messages_by_region": len(held), "num_outstanding_messages": out}[found[1]]
        point = {"interval": {"endTime": asked.query["interval.endTime"]}, "value": {"int64Value": str(number)}}
        return {"timeSeries": [{"metric": {}, "points": [point]}]} if held else {}

    def push(self, name: str, address: str, attempts: int = 5) -> list[int]:
        self.subscriptions[name]["push"] = True
        return self.deliver(name, lambda body: post(address, body, PUSH), attempts, f"{name}_dead")

    def deliver(self, name: str, send: Callable[[dict[str, Any]], int], attempts: int, dead: str) -> list[int]:
        """Entrega o que está na hora, no formato da página "Push subscriptions", e faz o que o Pub/Sub faz com cada resposta."""
        subscription = self.subscriptions[name]
        said = []
        for one in [one for one in subscription["messages"] if one["until"] <= self.now()]:
            one["times"] += 1
            message = {**one["message"], "message_id": one["message"]["messageId"], "publish_time": one["message"]["publishTime"]}
            count = {"deliveryAttempt": one["times"]} if dead else {}  # só quem tem para onde mandar as que desistiu conta
            body = {**count, "message": message, "subscription": f"projects/{PROJECT}/subscriptions/{name}"}
            said.append(send(body))
            if said[-1] in (102, 200, 201, 202, 204):
                subscription["messages"].remove(one)
            elif dead and one["times"] >= attempts:
                subscription["messages"].remove(one)
                marks = {"CloudPubSubDeadLetterSourceDeliveryCount": str(one["times"]), "CloudPubSubDeadLetterSourceSubscription": name,
                         "CloudPubSubDeadLetterSourceSubscriptionProject": PROJECT,
                         "CloudPubSubDeadLetterSourceTopicPublishTime": one["message"]["publishTime"]}
                self._publish(dead, {"messages": [{"data": one["message"]["data"], "attributes": marks}]}, 0)
            else:
                one["until"] = self.now() + min(600, 10 * 2 ** (one["times"] - 1))
        return said

    def tick(self, address: str) -> int:
        """O Cloud Scheduler, com os cabeçalhos da página dele."""
        return post(address, None, {**TICK, "x-cloudscheduler-scheduletime": stamp(self.now())})

    # Secret Manager --------------------------------------------------------------------------------------------------------------
    def _secrets(self, asked: Asked, path: str) -> Any:
        found = re.fullmatch(rf"v1/projects/(?:{PROJECT}|{NUMBER})/secrets(?:/([\w-]{{1,255}}))?(.*)", path)
        if not found:
            raise Wrong(400, "INVALID_ARGUMENT", "The provided Secret ID does not match the expected format.")
        name, rest = found[1], found[2]
        if name is None:
            only(asked.json(), "replication", "labels")
            self.secrets[asked.query["secretId"]] = []
            self.secret_settings[asked.query["secretId"]] = asked.json()
            return {"name": f"projects/{NUMBER}/secrets/{asked.query['secretId']}"}
        if name not in self.secrets:
            raise Wrong(404, "NOT_FOUND", f"Secret [projects/{NUMBER}/secrets/{name}] not found.")
        versions, base = self.secrets[name], f"projects/{NUMBER}/secrets/{name}/versions"
        if rest == ":addVersion":
            data = asked.json()["payload"]["data"]
            if len(base64.b64decode(data, validate=True)) > 65536:
                raise Wrong(400, "INVALID_ARGUMENT", "The payload is larger than 65536 bytes.")
            versions.append({"data": data, "state": "ENABLED"})
            return {"name": f"{base}/{len(versions)}", "state": "ENABLED"}
        if rest == "/versions":
            alive = [{"name": f"{base}/{i}", "state": one["state"]} for i, one in enumerate(versions, 1) if one["state"] == "ENABLED"]
            return {"versions": alive[::-1]} if asked.query == {"filter": "state:ENABLED"} else {}
        if rest in ("/versions/latest", "/versions/latest:access"):
            if not versions:
                raise Wrong(404, "NOT_FOUND", f"Secret [{base}] not found or has no versions.")
            if rest == "/versions/latest":
                return {"name": f"{base}/{len(versions)}", "state": versions[-1]["state"]}
            return {"name": f"{base}/{len(versions)}", "payload": {"data": versions[-1]["data"]}}
        number = int(re.fullmatch(r"/versions/(\d+):destroy", rest)[1])
        versions[number - 1] = {"data": None, "state": "DESTROYED"}
        return {"name": f"{base}/{number}", "state": "DESTROYED"}

    # Cloud Run jobs --------------------------------------------------------------------------------------------------------------
    def _run(self, asked: Asked, path: str) -> Any:
        root = f"projects/{PROJECT}/locations/{REGION}/jobs"
        found = re.fullmatch(rf"v2/{root}/([a-z][a-z0-9-]*)(?:/executions/([a-z0-9-]+))?(?::(run|cancel))?", path)
        runs = self.jobs.get(found[1]) if found else None
        if runs is None or (found[2] and found[2] not in runs):
            raise Wrong(404, "NOT_FOUND", f"Resource '{path}' was not found.")
        if found[3] == "run":
            only(asked.json(), "overrides")
            only(asked.json().get("overrides", {}), "containerOverrides", "taskCount", "timeout")
            self.count += 1
            name = f"{found[1]}-{self.count:05x}"
            runs[name] = {"name": f"{root}/{found[1]}/executions/{name}", "asked": asked.json()}
            return {"name": f"projects/{PROJECT}/locations/{REGION}/operations/{self.count}", "metadata": {"name": runs[name]["name"]}}
        run = runs[found[2]]
        if found[3] == "cancel":
            if run.get("completionTime"):
                raise Wrong(400, "FAILED_PRECONDITION", "The execution is already complete.")
            run.update(completionTime=stamp(self.now()), cancelledCount=1)
        return {name: value for name, value in run.items() if name != "asked"}


def bearer(asked: Asked) -> str:
    return asked.headers.get("authorization", "").removeprefix("Bearer ")


def post(address: str, body: Any, headers: dict[str, str]) -> int:
    data = b"" if body is None else json.dumps(body).encode()
    kind = {} if body is None else {"content-type": "application/json"}
    asked = urllib.request.Request(address, data=data, method="POST", headers={**kind, **headers, "authorization": "Bearer signed-by-google"})
    try:
        with urllib.request.urlopen(asked, timeout=10) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


def _operation(service: str, method: str, path: str) -> str:
    """O nome curto de um pedido: `commit`, `publish`, `access`. O Cloud Storage não usa verbo no caminho."""
    if service == "storage":
        read = "download" if "/o/" in path else "list files" if path.endswith("/o") else f"{method} bucket"
        return {"batch": "delete files", "upload": "upload", "storage": read}.get(path.partition("/")[0], path)
    return path.rpartition(":")[2] if ":" in path else f"{method} {path.rpartition('/')[2]}"


def packet(message: dict[str, Any]) -> Any:
    """O que o Racky pôs numa mensagem publicada."""
    return json.loads(base64.b64decode(message["data"]))


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
