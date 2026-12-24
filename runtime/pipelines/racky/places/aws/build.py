"""Cria ou atualiza o que a pessoa aprovou. Todo passo pode repetir: quem para no meio diz o que ficou, e um plano novo continua dali."""

from __future__ import annotations

import contextlib
import json
import math
import re
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from racky.http import Client
from racky.model import Pipeline
from racky.places import package
from racky.places.aws import ports
from racky.places.aws.cloudformation import EVERY, Live, Stacks
from racky.places.aws.session import Session, sentence
from racky.places.aws.template import many
from racky.places.base import Command, CommandFailed, Deployment, NotApproved, Plan, Say
from racky.ports import PlaceError, Unavailable

PATIENCE = 120  # segundos: uma permissão nova demora um pouco para valer em toda a AWS
_BIG = 250      # MB: o máximo de uma função, com os pacotes, depois de aberto
_WHEELS = ["--only-binary", ":all:", "--python-platform", "aarch64-manylinux_2_34", "--python-version", "3.12"]  # o sistema da função
_SOON = re.compile(r"not authorized|AccessDenied")
T = TypeVar("T")


class Unfinished(PlaceError):
    """Parou no meio. `deployment` é o que já existe: com ele dá para planejar de novo e continuar, ou apagar. O motivo: `__cause__`."""

    def __init__(self, message: str, deployment: Deployment):
        super().__init__(message)
        self.deployment = deployment


