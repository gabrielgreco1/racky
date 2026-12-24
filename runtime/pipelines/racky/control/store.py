"""O que o serviço guarda no disco: `$RACKY_HOME/pipelines/<name>/` (o mapa está em `06-servico.md`, "Pasta de trabalho").

Só a pessoa abre estes arquivos (0600, pasta 0700), e nenhum tem segredo. Documento é trocado inteiro (arquivo novo e troca de nome): quem morre no
meio deixa o de antes. Registro (`.jsonl`) só cresce, uma linha por vez; linha cortada por uma queda é ignorada na leitura.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from racky.control.server import Problem
from racky.places.base import Account, Deployment, Item, Plan

NAME = re.compile(r"[a-z][a-z0-9-]{1,38}[a-z0-9]")
ID = re.compile(r"[a-z]{1,3}-[a-z0-9]{6,24}")
SHELVES = ("plans", "changes", "repairs")


@dataclass(frozen=True, slots=True)
class Link:
    """De onde o pipeline vem e quem o constrói."""

    folder: str                 # a pasta com o pipeline.json
    asked: str = ""             # a frase da pessoa, sem mudar uma palavra
    agent: str = "claude"       # claude ou codex
    session: str = ""           # a sessão do Racky que constrói; "" = nenhuma ainda
    ours: bool = True           # a pasta está no repositório que o Racky criou: só lá ele faz commit
    created: float = 0.0
    color: str = "#5b5fd6"      # do quadrado do cliente


@dataclass(frozen=True, slots=True)
class Version:
    """Uma versão que rodou. `files` = resumo de cada arquivo do pacote: é com ele que se vê quem está desfazendo o quê."""

    number: int
    version: str                # 12 letras
    sha256: str
    at: float
    by: str                     # app, web, auto (conserto sem perguntar) ou cloud (conserto com o Mac fechado)
    why: str                    # "Fix for hotels.example: prices moved to an API"
    change: str = ""            # id da mudança que a trouxe
    kind: str = "plan"          # plan, fix, change, settings ou rollback
    node: str = ""
    files: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Change:
    """Código novo esperando um sim, ou o que já virou dele. O pacote congelado está em `changes/<id>.zip`."""

    id: str
    kind: str                   # fix (conserto), change (conversa, conector) ou settings (ajuste pedido por um agente)
    title: str                  # "Fix for hotels.example"
    why: str                    # uma frase para a pessoa, de quem escreveu
    by: str                     # claude, codex, cloud ou person
    at: float
    base: str                   # sha256 do que rodava: outro no lugar = não vale mais
    sha256: str                 # do pacote novo. É o `hash` da tela
    node: str = ""              # o nó principal
    state: str = "ready"        # ready, approved, applied (sozinho), discarded ou stale (o que roda mudou)
    tested: tuple[Mapping[str, str], ...] = ()    # [{"text", "state": ok|bad}]
    files: tuple[Mapping[str, Any], ...] = ()     # [{"file", "note", "lines": [{"op", "text"}]}], o principal primeiro
    hosts: tuple[Mapping[str, str], ...] = ()     # endereço novo: [{"host", "text"}]
    incident: str = ""
    auto: str = ""              # por que NÃO pode valer sozinho; "" = pode, se a pessoa ligou
    undoes: str = ""            # "Undoes the fix of Dec 23 to shopify"


@dataclass(frozen=True, slots=True)
class Planned:
    """Um plano na tela, ou o que virou dele. O pacote está em `plans/<id>.zip` e o molde em `plans/<id>/`."""

    id: str
    plan: Plan
    at: float
    by: str                     # person ou agent
    state: str = "open"         # open, creating, done, failed ou discarded
    rows: Mapping[str, str] = field(default_factory=dict)  # nome do recurso → doing, done ou failed; o que falta = todo
    error: str = ""             # a frase de quando parou
    failed: str = ""            # o nome do recurso em que parou
    undoes: tuple[str, ...] = ()
    keep_data: bool | None = None   # só ao apagar
    missing: tuple[str, ...] = ()   # conexões em que ainda falta entrar para este lugar


@dataclass(frozen=True, slots=True)
class Repair:
    """Um conserto andando em `repairs/<id>/`."""

    id: str
    incident: str
    node: str
    agent: str
    at: float
    state: str = "working"      # working, testing, ready (virou mudança), gave_up ou stopped
    session: str = ""
    round: int = 0
    text: str = ""              # o que a tela diz agora
    change: str = ""


class Store:
    def __init__(self, root: Path, now: Callable[[], float] = time.time):
        self.root, self.now = root, now
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._shelves: dict[str, Shelf] = {}
        self._lock = threading.Lock()

    def names(self) -> list[str]:
        """Os pipelines da casa, por nome."""
        return sorted(file.parent.name for file in self.root.glob("*/link.json") if NAME.fullmatch(file.parent.name))

    def of(self, name: str) -> Shelf:
        if not NAME.fullmatch(name) or not (self.root / name / "link.json").is_file():
            raise Problem(f"There is no pipeline called {name[:40]}.", 404)
        return self._shelf(name)

    def add(self, name: str, link: Link) -> Shelf:
        if not NAME.fullmatch(name):
            raise Problem("Use 3 to 40 lowercase letters, numbers and -, like daily-orders.")
        if (self.root / name / "link.json").is_file():
            raise Problem(f"There is already a pipeline called {name}.", 409)
        shelf = self._shelf(name)
        shelf.folder.mkdir(mode=0o700, exist_ok=True)
        shelf.link = replace(link, created=link.created or self.now())
        return shelf

    def forget(self, name: str) -> None:
        """Tira da casa o que é do Racky. A pasta com o pipeline.json é da pessoa e fica."""
        shelf = self.of(name)
        (shelf.folder / "link.json").unlink()
        shutil.rmtree(shelf.folder, ignore_errors=True)
        with self._lock:
            self._shelves.pop(name, None)

    def _shelf(self, name: str) -> Shelf:
        with self._lock:
            return self._shelves.setdefault(name, Shelf(name, self.root / name, self.now))


class Shelf:
    """O que está guardado de UM pipeline."""

    def __init__(self, name: str, folder: Path, now: Callable[[], float]):
        self.name, self.folder, self.now = name, folder, now
        self.turn = threading.RLock()   # quem vai mudar este pipeline (aprovar, publicar, ajustar) fica com a vez até o fim
        self._lock = threading.RLock()

    # Um documento cada --------------------------------------------------------------------------------------------------------------
    @property
    def link(self) -> Link:
        data = self.read("link.json") or {}
        return Link(**{name: data[name] for name in Link.__slots__ if name in data} | {"folder": data.get("folder", "")})

    @link.setter
    def link(self, link: Link) -> None:
        self.write("link.json", asdict(link))

    @property
    def deployment(self) -> Deployment | None:
        data = self.read("deployment.json")
        return deployment(data) if data else None

    @deployment.setter
    def deployment(self, new: Deployment | None) -> None:
        if new is None:
            (self.folder / "deployment.json").unlink(missing_ok=True)
        else:
            self.write("deployment.json", asdict(new))

    @property
    def positions(self) -> dict[str, list[int]]:
        """Onde a pessoa pôs cada caixa da vista Steps."""
        return self.read("view.json") or {}

    def move(self, node: str, x: int, y: int) -> None:
        with self._lock:
            self.write("view.json", self.positions | {node: [x, y]})

    @property
    def choice(self) -> dict[str, Any]:
        """Onde cada passo roda: {"claude": {nó: {"runs", "why"}}, "mine": {...}, "account": {...}|None}."""
        return {"claude": {}, "mine": {}, "account": None, **(self.read("choice.json") or {})}

    def choose(self, **new: Any) -> None:
        with self._lock:
            self.write("choice.json", self.choice | new)

    def read(self, name: str) -> Any:
        """Um JSON desta pasta, ou None. Arquivo estragado vale como ausente: quem escreve troca o arquivo inteiro, então só estraga quem mexeu."""
        try:
            return json.loads((self.folder / name).read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return None

    def write(self, name: str, data: Any) -> None:
        save(self.folder / name, json.dumps(data, ensure_ascii=False, indent=1).encode())

    # Um arquivo por coisa: planos, mudanças, consertos ------------------------------------------------------------------------------
    def new_id(self, kind: str) -> str:
        """`p-…` plano, `c-…` mudança, `r-…` conserto. Em ordem de criação."""
        return f"{kind}-{int(self.now() * 1000):011x}{secrets.token_hex(3)}"

    @property
    def versions(self) -> list[Version]:
        return [Version(**line) for line in self.lines("versions.jsonl")]

    def add_version(self, version: Version) -> Version:
        """O número é dado aqui."""
        with self._lock:
            known = self.versions
            version = replace(version, number=known[-1].number + 1 if known else 1)
            self.append("versions.jsonl", asdict(version))
            return version

    @property
    def changes(self) -> list[Change]:
        """As mais novas primeiro."""
        return [_tupled(Change, data) for data in self._all("changes")]

    def change(self, id: str) -> Change:
        return _tupled(Change, self._one("changes", id, "This change is not here any more."))

    @property
    def plans(self) -> list[Planned]:
        return [_planned(data) for data in self._all("plans")]

    def plan(self, id: str) -> Planned:
        return _planned(self._one("plans", id, "This plan is not here any more."))

    @property
    def repairs(self) -> list[Repair]:
        found = [json.loads(file.read_text("utf-8")) for file in sorted((self.folder / "repairs").glob("*/repair.json"), reverse=True)]
        return [Repair(**data) for data in found]

    def repair(self, id: str) -> Repair:
        data = self.read(f"repairs/{_id(id)}/repair.json")
        if data is None:
            raise Problem("This fix is not here any more.", 404)
        return Repair(**data)

    def keep(self, thing: Change | Planned | Repair) -> None:
        """Grava por cima do que tinha o mesmo id."""
        name = {Change: "changes/{}.json", Planned: "plans/{}.json", Repair: "repairs/{}/repair.json"}[type(thing)]
        self.write(name.format(_id(thing.id)), asdict(thing))

    def pack(self, shelf: str, id: str) -> Path:
        """O pacote congelado de um plano ou de uma mudança."""
        assert shelf in SHELVES
        return self.folder / shelf / f"{_id(id)}.zip"

    def _all(self, shelf: str) -> list[dict[str, Any]]:
        found = []
        for file in sorted((self.folder / shelf).glob("*.json"), reverse=True):
            try:
                found.append(json.loads(file.read_text("utf-8")))
            except (FileNotFoundError, ValueError):
                continue
        return found

    def _one(self, shelf: str, id: str, gone: str) -> dict[str, Any]:
        data = self.read(f"{shelf}/{_id(id)}.json")
        if data is None:
            raise Problem(gone, 404)
        return data

    # Registros ----------------------------------------------------------------------------------------------------------------------
    def log(self, kind: str, **more: Any) -> dict[str, Any]:
        """Uma linha de `build.jsonl`: `note` e `stage` dos agentes, `question`, `answer`, e o que o serviço viu acontecer (`fact`)."""
        with self._lock:
            line = {"id": f"m-{int(self.now() * 1000):011x}{secrets.token_hex(2)}", "at": self.now(), "kind": kind, **more}
            self.append("build.jsonl", line)
            return line

    def who(self, who: str, did: str, **more: Any) -> None:
        """Quem aprovou, pausou, soltou, mudou. `who`: app, web, agent, auto ou cloud."""
        self.append("who.jsonl", {"at": self.now(), "who": who, "did": did, **more})

    def lines(self, name: str) -> list[dict[str, Any]]:
        try:
            text = (self.folder / name).read_text("utf-8")
        except FileNotFoundError:
            return []
        found = []
        for line in text.split("\n"):
            try:
                found.append(json.loads(line)) if line else None
            except ValueError:
                continue
        return found

    def append(self, name: str, line: Mapping[str, Any]) -> None:
        with self._lock:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            file = os.open(self.folder / name, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                size = os.fstat(file).st_size
                cut = b"\n" if size and os.pread(file, 1, size - 1) != b"\n" else b""  # a última escrita foi cortada: não estraga esta
                os.write(file, cut + json.dumps(line, ensure_ascii=False).encode() + b"\n")
            finally:
                os.close(file)


def save(file: Path, data: bytes) -> None:
    """Grava inteiro ou nada, só para a pessoa."""
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = file.with_name(f".{file.name}.{secrets.token_hex(4)}")
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(part, file)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def deployment(data: Mapping[str, Any]) -> Deployment:
    return Deployment(**{**data, "account": Account(**data["account"]), "things": tuple(data.get("things") or ())})


def _planned(data: Mapping[str, Any]) -> Planned:
    plan = data["plan"]
    plan = Plan(**{**plan, "account": Account(**plan["account"]), "items": tuple(Item(**item) for item in plan["items"]), "warnings": tuple(plan["warnings"])})
    return _tupled(Planned, {**data, "plan": plan})


def _tupled(kind: Any, data: Mapping[str, Any]) -> Any:
    return kind(**{name: tuple(value) if isinstance(value, list) else value for name, value in data.items()})


def _id(id: str) -> str:
    if not ID.fullmatch(id):
        raise Problem("There is nothing here.", 404)
    return id
