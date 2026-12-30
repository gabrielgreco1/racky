"""O projeto inteiro de mentira: o que se cria nele, quem pode o quê, e quem chama quem.

`FakeGoogle` responde pelos dados. Aqui está o resto: os serviços que alguém precisa ligar, as permissões com as condições, o que o `gcloud`
pede para criar e apagar, e o Pub/Sub e o relógio chamando o serviço fechado. Recusa o que o Google recusaria: a ordem errada, um nome
inválido, uma conta sem permissão. O formato dos pedidos é o do `gcloud` 593: `tests/live/test_gcp_gcloud.py` roda o de verdade contra esta
conta. O que cada papel permite vem das páginas do Google.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import urllib.parse
from collections.abc import Callable
from typing import Any, Protocol

from tests.fakes.gcp.firestore import only
from tests.fakes.gcp.server import NUMBER, PROJECT, PUSH, REGION, TICK, FakeGoogle, bearer, stamp
from tests.fakes.gcp.wire import Asked, Raw, Wrong

PERSON, LOGIN = "ana@acme.com", "ya29.of-a-person"
AGENT = f"service-{NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com"
BILLING = "billingAccounts/AAAAAA-BBBBBB-CCCCCC"
NEW = ("bigquery", "storage", "logging", "monitoring")  # o que um projeto novo já traz ligado
_ROBOT = "ya29.of-the-account."
_ROOT = f"projects/{PROJECT}"
_NEEDS = {"firestore": "firestore", "storage": "storage", "pubsub": "pubsub", "secrets": "secretmanager", "run": "run", "run_v1": "run",
          "monitoring": "monitoring", "scheduler": "cloudscheduler", "artifacts": "artifactregistry", "iam": "iam", "logs": "logging",
          "sql": "sqladmin", "bigquery": "bigquery", "agents": "workloadidentity",
          "aiplatform": "aiplatform"}
_QUOTA = {"firestore", "secrets", "run", "run_v1", "monitoring", "scheduler", "artifacts", "logs", "sql"}
ROLES = {
    "roles/owner": set(),  # o da pessoa: o dela não é conferido
    "roles/datastore.user": {"datastore.entities"},
    "roles/pubsub.publisher": {"pubsub.topics.publish"},
    "roles/pubsub.subscriber": {"pubsub.subscriptions.consume"},
    "roles/storage.objectViewer": {"storage.objects.get", "storage.objects.list"},
    "roles/storage.objectCreator": {"storage.objects.create"},
    "roles/storage.objectUser": {"storage.objects.get", "storage.objects.list", "storage.objects.create", "storage.objects.delete"},
    "roles/secretmanager.secretAccessor": {"secretmanager.versions.access"},
    "roles/secretmanager.secretVersionManager": {f"secretmanager.versions.{verb}" for verb in ("add", "destroy", "get", "list")},
    "roles/run.jobsExecutor": {"run.jobs.run", "run.executions.cancel"},
    "roles/run.jobsExecutorWithOverrides": {"run.jobs.run", "run.jobs.runWithOverrides", "run.executions.cancel"},
    "roles/run.viewer": {"run.jobs.get", "run.executions.get", "run.services.get"},
    "roles/run.servicesInvoker": {"run.routes.invoke"},
    "roles/iam.serviceAccountTokenCreator": {"iam.serviceAccounts.getOpenIdToken"},
}
_MOMENT = {"etag", "revision", "ready", "generation", "client.knative.dev/nonce", "resourceVersion", "next", "lastAttemptTime", "status"}
_NAMES = {  # o que cada nome aceita
    "serviceAccounts": r"[a-z][a-z0-9-]{4,28}[a-z0-9]", "b": r"(?!goog)(?!.*g[o0]{2}g)[a-z0-9][a-z0-9_.-]{1,61}[a-z0-9]",
    "databases": r"\(default\)|[a-z][a-z0-9-]{2,61}[a-z0-9]", "topics": r"(?!goog)[A-Za-z][\w.~+%-]{2,254}", "secrets": r"[\w-]{1,255}",
    "subscriptions": r"(?!goog)[A-Za-z][\w.~+%-]{2,254}", "repositories": r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?",
    "services": r"[a-z]([a-z0-9-]{0,47}[a-z0-9])?", "jobs": r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?", "clocks": r"[\w-]{1,500}",
    "roles": r"[\w.]{3,64}",
}


class Containers(Protocol):
    """Quem roda os contêineres da conta. `key` é `services/<nome>` ou `jobs/<nome>`."""

    def start(self, key: str, revision: dict[str, Any]) -> None:
        """Preenche `revision["trouble"]`: vazio quando subiu, ou o que o contêiner escreveu. Pode ser depois."""

    def call(self, key: str, path: str, body: bytes, headers: dict[str, str]) -> int: ...


class Cloud(FakeGoogle):
    def __init__(self, containers: Any, *, on: tuple[str, ...] = NEW):
        super().__init__(base="")
        self.on = {name: 0.0 for name in on}                 # serviço: quando foi ligado
        self.lag = 0.0                                       # segundos para uma permissão, uma conta ou um serviço novo valer
        self.things: dict[str, dict[str, Any]] = {}          # topics/x, services/x...: o que o Google guarda
        owner = {"role": "roles/owner", "members": [f"user:{PERSON}"]}
        self.policies: dict[str, dict[str, Any]] = {_ROOT: {"etag": "BwY00000", "bindings": [owner]}}  # a mesma chave, ou `projects/<id>`
        self.since: dict[tuple[str, ...], float] = {}        # quando cada coisa e cada permissão nasceu
        self.projects: dict[str, dict[str, Any]] = {PROJECT: {"projectId": PROJECT, "projectNumber": NUMBER, "name": "Demo project",
                                                              "lifecycleState": "ACTIVE", "billing": BILLING, "can": None}}
        self.logs: list[dict[str, Any]] = []
        self.databases: list[dict[str, Any]] = []            # instâncias do Cloud SQL
        self.datasets: list[dict[str, Any]] = []
        self.regions = [REGION, "southamerica-east1"]
        self.containers: Containers = containers(self)
        self.operations: dict[str, dict[str, Any]] = {}
        self.claude: Callable[[dict[str, Any]], Any] = lambda body: {}  # o que o modelo responde
        self._etag = 0

    # Para os testes ----------------------------------------------------------------------------------------------------------------
    def addresses(self, account: str = "") -> dict[str, str]:
        """`account`: as de um contêiner, com os metadados da conta de serviço dele."""
        more = {name: f"{self.url}/{name}/{version}" for name, version in (
            ("scheduler", "v1"), ("artifacts", "v1"), ("iam", "v1"), ("projects", "v1"), ("apis", "v1"), ("logs", "v2"), ("sql", "v1"),
            ("bigquery", "bigquery/v2"), ("billing", "v1"))}
        return {**super().addresses(), **more, "run_v1": f"{self.url}/run_v1", "metadata": f"{self.url}/metadata/{account}",
                "receiver": f"{self.url}/receiver"}

    def picture(self) -> dict[str, Any]:
        """Tudo o que há na conta agora, sem as horas e as marcas do momento, para comparar antes e depois."""
        def bare(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: bare(one) for key, one in sorted(value.items()) if key not in _MOMENT}
            return [bare(one) for one in value] if isinstance(value, list) else value
        policies = {key: sorted((one["role"], sorted(one["members"]), json.dumps(one.get("condition", {}), sort_keys=True))
                                for one in policy["bindings"]) for key, policy in sorted(self.policies.items()) if policy["bindings"]}
        return copy.deepcopy({"on": sorted(self.on), "things": bare(self.things), "policies": policies,
                              "files": {name: sorted(files) for name, files in self.objects.items()},
                              "documents": sorted({name.split("/")[-2] for docs in self.firestore.databases.values() for name in docs}),
                              "secrets": {name: sum(one["state"] == "ENABLED" for one in versions) for name, versions in self.secrets.items()}})

    def log(self, key: str, text: str, *, severity: str = "ERROR", request: bool = False, ago: float = 0) -> None:
        kind, name = key.split("/")
        where = {"service_name": name} if kind == "services" else {"job_name": name}
        said = {"textPayload": text} if request else {"jsonPayload": {"message": text}}
        self.logs.append({"timestamp": stamp(self.now() - ago), "severity": severity, "request": request, **said, "resource": {
            "type": "cloud_run_revision" if kind == "services" else "cloud_run_job", "labels": {**where, "location": REGION}}})

    def sleep(self, seconds: float) -> None:
        """O `sleep` de quem cria. O tempo passa só aqui, e enquanto isso o Pub/Sub e o relógio fazem o que fariam."""
        self.pass_time(seconds)
        self.turn()

    def turn(self) -> None:
        for name, subscription in list(self.subscriptions.items()):
            if push := subscription.get("pushConfig"):
                dead = subscription.get("deadLetterPolicy") or {}
                topic, most = dead.get("deadLetterTopic", "").rpartition("/")[2], int(dead.get("maxDeliveryAttempts", 5))
                passes = self.may(AGENT, "pubsub.topics.publish", f"topics/{topic}")
                passes = passes and self.may(AGENT, "pubsub.subscriptions.consume", f"subscriptions/{name}")
                self.deliver(name, lambda body, push=push: self._push(push, body), most, topic if passes else "")
        for key, clock in list(self.things.items()):
            if key.startswith("clocks/") and self.now() >= clock["next"]:
                self._ring(clock)

    def _push(self, push: dict[str, Any], body: dict[str, Any]) -> int:
        """O Pub/Sub só consegue provar que é a conta escolhida se a conta dele puder fazer isso."""
        token = push["oidcToken"]
        if not self.may(AGENT, "iam.serviceAccounts.getOpenIdToken", f"serviceAccounts/{token['serviceAccountEmail']}"):
            return 403
        headers = {**PUSH, "content-type": "application/json"}
        return self._call(push["pushEndpoint"], token["audience"], token["serviceAccountEmail"], json.dumps(body).encode(), headers)

    def _ring(self, clock: dict[str, Any]) -> None:
        ask, token = clock["httpTarget"], clock["httpTarget"]["oidcToken"]
        clock["next"] = self.now() + 60
        status = self._call(ask["uri"], token["audience"], token["serviceAccountEmail"], b"", dict(TICK))
        clock.update(lastAttemptTime=stamp(self.now()), status={} if status < 300 else {"code": 7, "message": f"HTTP {status}"})

    def _call(self, address: str, audience: str, account: str, body: bytes, headers: dict[str, str]) -> int:
        """O Cloud Run antes do contêiner: o serviço existe, o token é para ele e a conta pode entrar."""
        parts = urllib.parse.urlsplit(address)
        key = next((key for key, thing in self.things.items() if thing.get("url") == f"https://{parts.netloc}"), None)
        if key is None:
            return 404
        meant = json.loads(self.things[key]["metadata"].get("annotations", {}).get("run.googleapis.com/custom-audiences", "[]"))
        if audience not in (*meant, self.things[key]["url"]):
            return 401
        if not self.may(account, "run.routes.invoke", key):
            return 403
        return self.containers.call(key, parts.path, body, headers) if self.things[key]["ready"] else 503

    def _route(self, asked: Asked) -> tuple[str, Any]:
        if asked.path.startswith("/receiver/"):
            return "receiver", self._knocked()
        operation = self.operations.get(asked.path.partition("/v1/")[2])
        return ("operation", operation) if operation else super()._route(asked)

    def _knocked(self) -> Raw:
        """O endereço público. Quem responde pelo contêiner é o Google, com uma página, enquanto ele não existe ou não é aberto."""
        name = next((key for key in self.things if key.startswith("services/") and key.endswith("-in")), "")
        thing = self.things.get(name, {})
        if not thing.get("ready"):
            return Raw(b"<html>404. That is an error.</html>", "text/html", 404)
        if thing["metadata"].get("annotations", {}).get("run.googleapis.com/invoker-iam-disabled") != "true":
            return Raw(b"<html>403 Forbidden</html>", "text/html", 403)
        return Raw(b"", status=404)

    # Quem pode o quê ---------------------------------------------------------------------------------------------------------------
    def token(self, account: str) -> str:
        return _ROBOT + account

    def _metadata(self, asked: Asked, path: str) -> Any:
        account, _, path = path.partition("/")
        said = super()._metadata(asked, path)
        return said if isinstance(said, Raw) else {**said, "access_token": self.token(account)}

    def _enter(self, service: str, name: str, asked: Asked, path: str) -> None:
        token = bearer(asked)
        account = token.removeprefix(_ROBOT)
        if token != LOGIN and (account == token or f"serviceAccounts/{account}" not in self.things):
            raise Wrong(401, "UNAUTHENTICATED", "Request had invalid authentication credentials.")
        api = _NEEDS.get(service)
        if api and self.now() < self.on.get(api, float("inf")) + self.lag:
            raise Wrong(403, "PERMISSION_DENIED", f"{api} API has not been used in project {NUMBER} before or it is disabled. Enable it by "
                                                  "visiting the console then retry. If you enabled this API recently, wait a few minutes.")
        if token == LOGIN:
            official = "google-cloud-sdk" in asked.headers.get("user-agent", "")
            if service in _QUOTA and asked.headers.get("x-goog-user-project") != PROJECT and not official:
                raise Wrong(403, "PERMISSION_DENIED", "Your application is authenticating by using local credentials. This API requires a "
                                                      "quota project, which is not set by default.")
        elif path != "batch/storage/v1":  # cada parte dele é conferida sozinha
            for permission, key, full in self._asks(service, name, asked, path):
                if not self.may(account, permission, key, full):
                    raise Wrong(403, "PERMISSION_DENIED", f"{account} does not have {permission} access to {full or key} (or it may not exist).")

    def _asks(self, service: str, name: str, asked: Asked, path: str) -> list[tuple[str, str, str]]:
        """O que o Google confere neste pedido: a permissão, a coisa em que ela pode ter sido dada e o nome que as condições comparam."""
        parts = path.split("/")
        if service == "firestore":
            return [("datastore.entities", "", "/".join(parts[1:5]))]
        if service == "storage":
            upload = parts[0] == "upload"
            bucket = parts[4 if upload else 3]
            file = asked.query["name"] if upload else urllib.parse.unquote(parts[5]) if len(parts) > 5 else ""
            full = f"projects/_/buckets/{bucket}/objects/{file}" if file else f"projects/_/buckets/{bucket}"
            if file and asked.method == "GET" and file not in self.objects.get(bucket, ()):  # só quem lista fica sabendo que ele não existe
                return [("storage.objects.get", f"b/{bucket}", full),
                        ("storage.objects.list", f"b/{bucket}", f"projects/_/buckets/{bucket}")]
            verbs = ["create", *(["delete"] if file in self.objects.get(bucket, ()) else [])] if upload else \
                ["delete"] if asked.method == "DELETE" else ["get" if file else "list"]
            return [(f"storage.objects.{verb}", f"b/{bucket}", full) for verb in verbs]
        if service == "aiplatform":
            return [("aiplatform.endpoints.predict", "", "")]
        verb = {"publish": "pubsub.topics.publish", "access": "secretmanager.versions.access", "addVersion": "secretmanager.versions.add",
                "GET versions": "secretmanager.versions.list", "destroy": "secretmanager.versions.destroy",
                "run": f"run.jobs.run{'WithOverrides' if name == 'run' and asked.json() else ''}",
                "cancel": "run.executions.cancel"}.get(name)
        if service == "run" and not verb and "/executions/" in path:
            verb = "run.executions.get"
        at = 6 if service == "run" else 4
        return [(verb or f"{service}: {name}", "/".join(parts[at - 1:at + 1]).partition(":")[0], "")]

    def may(self, account: str, permission: str, key: str, full: str = "") -> bool:
        for place in filter(None, (key, _ROOT)):
            for one in self.policies.get(place, {}).get("bindings", ()):
                when = one.get("condition", {}).get("expression", "")
                member = f"serviceAccount:{account}"
                if permission in self._allows(one["role"]) and member in one["members"] and _holds(when, full):
                    if self.now() >= self.since[place, one["role"], member, when] + self.lag:
                        return True
        return False

    def _allows(self, role: str) -> set[str]:
        """Os papéis que o projeto criou são `projects/<projeto>/roles/<nome>`. Apagado, um deles não dá mais nada."""
        made = self.things.get(role.removeprefix(f"{_ROOT}/"), {}) if role.startswith(f"{_ROOT}/") else {}
        return set() if made.get("deleted") else set(made.get("includedPermissions", ())) or ROLES.get(role, set())

    def _policy(self, key: str, verb: str, asked: Asked) -> Any:
        held = self.policies.setdefault(key, {"etag": self._tag(), "bindings": []})
        body = asked.json()
        if verb == "getIamPolicy":
            wanted = asked.query.get("optionsRequestedPolicyVersion") or asked.query.get("options.requestedPolicyVersion") or \
                body.get("options", {}).get("requestedPolicyVersion") or 1
            if any("condition" in one for one in held["bindings"]) and int(wanted) < 3:  # as condições somem, e os papéis mudam de nome
                bare = [{"role": one["role"] + ("_withcond_a1b2c3" if "condition" in one else ""), "members": one["members"]}
                        for one in held["bindings"]]
                return {**held, "version": 1, "bindings": bare}
            return copy.deepcopy(held)
        new = body["policy"] if verb == "setIamPolicy" and "policy" in body else body
        if new.get("etag") and new["etag"] != held["etag"]:
            raise Wrong(409, "ABORTED", "There were concurrent policy changes. Please retry the whole read-modify-write with exponential backoff.")
        for one in new.get("bindings", ()):
            if "condition" in one and new.get("version") != 3:
                raise Wrong(400, "INVALID_ARGUMENT", "Policies with conditions must have version 3.")
            if one["role"] not in ROLES and not self._allows(one["role"]):
                raise Wrong(400, "INVALID_ARGUMENT", f"Role {one['role']} is not supported for this resource.")
            for member in one["members"]:
                if member.startswith("serviceAccount:"):
                    self._known(member.removeprefix("serviceAccount:"))
                self.since.setdefault((key, one["role"], member, one.get("condition", {}).get("expression", "")), self.now())
        bindings = [one for one in new.get("bindings", ()) if one["members"]]
        self.policies[key] = {"etag": self._tag(), "bindings": bindings, **({"version": new["version"]} if "version" in new else {})}
        return copy.deepcopy(self.policies[key])

    def _known(self, account: str) -> None:
        key = f"serviceAccounts/{account}"
        if key not in self.things or self.now() < self.since[(key,)] + self.lag:
            raise Wrong(400, "INVALID_ARGUMENT", f"Service account {account} does not exist.")

    def _tag(self) -> str:
        self._etag += 1
        return f"BwY{self._etag:05d}"  # em base64, como o de verdade

    # O que se cria e se apaga ------------------------------------------------------------------------------------------------------
    def _make(self, key: str, thing: dict[str, Any], taken: str = "Resource already exists in the project.") -> dict[str, Any]:
        kind, _, name = key.partition("/")
        if not re.fullmatch(_NAMES[kind], name.partition("@")[0]):
            raise Wrong(400, "INVALID_ARGUMENT", f"Invalid resource name: {name}")
        labels = thing.get("labels") or thing.get("metadata", {}).get("labels") or {}
        if any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,62}", one) or not re.fullmatch(r"[a-z0-9_-]{0,63}", labels[one]) for one in labels):
            raise Wrong(400, "INVALID_ARGUMENT", f"Invalid labels: {labels}")
        if key in self.things:
            raise Wrong(409, "ALREADY_EXISTS", taken)
        self.things[key], self.since[(key,)] = thing, self.now()
        return thing

    def _found(self, key: str) -> dict[str, Any]:
        if key not in self.things:
            raise Wrong(404, "NOT_FOUND", f"Resource not found (resource={key.partition('/')[2]}).")
        return self.things[key]

    def _drop(self, key: str) -> None:
        self._found(key)
        del self.things[key]
        self.policies.pop(key, None)

    def _done(self, name: str, answer: Any = None) -> dict[str, Any]:
        """O que demora responde com uma operação, que o `gcloud` acompanha."""
        self.count += 1
        made = {"name": f"{name}/operations/op-{self.count}".lstrip("/"), "done": True, "response": answer or {}}
        self.operations[made["name"]] = made
        return made

    def _all(self, kind: str, field: str) -> Any:
        """A lista de tudo de um tipo. Vazia, o Google responde sem o campo."""
        found = [thing for key, thing in self.things.items() if key.startswith(kind) and "name" in thing]
        return {field: found} if found else {}

    def _iam(self, asked: Asked, path: str) -> Any:
        if (asked.method, path) == ("GET", f"v1/{_ROOT}/serviceAccounts"):
            return self._all("serviceAccounts/", "accounts")
        if (asked.method, path) == ("POST", f"v1/{_ROOT}/serviceAccounts"):
            body = asked.json()
            only(body, "accountId", "serviceAccount")
            only(body["serviceAccount"], "description", "displayName")
            if len(body["serviceAccount"].get("description", "")) > 256:
                raise Wrong(400, "INVALID_ARGUMENT", "The description is too long.")
            email = f"{body['accountId']}@{PROJECT}.iam.gserviceaccount.com"
            taken = f"Service account {body['accountId']} already exists within project {_ROOT}."
            return self._make(f"serviceAccounts/{email}", {**body["serviceAccount"], "name": f"{_ROOT}/serviceAccounts/{email}",
                                                           "email": email, "projectId": PROJECT}, taken)
        if path.startswith(f"v1/{_ROOT}/roles"):
            return self._roles(asked, path)
        key, verb = _split(path, rf"v1/projects/(?:{PROJECT}|-)/(serviceAccounts/[^/:]+)(?::(\w+))?")
        if key not in self.things:
            raise Wrong(404, "NOT_FOUND", f"Unknown service account: {key}")
        if verb:
            return self._policy(key, verb, asked)
        if asked.method == "DELETE":
            self._drop(key)
            return {}
        return self.things[key]

    def _roles(self, asked: Asked, path: str) -> Any:
        """Um papel apagado ainda aparece, segura o nome por semanas e pode voltar."""
        key, verb = _split(path, rf"v1/{_ROOT}/(roles(?:/[^/:]+)?)(?::(\w+))?")
        if (asked.method, key) == ("POST", "roles"):
            body = asked.json()
            only(body, "roleId", "role")
            only(body["role"], "title", "description", "includedPermissions", "stage", "name", "etag")
            return self._make(f"roles/{body['roleId']}", {**body["role"], "name": f"{_ROOT}/roles/{body['roleId']}"},
                              f"A role named {body['roleId']} in {_ROOT} already exists.")
        role = self._found(key)
        if verb == "undelete" and not role.pop("deleted", False):
            raise Wrong(400, "FAILED_PRECONDITION", "The role is not deleted.")
        return role

    def _aiplatform(self, asked: Asked, path: str) -> Any:
        """O Claude servido pelo Google: só no endereço exato do modelo."""
        if (asked.method, path) != ("POST", f"v1/{_ROOT}/locations/global/publishers/anthropic/models/claude-opus-5-6:rawPredict"):
            raise Wrong(404, "NOT_FOUND", path)
        return self.claude(asked.json())

    def _projects(self, asked: Asked, path: str) -> Any:
        if path == "v1/projects":
            return {"projects": [_bare(one) for one in self.projects.values() if one["lifecycleState"] == "ACTIVE"]}
        project, verb = _split(path, r"v1/projects/([^/:]+)(?::(\w+))?")
        if project not in self.projects:
            raise Wrong(403, "PERMISSION_DENIED", "The caller does not have permission")
        held = self.projects[project]
        if verb == "testIamPermissions":
            return {"permissions": [one for one in asked.json()["permissions"] if self._can(held, one)]}
        return self._policy(f"projects/{project}", verb, asked) if verb else _bare(held)

    def _can(self, project: dict[str, Any], permission: str) -> bool:
        return project["can"] is None or permission in project["can"]

    def _apis(self, asked: Asked, path: str) -> Any:
        root = f"v1/projects/(?:{PROJECT}|{NUMBER})/services"
        if re.fullmatch(f"{root}:batchGet", path):
            asks = [value.rpartition("/")[2] for name, value in asked.pairs if name == "names"]
            if len(asks) > 30:
                raise Wrong(400, "INVALID_ARGUMENT", "Too many services.")
            state = {True: "ENABLED", False: "DISABLED"}
            return {"services": [{"name": f"projects/{NUMBER}/services/{one}", "state": state[one.partition(".")[0] in self.on]}
                                 for one in asks]}
        one = re.fullmatch(f"{root}/([a-z]+).googleapis.com(:enable)?", path)
        if one and not one[2]:
            return {"name": path.removeprefix("v1/"), "state": "ENABLED" if one[1] in self.on else "DISABLED"}
        if not one and not re.fullmatch(f"{root}:batchEnable", path):
            raise Wrong(404, "NOT_FOUND", path)
        for name in [one[1]] if one else [name.partition(".")[0] for name in asked.json()["serviceIds"]]:
            self.on.setdefault(name, self.now())
        return self._done("")

    def _agents(self, asked: Asked, path: str) -> Any:
        if path != f"v1/projects/{NUMBER}/locations/global/serviceProducers/pubsub.googleapis.com:generateServiceAgents":
            raise Wrong(404, "NOT_FOUND", path)
        self.things.setdefault(f"serviceAccounts/{AGENT}", {"email": AGENT})
        self.since.setdefault((f"serviceAccounts/{AGENT}",), self.now())
        return self._done(f"projects/{NUMBER}/locations/global")

    # Cloud Storage -----------------------------------------------------------------------------------------------------------------
    def _storage(self, asked: Asked, path: str) -> Any:
        if path == "storage/v1/b":
            only(asked.query, "project", "alt", "fields", "projection", "maxResults", "enableObjectRetention", "prettyPrint")
            if asked.method == "GET":
                return self._all("b/", "items")
            body = asked.json()
            self._make(f"b/{body['name']}", {**body, "location": body["location"].upper()}, "Your previous request to create the named "
                       "bucket succeeded and you already own it.")
            self.objects[body["name"]] = {}
            return self.things[f"b/{body['name']}"]
        bucket = re.fullmatch(r"storage/v1/b/([^/]+)(/iam|/storageLayout|/managedFolders)?", path)
        if not bucket:
            return super()._storage(asked, path)
        key = f"b/{bucket[1]}"
        if key not in self.things:
            raise Wrong(404, "404", "The specified bucket does not exist.")
        if bucket[2] in ("/storageLayout", "/managedFolders"):  # o gcloud pergunta antes de apagar: pastas de verdade também saem. Não há nenhuma
            return {}
        if bucket[2]:
            return self._policy(key, "getIamPolicy" if asked.method == "GET" else "setIamPolicy", asked)
        if asked.method == "PATCH":
            body = asked.json()
            self.things[key] = {**self.things[key], **body, "labels": {**self.things[key].get("labels", {}), **body.get("labels", {})}}
        if asked.method == "DELETE":
            if self.objects[bucket[1]]:
                raise Wrong(409, "409", "The bucket you tried to delete is not empty.")
            self._drop(key)
            del self.objects[bucket[1]]
            return Raw(b"", status=204)
        return self.things[key]

    # Firestore ---------------------------------------------------------------------------------------------------------------------
    def _firestore(self, asked: Asked, path: str) -> Any:
        if path == f"v1/{_ROOT}/locations":
            return self._places()
        if "/documents" in path:
            return super()._firestore(asked, path)
        if (asked.method, path) == ("POST", f"v1/{_ROOT}/databases"):
            only(asked.json(), "type", "locationId", "databaseEdition", "deleteProtectionState", "pointInTimeRecoveryEnablement",
                 "cmekConfig", "concurrencyMode", "firestoreDataAccessMode", "mongodbCompatibleDataAccessMode", "realtimeUpdatesMode")
            name = asked.query["databaseId"]
            self._make(f"databases/{name}", {"name": f"{_ROOT}/databases/{name}", **asked.json()}, "Database already exists. Please use "
                       "another database_id")
            self.firestore.databases[name] = {}
            return self._done(f"{_ROOT}/databases/{name}", self.things[f"databases/{name}"])
        if path.endswith(":bulkDeleteDocuments"):
            name = path.removeprefix(f"v1/{_ROOT}/databases/").partition(":")[0]
            self._found(f"databases/{name}")
            only(asked.json(), "collectionIds")
            self.firestore.forget(name, asked.json()["collectionIds"])
            return self._done(f"{_ROOT}/databases/{name}")
        name, group = _split(path, rf"v1/{_ROOT}/databases/([^/]+)(?:/collectionGroups/([\w-]+)/fields/expires)?")
        thing = self._found(f"databases/{name}")
        if group:
            rules = thing.setdefault("rules", {})  # o campo de cada grupo existe sempre, com ou sem a regra
            if asked.method == "PATCH":
                only(asked.json(), "name", "ttlConfig")
                if asked.query.get("updateMask") != "ttlConfig":
                    raise Wrong(400, "INVALID_ARGUMENT", "Unexpected update mask.")
                rules.update({group: "ACTIVE"}) if "ttlConfig" in asked.json() else rules.pop(group, None)
                return self._done(f"{_ROOT}/databases/{name}")
            return {"name": path.removeprefix("v1/"), **({"ttlConfig": {"state": rules[group]}} if group in rules else {})}
        return thing

    # Pub/Sub -----------------------------------------------------------------------------------------------------------------------
    def _pubsub(self, asked: Asked, path: str) -> Any:
        if path in (f"v1/{_ROOT}/topics", f"v1/{_ROOT}/subscriptions"):
            kind = path.rpartition("/")[2]
            return self._all(f"{kind}/", kind)
        key, verb = _split(path, rf"v1/{_ROOT}/((?:topics|subscriptions)/[^/:]+)(?::(\w+))?")
        kind, _, name = key.partition("/")
        if verb in ("getIamPolicy", "setIamPolicy"):
            self._found(key)
            return self._policy(key, verb, asked)
        if verb:
            return super()._pubsub(asked, path)
        if asked.method == "PUT":
            return self._make_topic(name, asked.json()) if kind == "topics" else self._subscribe(name, asked.json(), new=True)
        if asked.method == "PATCH":
            body = asked.json()
            fields = body["updateMask"].split(",")
            only(body["subscription"], "name", *fields)
            held = {**self._found(key), **{field: body["subscription"].get(field) for field in fields}}
            return self._subscribe(name, held, new=False)
        if asked.method == "DELETE":
            self._drop(key)
            (self.topics if kind == "topics" else self.subscriptions).pop(name)
            return {}
        return self._found(key)

    def _make_topic(self, name: str, body: dict[str, Any]) -> Any:
        only(body, "name", "labels", "messageStoragePolicy")
        self._make(f"topics/{name}", {**body, "name": f"{_ROOT}/topics/{name}"})
        self.topics[name] = []
        return self.things[f"topics/{name}"]

    def _subscribe(self, name: str, body: dict[str, Any], *, new: bool) -> Any:
        only(body, "name", "topic", "pushConfig", "ackDeadlineSeconds", "messageRetentionDuration", "labels", "expirationPolicy",
             "deadLetterPolicy", "retryPolicy", "state")
        topic, dead = body["topic"].rpartition("/")[2], body.get("deadLetterPolicy") or {}
        self._found(f"topics/{topic}")
        if dead:
            self._found(f"topics/{dead['deadLetterTopic'].rpartition('/')[2]}")
            if not 5 <= dead["maxDeliveryAttempts"] <= 100:
                raise Wrong(400, "INVALID_ARGUMENT", "maxDeliveryAttempts must be from 5 to 100.")
        self._known(body["pushConfig"]["oidcToken"]["serviceAccountEmail"])
        if not 10 <= body["ackDeadlineSeconds"] <= 600 or int(body["messageRetentionDuration"].rstrip("s")) > 31 * 86400:
            raise Wrong(400, "INVALID_ARGUMENT", "Out of the limits.")
        full = {**body, "name": f"{_ROOT}/subscriptions/{name}", "state": "ACTIVE"}
        if new:
            self._make(f"subscriptions/{name}", full)
        self.things[f"subscriptions/{name}"] = full
        messages = self.subscriptions.get(name, {}).get("messages", [])
        self.subscriptions[name] = {"topic": topic, "messages": messages, "pushConfig": body["pushConfig"], "deadLetterPolicy": dead}
        return full

    # Secret Manager ----------------------------------------------------------------------------------------------------------------
    def _secrets(self, asked: Asked, path: str) -> Any:
        if (asked.method, path) == ("POST", f"v1/{_ROOT}/secrets"):
            name = asked.query["secretId"]
            only(asked.json(), "replication", "labels", "annotations")
            self._make(f"secrets/{name}", {**asked.json(), "name": f"projects/{NUMBER}/secrets/{name}"},
                       f"Secret [projects/{NUMBER}/secrets/{name}] already exists.")
            self.secrets[name] = []
            return self.things[f"secrets/{name}"]
        if path == f"v1/{_ROOT}/secrets":
            return self._all("secrets/", "secrets")
        plain = re.fullmatch(rf"v1/projects/(?:{PROJECT}|{NUMBER})/(secrets/[^/:]+)(?::(getIamPolicy|setIamPolicy))?", path)
        if not plain:
            return super()._secrets(asked, path)
        key, verb = plain[1], plain[2]
        if key not in self.things:
            raise Wrong(404, "NOT_FOUND", f"Secret [projects/{NUMBER}/{key}] not found.")
        if verb:
            return self._policy(key, verb, asked)
        if asked.method == "DELETE":
            self._drop(key)
            del self.secrets[key.partition("/")[2]]
            return {}
        return self.things[key]

    # Cloud Run ---------------------------------------------------------------------------------------------------------------------
    def _run(self, asked: Asked, path: str) -> Any:
        """A versão 2: é nela que o Racky pergunta."""
        every = re.fullmatch(rf"v2/{_ROOT}/locations/{REGION}/(services|jobs)", path)
        if every:
            found = [self._shown_v2(key) for key in self.things if key.startswith(f"{every[1]}/")]
            return {every[1]: found} if found else {}
        plain = re.fullmatch(rf"v2/{_ROOT}/locations/{REGION}/((?:services|jobs)/[^/:]+)(?::(getIamPolicy))?", path)
        if not plain:
            return super()._run(asked, path)
        self._found(plain[1])
        return self._policy(plain[1], plain[2], asked) if plain[2] else self._shown_v2(plain[1])

    def _shown_v2(self, key: str) -> Any:
        thing = self.things[key]
        state = {None: "CONDITION_RECONCILING", "": "CONDITION_SUCCEEDED"}.get(thing["revision"].get("trouble"), "CONDITION_FAILED")
        return {"name": f"{_ROOT}/locations/{REGION}/{key}", "labels": thing["metadata"].get("labels", {}),
                "terminalCondition": {"type": "Ready", "state": state},
                **({"latestReadyRevision": thing["ready"]["name"]} if thing["ready"] else {})}

    def _run_v1(self, asked: Asked, path: str) -> Any:
        """A versão 1: é a do `gcloud run ... replace`."""
        if path == f"v1/{_ROOT}/locations":
            return self._places()
        if path == f"v1/{_ROOT}/locations/-/services":
            return self._every("services/")
        policy = re.fullmatch(rf"v1/{_ROOT}/locations/{REGION}/((?:services|jobs)/[^/:]+):(\w+)", path)
        if policy:
            self._found(policy[1])
            return self._policy(policy[1], policy[2], asked)
        kind, name = _split(path, rf"apis/(?:serving\.knative\.dev|run\.googleapis\.com)/v1/namespaces/{PROJECT}/(\w+)(?:/([^/]+))?")
        if kind not in ("services", "jobs"):
            return {"items": []}
        if asked.method == "GET":
            return self._shown(kind, self._found(f"{kind}/{name}")) if name else self._every(f"{kind}/")
        if asked.method == "DELETE":
            self._drop(f"{kind}/{name}")
            if kind == "jobs":
                del self.jobs[name]
            return {"kind": "Status", "status": "Success"}
        return self._shown(kind, self._replace(kind, asked.json(), new=asked.method == "POST"))

    def _every(self, kind: str) -> Any:
        return {"items": [self._shown(kind[:-1], thing) for key, thing in self.things.items() if key.startswith(kind)]}

    def _replace(self, kind: str, body: dict[str, Any], *, new: bool) -> dict[str, Any]:
        only(body, "apiVersion", "kind", "metadata", "spec", "status")
        name, key = body["metadata"]["name"], f"{kind}/{body['metadata']['name']}"
        task = body["spec"]["template"]["spec"]
        task = task["template"]["spec"] if kind == "jobs" else task
        self._known(task["serviceAccountName"])
        if len(json.dumps(task["containers"][0]["env"])) > 32_768:
            raise Wrong(400, "INVALID_ARGUMENT", "The environment is larger than 32 KiB.")
        old = self.things.get(key, {})
        thing = {"metadata": {**body["metadata"], "generation": old.get("metadata", {}).get("generation", 0) + 1}, "spec": body["spec"],
                 "ready": old.get("ready"), "revision": old.get("revision", {}),
                 **({"url": f"https://{name}-{NUMBER}.{REGION}.run.app"} if kind == "services" else {})}
        if new:
            self._make(key, thing)
            self.jobs.update({name: {}} if kind == "jobs" else {})
        self.things[key] = thing
        if old.get("spec") != body["spec"]:  # igual à anterior não vira revisão nova
            thing["revision"] = {"name": f"{name}-{thing['metadata']['generation']:05d}-abc", "spec": task, "trouble": None}
            if kind == "jobs":
                thing["revision"]["trouble"] = ""
            else:
                self.containers.start(key, thing["revision"])
        return thing

    def _shown(self, kind: str, thing: dict[str, Any]) -> dict[str, Any]:
        """Uma coisa do Cloud Run como a versão 1 mostra. Só passa a valer a revisão que subiu."""
        revision, name = thing["revision"], thing["metadata"]["name"]
        if revision["trouble"] == "":
            thing["ready"] = revision
        said = {None: ("Unknown", "Deploying"), "": ("True", "")}.get(revision["trouble"], ("False", (
            f"Revision '{revision['name']}' is not ready and cannot serve traffic. The user-provided container failed to start and listen on "
            "the port defined provided by the PORT=8080 environment variable within the allocated timeout.")))
        kinds = ("Ready", "ConfigurationsReady", "RoutesReady") if kind == "services" else ("Ready",)
        ready = [{"type": one, "status": said[0], **({"message": said[1]} if said[1] else {})} for one in kinds]
        status = {"observedGeneration": thing["metadata"]["generation"], "conditions": ready}
        if kind == "services":
            status |= {"url": thing["url"], "latestCreatedRevisionName": revision["name"],
                       "latestReadyRevisionName": (thing["ready"] or {}).get("name", "")}
        api = "serving.knative.dev/v1" if kind == "services" else "run.googleapis.com/v1"
        return {"apiVersion": api, "kind": "Service" if kind == "services" else "Job", "spec": thing["spec"], "status": status,
                "metadata": {**thing["metadata"], "namespace": NUMBER, "selfLink": f"/{name}", "resourceVersion": self._tag()}}

    # Cloud Scheduler e Artifact Registry -------------------------------------------------------------------------------------------
    def _scheduler(self, asked: Asked, path: str) -> Any:
        if path == f"v1/{_ROOT}/locations":
            return self._places()
        if (asked.method, path) == ("GET", f"v1/{_ROOT}/locations/{REGION}/jobs"):
            return self._all("clocks/", "jobs")
        name, _ = _split(path, rf"v1/{_ROOT}/locations/{REGION}/jobs(?:/([^/:]+))?()")
        key = f"clocks/{name}"
        if asked.method in ("POST", "PATCH"):
            body = asked.json()
            only(body, "name", "description", "schedule", "timeZone", "httpTarget", "attemptDeadline", "retryConfig")
            key = f"clocks/{body['name'].rpartition('/')[2]}"
            self._known(body["httpTarget"]["oidcToken"]["serviceAccountEmail"])
            if len(body["description"]) > 500 or not 15 <= int(body["attemptDeadline"].rstrip("s")) <= 1800:
                raise Wrong(400, "INVALID_ARGUMENT", "Out of the limits.")
            if asked.method == "POST":
                self._make(key, body, f"Job {body['name']} already exists.")
            self.things[key] = {**self._found(key), **body, "state": "ENABLED", "next": self.now() + 60}
        if asked.method == "DELETE":
            self._drop(key)
            return {}
        return self._found(key)

    def _artifacts(self, asked: Asked, path: str) -> Any:
        root = f"{_ROOT}/locations/{REGION}"
        if (asked.method, path) == ("POST", f"v1/{root}/repositories"):
            name = asked.query["repositoryId"]
            only(asked.json(), "name", "format", "mode", "remoteRepositoryConfig", "labels", "description")
            self._make(f"repositories/{name}", {**asked.json(), "name": f"{root}/repositories/{name}"}, "the repository already exists")
            return self._done(root)
        if path == f"v1/{root}/repositories":
            return self._all("repositories/", "repositories")
        key, _ = _split(path, rf"v1/{root}/(repositories/[^/:]+)()")
        if asked.method == "DELETE":
            self._drop(key)
            return self._done(root)
        return self._found(key)

    # O que só se lê, e a cobrança --------------------------------------------------------------------------------------------------
    def _places(self) -> Any:
        return {"locations": [{"name": f"{_ROOT}/locations/{one}", "locationId": one} for one in self.regions]}

    def _logs(self, asked: Asked, path: str) -> Any:
        body = asked.json()
        only(body, "resourceNames", "filter", "orderBy", "pageSize")
        services = re.search(r'\(resource\.type="cloud_run_revision" AND resource\.labels\.service_name=\(([^)]+)\)\)', body["filter"])
        jobs = re.search(r'\(resource\.type="cloud_run_job" AND resource\.labels\.job_name=\(([^)]+)\)\)', body["filter"])
        since = re.search(r'^timestamp>="([^"]+)" AND severity>=ERROR AND ', body["filter"])
        text = body["filter"].endswith(' AND (NOT log_id("run.googleapis.com/requests") OR textPayload:*)')
        if (body["resourceNames"], body["orderBy"]) != ([_ROOT], "timestamp desc") or not (services and since and text):
            raise Wrong(400, "INVALID_ARGUMENT", f"Unparseable filter: {body['filter']}")
        names = {json.loads(one) for found in (services, jobs) if found for one in found[1].split(" OR ")}
        began = stamp(dt.datetime.fromisoformat(since[1]).timestamp())
        found = [one for one in self.logs if one["timestamp"] >= began and one["severity"] in ("ERROR", "CRITICAL")
                 and (not one["request"] or one.get("textPayload"))
                 and (one["resource"]["labels"].get("service_name") or one["resource"]["labels"].get("job_name")) in names]
        return {"entries": sorted(found, key=lambda one: one["timestamp"], reverse=True)[:body["pageSize"]]} if found else {}

    def _sql(self, asked: Asked, path: str) -> Any:
        return {"items": self.databases}

    def _bigquery(self, asked: Asked, path: str) -> Any:
        return {"datasets": self.datasets}

    def _billing(self, asked: Asked, path: str) -> Any:
        project = re.fullmatch(r"v1/projects/([^/]+)/billingInfo", path)
        if project:
            paid = self.projects[project[1]]["billing"]
            return {"name": path.removeprefix("v1/"), "billingAccountName": paid, "billingEnabled": bool(paid)}
        raise Wrong(404, "NOT_FOUND", path)


def _split(path: str, pattern: str) -> tuple[Any, Any]:
    found = re.fullmatch(pattern, path)
    if not found:
        raise Wrong(404, "NOT_FOUND", f"no such path {path}")
    return found[1], found[2]


def _bare(project: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in project.items() if name not in ("billing", "can")}


def _holds(when: str, full: str) -> bool:
    """As condições que o Racky usa, em CEL."""
    if " && " in when or " || " in when:
        parts = [_holds(one, full) for one in re.split(r" (?:&&|\|\|) ", when)]
        return all(parts) if " && " in when else any(parts)
    if not when:
        return True
    found = re.fullmatch(r'(!?)resource\.name(?:=="([^"]+)"|\.startsWith\("([^"]+)"\))', when)
    if not found:
        raise AssertionError(f"this fake does not know the condition {when}")
    held = full == found[2] if found[2] else full.startswith(found[3])
    return held != bool(found[1])
