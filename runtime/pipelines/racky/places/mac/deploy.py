"""Este Mac para quem cria pipelines: o plano, ligar, pausar, apagar e ler. Nada sai daqui: quem faz andar é o `Keeper`, neste processo.

Em `<home>/pipelines/<name>/`, ao lado do que o serviço guarda, é nosso só o que está em `_PARTS`. Roda sempre a cópia aprovada, em
`versions/<versão>/`: a pasta da pessoa pode estar no meio de uma edição. O que diz que um pipeline está ligado é a cópia do registro em
`files/racky/deployment.json`: quando o app abre, `wake` liga todos os que têm uma.
"""

from __future__ import annotations

import contextlib
import getpass
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, NamedTuple

from racky import model
from racky.connect import auth
from racky.engine import hold, swap
from racky.engine.kit import Kit
from racky.engine.opening import opening
from racky.engine.worker import PACKAGES
from racky.model import Pipeline
from racky.places import mac, package
from racky.places.base import Account, Approval, Command, CommandFailed, Deployment, Item, NotApproved, Plan, Save, Say, Thing, Unfinished
from racky.places.mac.keeper import Keeper, only_one
from racky.ports import Place, PlaceError

RECORD = "racky/deployment.json"
SLEEPS = "Stops while this Mac sleeps or Racky is closed. It catches up when Racky opens again."
FOUND = "Found, made by Racky"
_LIST, _READY = "pipeline/requirements.txt", f"pipeline/{PACKAGES}/"
_MARK = f"{_READY}mac.txt"  # o Python e a lista que deram nestes pacotes
_PYPI = re.compile(r"[A-Za-z0-9][\w.-]*(\[[\w., -]+\])?\s*([<>=!~][^@/]*)?(;.*)?")  # nome e versão: endereço, pasta e opção ficam de fora
_WRITES = {"append": "Adds rows", "replace": "Writes all its rows again each time"}


class _Part(NamedTuple):
    logo: str
    service: str
    detail: str
    keeps: bool              # tem dado dentro
    paths: tuple[str, ...]   # a primeira dá nome à linha


_PARTS = {
    "code": _Part("mac", "Approved code", "What runs on this Mac", False, ("versions", "scratch")),
    "state": _Part("sqlite", "State", "What already ran and what is waiting", True, ("state.sqlite3", "state.sqlite3-*", "state.sqlite3.turn")),
    "files": _Part("mac", "Files", "What arrived and the rows of each run", True, ("files",)),
    "tables": _Part("sqlite", "Tables", "The rows it wrote on this Mac", True, ("tables.sqlite3", "tables.sqlite3-*", "tables.sqlite3.turn"))}