class Build:
    def __init__(self, session: Session, pipeline: Pipeline, plan: Plan, by: str, secrets: Mapping[str, Mapping[str, Any]], say: Say):
        self._session, self._plan, self._by, self._secrets, self._say = session, plan, by, secrets, say
        self._content = package.files(pipeline, "aws")
        if plan.does != "create" or package.version(self._content) != plan.version:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        self._cli, self._access = session.cli(plan.account, plan.region), session.access(plan.account, plan.region)
        self._stacks = Stacks(self._cli, session.now, session.sleep)
        self._data, self._app = f"racky-{plan.pipeline}-data", f"racky-{plan.pipeline}-app"
        self._names: dict[str, str] = {}
        self._version = ""  # a que está no ar

    def run(self) -> Deployment:
        plan = self._plan
        self._session.owner(plan.account)
        before = self._stacks.look(self._app)
        if before:  # se a troca falhar, é este que continua no ar
            self._know(before)
            self._version = before.version
        # Primeiro o que não toca na conta: um pacote que não existe para a AWS para aqui, sem deixar nada para trás.
        code = self._code() if self._version != plan.version else {}
        try:
            self._know(self._apply(self._data))
            self._upload(code)
            self._save_secrets()
            self._know(self._apply(self._app))
            self._version = plan.version
            self._drop_secrets()
            self._write_down()
            self._check()
        except PlaceError as error:
            raise Unfinished(self._left(error, before), self._made()) from error
        return self._made()

    # Os passos -------------------------------------------------------------------------------------------------------------------
    def _code(self) -> dict[str, bytes]:
        """O pacote puro, que serve para voltar a esta versão, e o mesmo com os pacotes de requirements.txt, que é o que a AWS abre."""
        site = self._packages(self._content.get("pipeline/requirements.txt", b""))
        whole = self._content | site
        size = _megabytes(sum(map(len, whole.values())))
        if size > _BIG:
            raise PlaceError(f"The code and its packages take {size} MB, and AWS takes {_BIG}. Use fewer packages in requirements.txt.")
        plain = package.pack(self._content)
        return {f"code/{self._plan.version}.zip": plain, f"code/{self._plan.version}-aws.zip": package.pack(whole) if site else plain}

    def _packages(self, wanted: bytes) -> dict[str, bytes]:
        if not wanted.strip():
            return {}
        self._say("Getting the packages of requirements.txt")
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            site, file = Path(folder, "site"), Path(folder, "requirements.txt")
            file.write_bytes(wanted)
            uv = Command("uv", ran=self._session.aws.ran)
            try:
                uv.run("pip", "install", "--quiet", *_WHEELS, "--target", str(site), "--requirement", str(file), timeout=600)
            except CommandFailed as error:
                said = " ".join(error.said.split())[:400]
                raise PlaceError(f"A package of requirements.txt has no version ready for AWS. {said}") from error
            return {f"site/{path.relative_to(site).as_posix()}": path.read_bytes() for path in sorted(site.rglob("*"))
                    if path.is_file() and "__pycache__" not in path.parts and path.name != ".lock"}

    def _apply(self, name: str) -> Live:
        return self._stacks.apply(name, self._plan.files[f"{name}.json"], self._plan.version, ports.labels(self._plan.pipeline), self._say)

    def _know(self, live: Live) -> None:
        """Guarda os nomes que a AWS deu. A pilha dos dados não tem saída: os nomes dela estão no próprio molde."""
        if live.name == self._data:
            self._names |= {"bucket": live.resources["Files"]["Properties"]["BucketName"],
                            "table": live.resources["State"]["Properties"]["TableName"]}
        else:
            self._names = {name.lower(): value for name, value in live.outputs.items()}

    def _upload(self, code: Mapping[str, bytes]) -> None:
        files = ports.S3Files(self._access, self._names["bucket"])
        new = {key: data for key, data in code.items() if not files.list(key, limit=1)}
        if new:
            self._say(f"Saving the code, {_megabytes(max(map(len, new.values())))} MB")
        for key, data in new.items():
            with tempfile.NamedTemporaryFile(prefix="racky-", suffix=".zip") as file:
                file.write(data)
                file.flush()
                self._cli.ask("s3api", "put-object", "--bucket", self._names["bucket"], "--key", key, "--body", file.name, "--content-type",
                              "application/zip", "--expected-bucket-owner", self._plan.account.id, changes=True, timeout=1800)

    def _save_secrets(self) -> None:
        """Por HTTPS, sem passar por argumento nem arquivo. O pipeline troca o token sozinho: criar de novo não pode pôr o antigo, que
        ficou no Mac, por cima do dele."""
        vault, listed = ports.SsmSecrets(self._access, self._plan.pipeline), {item.name for item in self._plan.items}
        for name, value in self._secrets.items():
            if f"/racky/{self._plan.pipeline}/{name}" not in listed:
                continue
            kept = vault.get(name)
            if kept is None or kept != value and _moment(value) >= _moment(kept):
                vault.put(name, value)
                self._say(f"Sign-in {name} saved")

    def _drop_secrets(self) -> None:
        gone = [item.name.rpartition("/")[2] for item in self._plan.items if item.service == "Parameter Store" and item.change == "delete"]
        self._cli.erase_sign_ins(self._plan.pipeline, gone)

    def _write_down(self) -> None:
        """Um conserto pode ter trocado o código sem publicar e deixado esta ficha, que vale mais que o publicado: agora dizem o mesmo."""
        state = ports.DynamoState(self._access, self._names["table"], self._session.now)
        doc = state.get("meta", "code")
        if not doc or doc.data["version"] != self._plan.version:
            state.put("meta", "code", {"version": self._plan.version, "at": self._session.now(), "by": self._by, "why": "published"})

    # A conferência ---------------------------------------------------------------------------------------------------------------
    def _check(self) -> None:
        """Pede ao próprio pipeline que leia tudo o que usa, com a permissão dele, e bate no endereço público."""
        self._say("Checking that it answers")
        said = self._patiently(lambda: self._session.call(self._made(), "work", {"racky": "check"}))
        if said["version"] != self._plan.version:
            raise PlaceError(f"AWS still runs the code {said['version']}, not {self._plan.version}.")
        if said["missing"]:
            self._say(f"Still without a sign-in: {', '.join(said['missing'])}. What comes from there waits for it.")
        if "address" in self._names:
            if self._closed():
                self._say("The public address is closed because too many calls came in. Resume the pipeline to open it.")
            else:
                self._patiently(self._knock)

    def _closed(self) -> bool:
        url = f"{self._access.address('lambda')}/2021-10-31/functions/{self._names['receive']}/url"
        return self._access.ask("GetFunctionUrlConfig", "lambda", "GET", url).json()["AuthType"] == "AWS_IAM"

    def _knock(self) -> None:
        """Um caminho que não existe: quem responde 404 é o nosso código. Sem permissão, a AWS responde 403 antes dele."""
        with contextlib.closing(Client(timeout=20.0)) as client:
            status = client.get(f"{self._names['address'].rstrip('/')}/racky", ok=range(600)).status
        if status != 404:
            raise Unavailable(f"The public address answers {status} instead of our code.")

    def _patiently(self, step: Callable[[], T]) -> T:
        until = self._session.now() + PATIENCE
        while True:
            try:
                return step()
            except PlaceError as error:
                if self._session.now() > until or not (isinstance(error, Unavailable) or _SOON.search(str(error))):
                    raise
                self._session.sleep(EVERY)

    # O que ficou -----------------------------------------------------------------------------------------------------------------
    def _made(self) -> Deployment:
        plan = self._plan
        return Deployment("aws", plan.pipeline, plan.account, plan.region, self._version, self._session.now(),
                          self._names.get("address", "").rstrip("/"), dict(self._names))

    def _left(self, error: PlaceError, before: Live | None) -> str:
        """O motivo, o que está na conta agora e o que dá para fazer."""
        why = sentence(error)
        try:
            held, app = self._stacks.look(self._data), self._stacks.look(self._app)
            secrets = self._cli.sign_ins(self._plan.pipeline)
        except PlaceError as problem:
            return f"{why} Racky could not see what is in your account now: {problem}"
        if app and before and app.version == before.version and app.body == before.body:
            return f"{why} The pipeline runs as it did before. Plan again to try once more."
        found = [f"{row['service']} {row['name']}" for live in (held, app) if live for row in live.rows]
        found += [many(len(secrets), "sign-in")] if secrets else []
        if not found:
            return f"{why} Nothing was created."
        return f"{why} In your account now: {', '.join(found)}. Plan again to go on from here, or remove the pipeline."


def _megabytes(size: int) -> int:
    return math.ceil(size / 1e6)


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
