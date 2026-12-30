"""O `gcloud` e o `uv` de mentira, dentro do próprio teste: leem a linha de comando e fazem na conta de mentira os pedidos que os de verdade
fariam. Opção que eles não conhecem é erro. Que os pedidos são os mesmos, quem prova é `tests/live/test_gcp_gcloud.py`."""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.fakes.gcp.cloud import LOGIN, PERSON, Cloud
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION
from tests.fakes.gcp.wire import Asked

RUN = subprocess.run  # o de verdade: durante um teste, quem atende por ele é o `Gcloud`
_ROOT = f"projects/{PROJECT}"
_WHO = "This command is authenticated as {} which is the active account specified by the [core/account] property."


class Failed(Exception):
    """O que ele escreve antes de sair com 1."""


class Gcloud:
    """Entra no lugar de `subprocess.run`. `trouble[começo do comando]`: os erros das próximas vezes, sem fazer nada; um texto vazio deixa
    passar. `lost`: os começos de comando que ele faz e depois diz que não deu. `program`: um `gcloud` de verdade para rodar no lugar dele."""

    def __init__(self, cloud: Cloud):
        self.cloud = cloud
        self.person = PERSON  # o login ativo; vazio quando não há
        self.ran: list[list[str]] = []
        self.trouble: dict[str, list[str]] = {}
        self.lost: list[str] = []
        self.program = ""
        # O que o `uv` traz: um pacote com uma parte compilada para cada Python, e o programa dele, que guarda o caminho do Python daqui.
        self.wheels: dict[str, bytes] = {"tiny/__init__.py": b"x = 1\n", "tiny/fast.cpython-{}.so": b"", "tiny-1.0.dist-info/METADATA": b"",
                                         "bin/tiny": b"#!/Users/ana/python\n"}

    def __call__(self, argv: list[str], *, input: str, capture_output: bool, text: bool, timeout: float,
                 env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        self.ran.append(argv)
        if self.program and argv[0] == "gcloud":
            return RUN([self.program, *argv[1:]], input=input, capture_output=capture_output, text=text, timeout=timeout, env=env)
        line = " ".join(argv[1:])
        try:
            for start, answers in self.trouble.items():
                if line.startswith(start) and answers and (said := answers.pop(0)):
                    raise Failed(said)
            said = self._uv(argv[1:]) if argv[0] == "uv" else self._run(argv[1:], input)
            for start in [start for start in self.lost if line.startswith(start)]:
                self.lost.remove(start)
                raise Failed("ERROR: (gcloud) UNAVAILABLE: The service is currently unavailable.")
            return subprocess.CompletedProcess(argv, 0, said, "")
        except Failed as error:
            return subprocess.CompletedProcess(argv, 1, "", str(error))

    def changes(self) -> list[str]:
        """Os comandos que mudam a conta, sem as opções que todos têm."""
        return [" ".join(argv[1:]) for argv in self.ran if argv[0] == "gcloud" and argv[1] != "auth"]

    def _uv(self, argv: list[str]) -> str:
        options = dict(zip(argv[2::1], argv[3::1], strict=False))
        if argv[:2] != ["pip", "install"] or options["--only-binary"] != ":all:":
            raise Failed(f"error: unexpected argument {argv}")
        for name, data in self.wheels.items():
            path = Path(options["--target"], name.format(options["--python-version"].replace(".", "")))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return ""

    def _run(self, argv: list[str], stdin: str) -> str:
        words, options = _split(argv)
        if words[0] == "auth":
            return self._auth(words, options)
        if not self.person:
            raise Failed("ERROR: (gcloud) You do not currently have an active account selected.\nPlease run:\n\n  $ gcloud auth login\n")
        if options.pop("quiet", None) is None or options.pop("account", "") != PERSON or not options.get("project"):
            raise Failed(f"ERROR: this command does not say who and where: {argv}")
        project = options.pop("project")
        if project != (NUMBER if words[0] == "workload-identity" else PROJECT):
            raise Failed(f"ERROR: another project: {project}")
        do = next((name for size in (4, 3, 2) if (name := " ".join(words[:size])) in self._commands()), None)
        if do is None:
            raise Failed(f"ERROR: (gcloud) Invalid choice: '{' '.join(words)}'.")
        try:
            self._commands()[do](words[len(do.split()):], options, stdin)
        except _Refused as error:
            raise Failed(f"ERROR: (gcloud.{'.'.join(do.split())}) {error}") from None
        if options:
            raise Failed(f"ERROR: (gcloud.{'.'.join(do.split())}) unrecognized arguments: {' '.join(options)}")
        return ""

    def _auth(self, words: list[str], options: dict[str, str]) -> str:
        if words[1] == "list":
            return f"{self.person}\n"
        if not self.person or words[2:] != [self.person]:
            raise Failed("ERROR: (gcloud.auth.print-access-token) You do not currently have an active account selected.\n"
                         "Please run:\n\n  $ gcloud auth login\n\nto obtain new credentials.")
        return f"{LOGIN}\n"

    # Cada comando ------------------------------------------------------------------------------------------------------------------
    def _commands(self) -> dict[str, Callable[[list[str], dict[str, str], str], None]]:
        made: dict[str, Any] = {
            "services enable": self._enable, "workload-identity service-agents generate": self._agent,
            "iam service-accounts create": self._account, "iam roles create": self._role,
            "iam roles undelete": lambda words, _, __: self._ask("POST", f"iam/v1/{_ROOT}/roles/{words[0]}:undelete", {}),
            "storage buckets create": self._bucket, "storage buckets update": self._rules,
            "storage rm": self._remove, "firestore databases create": self._database, "firestore fields ttls update": self._expiry,
            "firestore bulk-delete": lambda _, options, __: self._ask(
                "POST", f"firestore/v1/{_ROOT}/databases/{options.pop('database')}:bulkDeleteDocuments",
                {"collectionIds": options.pop("collection-ids").split(",")}),
            "secrets create": self._secret, "artifacts repositories create": self._repository, "pubsub topics create": self._topic,
            "pubsub subscriptions create": self._subscribe, "pubsub subscriptions update": self._subscribe,
            "run services replace": lambda *given: self._replace("services", *given),
            "run jobs replace": lambda *given: self._replace("jobs", *given),
            "scheduler jobs create http": lambda *given: self._clock("POST", *given),
            "scheduler jobs update http": lambda *given: self._clock("PATCH", *given),
        }
        for group, place in _PLACES.items():
            made[f"{group} delete"] = lambda words, options, _, place=place: self._delete(place, words[0], options)
            for verb in ("add", "remove"):
                made[f"{group} {verb}-iam-policy-binding"] = \
                    lambda words, options, _, place=place, verb=verb: self._bind(place, words[0], options, verb == "add")
        return made

    def _enable(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        if len(words) == 1:
            self._ask("POST", f"apis/v1/{_ROOT}/services/{words[0]}:enable", {})
        else:
            self._ask("POST", f"apis/v1/{_ROOT}/services:batchEnable", {"serviceIds": words})

    def _agent(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        where = f"projects/{NUMBER}/locations/{options.pop('location')}/serviceProducers/{options.pop('service')}"
        self._ask("POST", f"agents/v1/{where}:generateServiceAgents", {})

    def _account(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        body = {"accountId": words[0], "serviceAccount": {"description": options.pop("description")}}
        self._ask("POST", f"iam/v1/{_ROOT}/serviceAccounts", body)

    def _role(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        role = {"title": options.pop("title"), "description": options.pop("description"), "stage": options.pop("stage"),
                "includedPermissions": options.pop("permissions").split(",")}
        self._ask("POST", f"iam/v1/{_ROOT}/roles", {"roleId": words[0], "role": role})

    def _bucket(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        if options.pop("lifecycle-file") != "/dev/stdin" or options.pop("public-access-prevention") or \
                options.pop("uniform-bucket-level-access"):
            raise Failed("ERROR: unexpected bucket options")
        access = {"publicAccessPrevention": "enforced", "uniformBucketLevelAccess": {"enabled": True}}
        body = {"name": words[0].removeprefix("gs://"), "location": options.pop("location"), "labels": _pairs(options.pop("labels")),
                "lifecycle": json.loads(stdin), "iamConfiguration": access,
                "softDeletePolicy": {"retentionDurationSeconds": options.pop("soft-delete-duration")}}
        self._ask("POST", "storage/storage/v1/b", body, project=PROJECT)

    def _rules(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        path = f"storage/storage/v1/b/{words[0].removeprefix('gs://')}"
        held = self._ask("GET", path)
        if options.pop("lifecycle-file") != "/dev/stdin":
            raise Failed("ERROR: unexpected bucket options")
        labels = {**held["labels"], **_pairs(options.pop("update-labels"))}
        self._ask("PATCH", path, {**held, "labels": labels, "lifecycle": json.loads(stdin)})

    def _remove(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        """`storage rm --recursive` num bucket: os arquivos e depois ele."""
        bucket = words[0].removeprefix("gs://")
        if options.pop("recursive") or "/" in bucket:
            raise Failed("ERROR: unexpected storage options")
        if bucket not in self.cloud.objects:
            raise Failed(f"ERROR: (gcloud.storage.rm) The following URLs matched no objects or files:\n-{words[0]}")
        for name in list(self.cloud.objects[bucket]):
            self._ask("DELETE", f"storage/storage/v1/b/{bucket}/o/{urllib.parse.quote(name, safe='')}")
        self._ask("DELETE", f"storage/storage/v1/b/{bucket}")

    def _database(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        body = {"type": options.pop("type").upper().replace("-", "_"),
                "databaseEdition": options.pop("edition").upper(), "locationId": options.pop("location"), "cmekConfig": {},
                "deleteProtectionState": "DELETE_PROTECTION_DISABLED", "concurrencyMode": "CONCURRENCY_MODE_UNSPECIFIED",
                "firestoreDataAccessMode": "DATA_ACCESS_MODE_UNSPECIFIED", "mongodbCompatibleDataAccessMode": "DATA_ACCESS_MODE_UNSPECIFIED",
                "pointInTimeRecoveryEnablement": "POINT_IN_TIME_RECOVERY_ENABLEMENT_UNSPECIFIED",
                "realtimeUpdatesMode": "REALTIME_UPDATES_MODE_UNSPECIFIED"}
        self._ask("POST", f"firestore/v1/{_ROOT}/databases", body, databaseId=options.pop("database"))

    def _expiry(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        if options.pop("async") or ("enable-ttl" in options) == ("disable-ttl" in options):
            raise Failed("ERROR: unexpected ttl options")
        config = {"ttlConfig": {}} if "enable-ttl" in options else {}
        options.pop("enable-ttl" if config else "disable-ttl")
        name = f"{_ROOT}/databases/{options.pop('database')}/collectionGroups/{options.pop('collection-group')}/fields/{words[0]}"
        self._ask("PATCH", f"firestore/v1/{name}", {"name": name, **config}, updateMask="ttlConfig")

    def _secret(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        if options.pop("replication-policy") != "user-managed":
            raise Failed("ERROR: unexpected replication")
        body = {"labels": _pairs(options.pop("labels")), "replication": {"userManaged": {"replicas": [{"location": options.pop("locations")}]}}}
        self._ask("POST", f"secrets/v1/{_ROOT}/secrets", {**body, "annotations": {}}, secretId=words[0])

    def _repository(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        root = f"{_ROOT}/locations/{options.pop('location')}/repositories"
        remote = {"commonRepository": {"uri": options.pop("remote-docker-repo")}, "enableIngestionAttestation": False}
        body = {"name": f"{root}/{words[0]}", "format": options.pop("repository-format").upper(), "labels": _pairs(options.pop("labels")),
                "mode": options.pop("mode").upper().replace("-", "_"), "remoteRepositoryConfig": remote}
        self._ask("POST", f"artifacts/v1/{root}", body, repositoryId=words[0])

    def _topic(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        name = f"{_ROOT}/topics/{words[0]}"
        body = {"name": name, "labels": _pairs(options.pop("labels")),
                "messageStoragePolicy": {"allowedPersistenceRegions": [options.pop("message-storage-policy-allowed-regions")]}}
        self._tell(words[0], "topic", "PUT", f"pubsub/v1/{name}", body)

    def _subscribe(self, words: list[str], options: dict[str, str], stdin: str) -> None:
        name = f"{_ROOT}/subscriptions/{words[0]}"
        token = {"serviceAccountEmail": options.pop("push-auth-service-account"), "audience": options.pop("push-auth-token-audience")}
        body: dict[str, Any] = {
            "ackDeadlineSeconds": int(options.pop("ack-deadline")), "pushConfig": {"pushEndpoint": options.pop("push-endpoint"), "oidcToken": token},
            "messageRetentionDuration": f"{int(options.pop('message-retention-duration').rstrip('d')) * 86400}s", "expirationPolicy": {},
            "retryPolicy": {"minimumBackoff": options.pop("min-retry-delay"), "maximumBackoff": options.pop("max-retry-delay")}}
        if options.pop("expiration-period") != "never":
            raise Failed("ERROR: unexpected expiration")
        if "dead-letter-topic" in options:
            body["deadLetterPolicy"] = {"deadLetterTopic": f"{_ROOT}/topics/{options.pop('dead-letter-topic')}",
                                        "maxDeliveryAttempts": int(options.pop("max-delivery-attempts"))}
        if "update-labels" in options:
            held = self._ask("GET", f"pubsub/v1/{name}")
            body["labels"] = {**held["labels"], **_pairs(options.pop("update-labels"))}
            self._ask("PATCH", f"pubsub/v1/{name}", {"subscription": {"name": name, **body}, "updateMask": ",".join(body)})
        else:
            full = {**body, "name": name, "topic": f"{_ROOT}/topics/{options.pop('topic')}", "labels": _pairs(options.pop("labels"))}
            self._tell(words[0], "subscription", "PUT", f"pubsub/v1/{name}", full)

    def _tell(self, name: str, kind: str, method: str, path: str, body: Any) -> None:
        """O Pub/Sub escreve dois erros, e só o primeiro diz o motivo."""
        try:
            self._ask(method, path, body)
        except _Refused as error:
            raise Failed(f"ERROR: Failed to create {kind} [{path.partition('/v1/')[2]}]: {error.said}.\n"
                         f"ERROR: (gcloud.pubsub.{kind}s.create) Failed to create the following: [{name}].") from None

    def _replace(self, kind: str, words: list[str], options: dict[str, str], stdin: str) -> None:
        if words != ["-"] or options.pop("region") != REGION:
            raise Failed("ERROR: unexpected file or region")
        body = json.loads(stdin)
        body["metadata"]["namespace"] = PROJECT
        if kind == "jobs":  # neles ele assina
            for one in (body["metadata"], body["spec"]["template"]["metadata"]):
                one["annotations"] = {"run.googleapis.com/client-name": "gcloud", "run.googleapis.com/client-version": "593.0.0"}
            task = body["spec"]["template"]["spec"]["template"]["spec"]
            task["timeoutSeconds"] = str(task["timeoutSeconds"])
        group = "serving.knative.dev" if kind == "services" else "run.googleapis.com"
        path = f"run_v1/apis/{group}/v1/namespaces/{PROJECT}/{kind}"
        name = body["metadata"]["name"]
        try:
            self._ask("GET", f"{path}/{name}")
        except _Refused as error:
            if error.status != 404:
                raise
            said = self._ask("POST", path, body)
        else:
            said = self._ask("PUT", f"{path}/{name}", body)
        while (ready := said["status"]["conditions"][0])["status"] == "Unknown":
            time.sleep(0.05)
            said = self._ask("GET", f"{path}/{name}")
        if ready["status"] == "False":
            raise Failed(f"Applying new configuration to Cloud Run service [{name}]\nDeployment failed\n"
                         f"ERROR: (gcloud.run.services.replace) {ready['message']} \n\nLogs URL: https://console.cloud.google.com/logs")

    def _clock(self, method: str, words: list[str], options: dict[str, str], stdin: str) -> None:
        root = f"{_ROOT}/locations/{options.pop('location')}/jobs"
        token = {"serviceAccountEmail": options.pop("oidc-service-account-email"), "audience": options.pop("oidc-token-audience")}
        body = {"name": f"{root}/{words[0]}", "schedule": options.pop("schedule"), "timeZone": options.pop("time-zone"),
                "description": options.pop("description"), "attemptDeadline": options.pop("attempt-deadline"),
                "httpTarget": {"uri": options.pop("uri"), "httpMethod": options.pop("http-method").upper(), "oidcToken": token},
                "retryConfig": {"retryCount": int(options.pop("max-retry-attempts")), "maxBackoffDuration": "3600s", "maxDoublings": 5,
                                "minBackoffDuration": "5s"}}
        self._ask(method, f"scheduler/v1/{root}" + (f"/{words[0]}" if method == "PATCH" else ""), body)

    def _delete(self, place: str, name: str, options: dict[str, str]) -> None:
        try:
            self._ask("DELETE", _where(place, name, options, bare=True))
        except _Refused as error:
            if error.status != 404 or not place.startswith("run_v1"):
                raise
            kind = place.rpartition("/")[2]
            raise Failed(f"ERROR: (gcloud.run.{kind}.delete) {kind[:-1].title()} [{name}] could not be found.") from None

    def _bind(self, place: str, name: str, options: dict[str, str], add: bool) -> None:
        """Lê a política, muda e grava com a marca da leitura: é assim que o de verdade faz."""
        path, group = _where(place, name, options), place.partition("/")[0]
        role, member = options.pop("role"), options.pop("member")
        said = options.pop("condition", "")
        when = re.fullmatch(r"expression=(.*),title=(\w+)", said)
        condition = {"expression": when[1], "title": when[2]} if when else None
        if group == "storage":
            policy = self._ask("GET", f"{path}/iam", optionsRequestedPolicyVersion="3")
        else:
            body = {"options": {"requestedPolicyVersion": 3}} if group == "projects" else None
            policy = self._ask("POST" if group in ("projects", "iam") else "GET", f"{path}:getIamPolicy", body,
                               **{"options.requestedPolicyVersion": "3"})
        bindings = policy.setdefault("bindings", [])
        if not condition and said != "None" and any("condition" in one for one in bindings):
            raise Failed("ERROR: Adding a binding without specifying a condition to a policy containing conditions is prohibited in "
                         "non-interactive mode. Run the command again with `--condition=None`")
        same = [one for one in bindings if one["role"] == role and one.get("condition") == condition]
        if add:
            if not same:
                same = [{"role": role, "members": [], **({"condition": condition} if condition else {})}]
                bindings += same
            same[0]["members"] += [member] if member not in same[0]["members"] else []
        elif not same or member not in same[0]["members"]:
            raise Failed(f"ERROR: Policy bindings with the specified principal, role, and condition not found! {member}")
        else:
            same[0]["members"].remove(member)
            policy["bindings"] = [one for one in bindings if one["members"]]
        if condition or group != "pubsub":
            policy["version"] = 3
        if group == "storage":
            self._ask("PUT", f"{path}/iam", policy)
        else:
            self._ask("POST", f"{path}:setIamPolicy", {"policy": policy})

    def _ask(self, method: str, path: str, body: Any = None, **query: str) -> Any:
        headers = {"authorization": f"Bearer {LOGIN}", "user-agent": "google-cloud-sdk gcloud/593.0.0", "content-type": "application/json"}
        pairs = tuple(query.items())
        said = self.cloud.reply(Asked(method, f"/{path}", dict(pairs), headers, b"" if body is None else json.dumps(body).encode(), pairs))[1]
        answer = json.loads(said.body) if said.body else {}
        if said.status >= 400:
            raise _Refused(said.status, answer["error"])
        return answer


_PLACES = {  # onde fica cada tipo, para apagar e para dar permissão
    "iam service-accounts": f"iam/v1/{_ROOT}/serviceAccounts", "storage buckets": "storage/storage/v1/b",
    "pubsub topics": f"pubsub/v1/{_ROOT}/topics", "pubsub subscriptions": f"pubsub/v1/{_ROOT}/subscriptions",
    "secrets": f"secrets/v1/{_ROOT}/secrets", "artifacts repositories": f"artifacts/v1/{_ROOT}/locations/{{location}}/repositories",
    "run services": f"run_v1/v1/{_ROOT}/locations/{{region}}/services", "run jobs": f"run_v1/v1/{_ROOT}/locations/{{region}}/jobs",
    "scheduler jobs": f"scheduler/v1/{_ROOT}/locations/{{location}}/jobs", "projects": "projects/v1/projects",
}


class _Refused(Exception):
    def __init__(self, status: int, error: dict[str, Any]):
        self.status, self.said = status, error["message"]
        who = f" {_WHO.format(PERSON)}" if status in (401, 403, 404) else ""
        super().__init__(f"HTTPError {status}: {self.said}{who}" if error["status"].isdigit() else f"{error['status']}: {self.said}{who}")


def _where(place: str, name: str, options: dict[str, str], bare: bool = False) -> str:
    if "{" in place:
        flag = "region" if "{region}" in place else "location"
        place = place.replace(f"{{{flag}}}", options.pop(flag))
    if bare and place.startswith("run_v1"):  # apagar é na outra porta
        kind = place.rpartition("/")[2]
        group = "serving.knative.dev" if kind == "services" else "run.googleapis.com"
        place = f"run_v1/apis/{group}/v1/namespaces/{PROJECT}/{kind}"
    return f"{place}/{name.removeprefix('gs://')}"


def _split(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    words = [one for one in argv if not one.startswith("--")]
    options = dict(one[2:].partition("=")[::2] for one in argv if one.startswith("--"))
    return words, options


def _pairs(text: str) -> dict[str, str]:
    return dict(one.split("=", 1) for one in text.split(","))