class MacDeployer:
    place = "mac"

    def __init__(self, keeper: Keeper, uv: Command | None = None):
        self._keeper, self._uv = keeper, uv or Command("uv")
        self._lock = threading.Lock()
        self._read: dict[str, Place] = {}             # os lugares abertos daqui, para ler
        self._asleep: dict[str, dict[str, Any]] = {}  # nome → por que não ligou quando o app abriu

    def wake(self) -> dict[str, str]:
        """Liga tudo que estava ligado quando o Racky fechou. Devolve o motivo dos que não ligaram: um estragado não segura os outros."""
        self._asleep = {}
        for one in self.running(self.accounts()[0]):
            if self._keeper.get(one.pipeline) is None:
                try:
                    self._start(one.pipeline)
                except (PlaceError, model.Invalid, ValueError, OSError) as error:
                    self._asleep[one.pipeline] = {"at": self._keeper.now(), "where": "start", "kind": type(error).__name__, "text": str(error)}
        return {name: why["text"] for name, why in self._asleep.items()}

    def close(self) -> None:
        """Para todos, sem perder nada, em até 5 segundos."""
        self._keeper.close()
        for name in list(self._read):
            self._shut(name)

    # O que todo lugar tem ------------------------------------------------------------------------------------------------------------
    def accounts(self) -> list[Account]:
        return [Account("mac", "mac", "This Mac", getpass.getuser())]

    def found(self, account: Account) -> list[Thing]:
        return []

    def running(self, account: Account) -> list[Deployment]:
        records = sorted((self._keeper.home / "pipelines").glob(f"*/files/{RECORD}"))
        return [_deployment(json.loads(path.read_bytes())) for path in records]

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        """Só o que muda para quem já está ligado: sem nada disso, é uma troca de código, que vale em segundos e não para o que está no meio."""
        content, items = package.files(pipeline, "mac"), list(self._items(pipeline))
        local = self._keeper.get(pipeline.name) if current and current.state == "ready" else None
        if local:
            was = {(item.service, item.name): item for item in self._items(local.engine.pipeline)}
            items = [replace(item, change="update") if (item.service, item.name) in was else item for item in items if item not in was.values()]
        code = package.digest(content)
        return Plan("mac", pipeline.name, account, "", code[:12], tuple(items), "Free", () if local else (SLEEPS,),
                    "create" if items else "code", code=code)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save) -> Deployment:
        """`secrets` fica sem uso: a credencial daqui já está no cofre, que é o mesmo para todos os pipelines deste Mac."""
        name, content = pipeline.name, package.files(pipeline, "mac")
        with self._uv.allowed(plan, approval):
            self._same(plan, "create", "code")
            if package.digest(content) != plan.code:
                raise NotApproved("The code changed after it was approved. Review it again.")
            content = self._with_packages(name, content, say)
        version, code, folder = package.version(content), package.digest(content), mac.folder_of(name, self._keeper.home)
        record = Deployment("mac", name, plan.account, "", version, self._keeper.now(), state="creating", code=code,
                            things=tuple(_thing(kind) for kind, _ in self._left(name)))

        @contextlib.contextmanager
        def making(*kinds: str) -> Iterator[None]:
            nonlocal record
            others = tuple(thing for thing in record.things if thing["kind"] not in kinds)
            for state in ("making", "made"):
                record = replace(record, things=(*others, *(_thing(kind, state) for kind in kinds)))
                save(record)
                if state == "making":
                    yield

        try:
            say("Opening its files on this Mac")
            with making("state", "files"):
                place = self._opened(name)
            if any(node.connector == "sqlite" for node in pipeline.nodes):
                with making("tables"):
                    os.close(os.open(folder / "tables.sqlite3", os.O_CREAT, 0o600))
            say(f"Keeping a copy of the approved code, version {version}")
            with making("code"):
                model.load(_unpack(content, folder / "versions" / version))
            swap.publish(place, content, by=approval.by, why="published", now=self._keeper.now())
            say(f"Turning on {name}")
            place = self._start(name)
            done = replace(record, state="ready")
            place.files.put(RECORD, json.dumps(asdict(done)).encode(), type="application/json")
            if first := opening(pipeline, "", version):
                place.queue.send(first)
            save(done)
        except Exception as error:
            raise Unfinished(f"{name} is not on yet. {error}", record) from error
        return done

    def connect(self, deployment: Deployment) -> Place:
        """O lugar em que ele está rodando; parado, um aberto para ler. Pergunte de novo a cada vez: o de antes pode ter sido fechado."""
        name = deployment.pipeline
        if local := self._keeper.get(name):
            return local.place
        if not (self._keeper.home / "pipelines" / name / "state.sqlite3").exists():
            raise PlaceError(f"{name} is not on this Mac any more.")
        return self._opened(name)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Aqui não há nada para reduzir: pausado, o motor guarda o que chega e o relógio continua."""
        kit = Kit(self.connect(deployment), self._keeper.now)
        with contextlib.closing(kit):
            hold.pause(kit, "person") if on else hold.unpause(kit)

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        """`data=False` guarda as tabelas, os arquivos e o estado: sem o estado, um pipeline criado de novo com este nome repetiria tudo por cima
        dos arquivos de antes."""
        ours = {thing["kind"] for thing in deployment.things}
        items = [replace(item, change="keep" if item.keeps and not data else "delete",
                         detail=item.detail if kind in ours else f"{item.detail}. {FOUND}") for kind, item in self._left(pipeline)]
        gone = [item for item in items if item.keeps and item.change == "delete"]
        warnings = (f"Everything {pipeline} kept on this Mac is deleted forever: {', '.join(item.service.lower() for item in gone)}.",) if gone else ()
        return Plan("mac", pipeline, deployment.account, "", deployment.version, tuple(items), "Free", warnings, "remove")

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say, save: Save) -> list[Item]:
        """Não há endereço para tirar de nenhum app (`opening.closing`): um pipeline deste Mac só pergunta."""
        approval.check(plan)
        self._same(plan, "remove")
        name = plan.pipeline
        if deployment.pipeline != name:
            raise NotApproved("This plan is for another pipeline.")
        folder, goes = mac.folder_of(name, self._keeper.home), {item.name for item in plan.items if item.change == "delete"}
        kinds = [kind for kind, item in self._left(name) if item.name in goes]
        record = replace(deployment, state="removing", things=tuple(_thing(kind) for kind, _ in self._left(name)))
        save(record)
        say(f"Stopping {name}")
        self._keeper.stop(name)
        self._shut(name)
        with only_one(name, folder / "keeper.lock"):  # outro Racky aberto pode estar com ele
            (folder / "files" / RECORD).unlink(missing_ok=True)  # daqui em diante ele não liga mais sozinho
            for kind in kinds:
                say(f"Deleting {_PARTS[kind].service.lower()}")
                for path in _paths(folder, kind):
                    shutil.rmtree(path, ignore_errors=True) if path.is_dir() and not path.is_symlink() else path.unlink(missing_ok=True)
                record = replace(record, things=tuple(_thing(left) for left, _ in self._left(name)))
                save(record)
            (folder / "keeper.lock").unlink()
        return [replace(item, change="delete" if item.name in goes else "keep") for _, item in self._left(name)]

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        local, asleep = self._keeper.get(deployment.pipeline), self._asleep.get(deployment.pipeline)
        found = list(local.crashes) if local else [asleep] if asleep else []
        return [crash for crash in reversed(found) if crash["at"] >= since]

    # Por dentro ----------------------------------------------------------------------------------------------------------------------
    def _same(self, plan: Plan, *does: str) -> None:
        if plan.does not in does:
            raise NotApproved("This plan is for something else. Review it again.")
        if [plan.account] != self.accounts():
            raise NotApproved("The account changed. Review it again.")

    def _items(self, pipeline: Pipeline) -> Iterator[Item]:
        limit = pipeline.limits.get("events_per_day", model.EVENTS_PER_DAY)
        when = pipeline.schedule or next((node.timing for node in pipeline.of("source") if node.timing), None)
        words = ("Always on while Racky is open" if pipeline.mode == "live" else
                 f"{when.words()}, {when.zone.replace('_', ' ')}. Checked every minute" if when else "Only when you run it")
        yield Item("mac", "This Mac", pipeline.name, f"{words}. Pauses after {limit:,} events in a day")
        for connection in dict.fromkeys(node.connection for node in pipeline.nodes if node.connection):
            apps = [pipeline.connectors[app] for app in dict.fromkeys(node.connector for node in pipeline.nodes if node.connection == connection)]
            yield Item(apps[0].logo, f"Your {' and '.join(app.title for app in apps)} sign-in", connection, self._goes(connection, apps))
        for node in pipeline.of("destination"):
            app = pipeline.connectors[node.connector]
            does = _WRITES.get(node.how) or f"Adds rows and updates them by {' and '.join(node.key)}"
            yield Item(app.logo, app.title, str(node.config.get("table") or node.title), does)
        if wanted := _wanted((pipeline.folder / "requirements.txt").read_text("utf-8") if (pipeline.folder / "requirements.txt").is_file() else ""):
            yield Item("python", "Python packages", "requirements.txt", f"{', '.join(wanted)}. They come from PyPI")

    def _goes(self, connection: str, apps: list[model.Connector]) -> str:
        held = self._keeper.vault.read(connection)
        if held is None:
            return "Not signed in yet"
        return f"Goes only to {', '.join(dict.fromkeys(host for app in apps for host in auth.addresses(app, json.loads(held))))}"

    def _with_packages(self, name: str, content: dict[str, bytes], say: Say) -> dict[str, bytes]:
        """Quem já roda com esta lista fica com os mesmos pacotes: uma mudança de código não busca nada, nem troca a versão de um deles."""
        asked = content.get(_LIST, b"")
        if not _wanted(asked.decode()):
            return content
        mark, ready = f"{sys.implementation.cache_tag}\n".encode() + asked, {}  # outro Python não abre o que foi compilado para este
        if (self._keeper.home / "pipelines" / name / "state.sqlite3").exists():
            with contextlib.suppress(PlaceError):  # o de antes não está inteiro: busca de novo
                ready = {file: data for file, data in _published(self._opened(name)).items() if file.startswith(_READY)}
        if ready.get(_MARK) != mark:
            ready = {_MARK: mark, **self._install(asked, say)}
        return {file: data for file, data in content.items() if not file.startswith(_READY)} | ready

    def _install(self, asked: bytes, say: Say) -> dict[str, bytes]:
        """Só pacote já compilado: instalar um que se compila rodaria código de fora, solto, neste Mac."""
        say("Getting the Python packages from PyPI")
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            file, target = Path(folder, "requirements.txt"), Path(folder, PACKAGES)
            file.write_bytes(asked)
            try:
                self._uv.run("pip", "install", "--only-binary", ":all:", "--default-index", "https://pypi.org/simple", "--no-config", "--python",
                             sys.executable, "--target", str(target), "--requirement", str(file), "--quiet", changes=True, timeout=600)
            except CommandFailed as error:
                said = " ".join(re.sub(r"[×╰─▶│├]+|error:", " ", error.said).split())
                raise PlaceError(f"The packages in requirements.txt could not be installed: {said[:400]}") from error
            found = {path.relative_to(target): path for path in target.rglob("*") if path.is_file() and "__pycache__" not in path.parts}
            return {_READY + name.as_posix(): path.read_bytes() for name, path in found.items() if name.parts[0] not in ("bin", ".lock")}

    def _opened(self, name: str) -> Place:
        with self._lock:
            if name not in self._read:
                self._read[name] = mac.place(name, self._keeper.home, self._keeper.vault, self._keeper.now)
            return self._read[name]

    def _shut(self, name: str) -> None:
        with self._lock:
            if place := self._read.pop(name, None):
                mac.close(place)

    def _start(self, name: str) -> Place:
        """Põe para andar a versão que `meta/code` diz, que pode ser a de um conserto. Se ele já está andando, o motor troca o código sem largar o
        que está no meio."""
        version = _code(self._opened(name))["version"]
        if local := self._keeper.get(name):
            local.engine.swap.look(now=True)
            if local.engine.swap.version != version:
                raise PlaceError("The new code could not be opened, so the one from before is still running.")
            return local.place
        versions = mac.folder_of(name, self._keeper.home) / "versions"
        if not (versions / version).exists():  # um conserto aprovado com ele andando: só está em `code/`
            _unpack(_published(self._opened(name)), versions / version)
        local = self._keeper.start(model.load(versions / version), version=version)
        for old in versions.iterdir():
            if old.name != version:
                shutil.rmtree(old, ignore_errors=True)
        return local.place

    def _left(self, name: str) -> list[tuple[str, Item]]:
        """O que é nosso e está no disco agora."""
        folder = self._keeper.home / "pipelines" / name
        return [(kind, Item(part.logo, part.service, part.paths[0], part.detail, "delete", keeps=part.keeps))
                for kind, part in _PARTS.items() if _paths(folder, kind)]


def _paths(folder: Path, kind: str) -> list[Path]:
    return [path for pattern in _PARTS[kind].paths for path in folder.glob(pattern)]


def _thing(kind: str, state: str = "made") -> dict[str, str]:
    return {"kind": kind, "name": _PARTS[kind].service, "id": _PARTS[kind].paths[0], "state": state}


def _deployment(data: Mapping[str, Any]) -> Deployment:
    return Deployment(**{**data, "account": Account(**data["account"]), "things": tuple(data["things"])})


def _code(place: Place) -> Mapping[str, Any]:
    if (doc := place.state.get("meta", "code")) is None:
        raise PlaceError(f"The approved code of {place.pipeline} is not on this Mac.")
    return doc.data


def _published(place: Place) -> dict[str, bytes]:
    """O pacote que a ficha `meta/code` diz que vale."""
    code = _code(place)
    data = place.files.get(f"code/{code['version']}.zip")
    if data is None:
        raise PlaceError(f"The code of version {code['version']} is not on this Mac.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = {name: archive.read(name) for name in archive.namelist()}
    if package.digest(content) != code["sha256"]:
        raise PlaceError(f"The code of version {code['version']} is damaged on this Mac.")
    return content


def _unpack(content: Mapping[str, bytes], folder: Path) -> Path:
    """O pipeline numa pasta, como o motor o abre ao trocar de código (`swap`). Os conectores do Racky vão junto: o app pode trazer outros amanhã."""
    if not folder.exists():
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        temp = Path(tempfile.mkdtemp(prefix="new-", dir=folder.parent))
        for name, data in content.items():
            for inside, where in (("pipeline/", temp), ("racky/library/", temp / "connectors")):
                if name.startswith(inside):
                    path = where / name.removeprefix(inside)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
        os.replace(temp, folder)
    return folder


def _wanted(text: str) -> list[str]:
    lines = [line for one in text.splitlines() if (line := one.partition("#")[0].strip())]
    for line in lines:
        if not _PYPI.fullmatch(line):
            raise PlaceError(f'requirements.txt can only name packages of PyPI, like pandas==2.3.3. Change "{line[:80]}".')
    return lines
