"""O que o serviço guarda no disco: `$RACKY_HOME/pipelines/<name>/` (o mapa está em `06-servico.md`, "Pasta de trabalho").

Só a pessoa abre estes arquivos (0600, pasta 0700), e nenhum tem segredo. Documento é trocado inteiro (arquivo novo e troca de nome): quem morre no
meio deixa o de antes. Registro (`.jsonl`) só cresce, uma linha por vez; linha cortada por uma queda é ignorada na leitura.

Uma tela aberta tira quatro fotos por segundo, e um ano de história são centenas de arquivos: cada um só é lido de novo quando muda. Por isso o que
sai daqui é de todos: ninguém muda uma linha ou um registro que recebeu.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from racky.control import words
from racky.control.server import Problem
from racky.model import TAKEN
from racky.places.base import Account, Deployment, Item, Plan

NAME = re.compile(r"[a-z][a-z0-9-]{1,38}[a-z0-9]")
ID = re.compile(r"[a-z]{1,3}-[a-z0-9]{6,24}")
_OURS = re.compile(r"[a-z]-[0-9a-f]{17}")     # os ids que `new_id` faz: a hora e um sorteio
SHELVES = ("plans", "changes", "repairs")
RECORDS = ("deployment.json", "deployment.copy.json")
GONE = ".gone-"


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
    missing: tuple[str, ...] = ()   # conexões em que ainda faltava entrar para este lugar quando ele foi feito
    base: str = ""                  # sha256 do que rodava: outro no lugar = o plano desfaria o que mudou
    left: tuple[str, ...] = ()      # ao apagar: o nome do que ainda está na conta
    files: tuple[Mapping[str, Any], ...] = ()   # o código que vai junto com os recursos e é diferente do que roda, como em `Change.files`
    hosts: tuple[Mapping[str, str], ...] = ()   # e cada endereço que ninguém disse ainda à pessoa


@dataclass(frozen=True, slots=True)
class Repair:
    """Um conserto andando em `repairs/<id>/`, ou em `.racky/repairs/<id>/` da pasta do pipeline quando quem conserta é a sessão que já trabalha nela (`here`).
    A ficha e o código de partida ficam sempre aqui, fora do alcance: na pasta quem escreve é o agente."""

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
    here: bool = False


class Store:
    def __init__(self, root: Path, now: Callable[[], float] = time.time):
        self.root, self.now = root, now
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._shelves: dict[str, Shelf] = {}
        self._lock = threading.RLock()
        for left in self.root.glob(f"{GONE}*"):
            _erase(left)

    def names(self) -> list[str]:
        """Os pipelines da casa, por nome."""
        return sorted(file.parent.name for file in self.root.glob("*/link.json") if NAME.fullmatch(file.parent.name))

    def of(self, name: str) -> Shelf:
        if not NAME.fullmatch(name) or not (self.root / name / "link.json").is_file():
            raise _nothing(name)
        return self._shelf(name)

    def add(self, name: str, link: Link) -> Shelf:
        if not NAME.fullmatch(name):
            raise Problem("Use 3 to 40 lowercase letters, numbers and -, like daily-orders.")
        if name in TAKEN:
            raise Problem(f"Racky uses the name {name} itself. Choose another one.")
        with self._lock:
            if (self.root / name / "link.json").is_file():
                raise Problem(f"There is already a pipeline called {name}.", 409)
            shelf = self._shelf(name)
            if shelf.folder.exists() and shelf.deployment is None and not shelf.others:
                self._drop(shelf.folder)        # sobra de um que já saiu: nada dele aparece neste. O que ainda está criado fica, com o registro dele
            shelf.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            shelf.link = replace(link, created=link.created or self.now())
            return shelf

    def forget(self, name: str) -> None:
        """Tira da casa o que é do Racky. A pasta com o pipeline.json é da pessoa e fica. Enquanto algo dele existe num lugar, não sai: o registro do
        que custa dinheiro iria junto."""
        shelf = self.of(name)
        if made := shelf.deployment or next(iter(shelf.others), None):
            raise Problem(f"{name} still exists in {words.PLACES.get(made.place, made.place)}. Remove it from there first.", 409)
        with self._lock:
            self._shelves.pop(name, None)
            try:
                self._drop(shelf.folder)
            except FileNotFoundError:
                raise _nothing(name) from None

    def _drop(self, folder: Path) -> None:
        """Sai numa troca de nome: quem morre no meio deixa lixo que a próxima partida apaga, nunca meio pipeline."""
        gone = self.root / f"{GONE}{secrets.token_hex(6)}"
        os.rename(folder, gone)
        _erase(gone)

    def _shelf(self, name: str) -> Shelf:
        with self._lock:
            return self._shelves.setdefault(name, Shelf(name, self.root / name, self.now))


class Shelf:
    """O que está guardado de UM pipeline."""

    def __init__(self, name: str, folder: Path, now: Callable[[], float]):
        self.name, self.folder, self.now = name, folder, now
        self.turn = threading.RLock()   # quem vai mudar este pipeline (aprovar, publicar, ajustar) fica com a vez até o fim
        self.going = threading.Lock()   # presa enquanto um plano ou um código novo vai para o ar: aí se fala com a rede, e `turn` não pode esperar
        self._lock = threading.RLock()
        self._known: dict[str, tuple[tuple[int, int, int], Any]] = {}       # arquivo → como ele era quando foi lido, e o que tinha
        self._logs: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}   # registro → qual arquivo, até onde foi lido, as linhas
        self._last = 0

    # Um documento cada --------------------------------------------------------------------------------------------------------------
    @property
    def link(self) -> Link:
        """Um registro estragado perde a pasta (`folder` vazio), nunca o pipeline: ele pode estar rodando."""
        if not (self.folder / "link.json").exists():
            raise _nothing(self.name)
        return _made(Link, {"folder": "", **self._object("link.json")})

    @link.setter
    def link(self, link: Link) -> None:
        self.write("link.json", asdict(link))

    @property
    def deployment(self) -> Deployment | None:
        """None = nada criado. Registro estragado não vale como nada: a cópia responde por ele e, sem ela, `Problem`. Senão a pessoa pagaria por algo
        que a tela diz que não existe."""
        for name in RECORDS:
            if found := self._thing(name, deployment):
                return found
        if any((self.folder / name).exists() for name in RECORDS):
            raise self._unread()
        return None

    @deployment.setter
    def deployment(self, new: Deployment | None) -> None:
        for name in RECORDS if new else reversed(RECORDS):   # a cópia sai primeiro: sozinha, ela diria que ainda existe
            if new:
                self.write(name, asdict(new))
            else:
                (self.folder / name).unlink(missing_ok=True)

    @property
    def others(self) -> tuple[Deployment, ...]:
        """O que existe deste pipeline em outro lugar e não é o que vale: o de antes de uma mudança de lugar, o novo ainda pela metade, ou os dados que a
        pessoa quis guardar. Custa dinheiro até alguém apagar, então nunca some calado."""
        found = self._thing("others.json", lambda data: tuple(map(deployment, data)))
        if found is None and (self.folder / "others.json").exists():
            raise self._unread()
        return tuple(one for one in found or () if not same_place(one, self.deployment))

    @others.setter
    def others(self, new: Iterable[Deployment]) -> None:
        self.write("others.json", [asdict(one) for one in new])

    def moved(self, new: Deployment) -> None:
        """`new` passa a ser o que vale, e o de antes fica em `others`. Morrer no meio nunca perde um dos dois: `others` não mostra o que já vale."""
        old, others = self.deployment, [one for one in self.others if not same_place(one, new)]
        others += [old] if old else []
        self.others = [*others, new]
        self.deployment = new
        self.others = others

    def _unread(self) -> Problem:
        return Problem(f"Racky cannot read its record of what it created for {self.name}. It may still be running. Open Connections and choose Bring it here.", 500)

    @property
    def positions(self) -> dict[str, list[int]]:
        """Onde a pessoa pôs cada caixa da vista Steps."""
        return self._object("view.json")

    def move(self, node: str, x: int, y: int) -> None:
        with self._lock:
            self.write("view.json", self.positions | {node: [x, y]})

    @property
    def choice(self) -> dict[str, Any]:
        """Onde cada passo roda: {"claude": {nó: {"runs", "why"}}, "mine": {...}, "account": {...}|None}."""
        return {"claude": {}, "mine": {}, "account": None, **self._object("choice.json")}

    def choose(self, **new: Any) -> None:
        with self._lock:
            self.write("choice.json", self.choice | new)

    @property
    def codes(self) -> dict[str, Any]:
        """Fonte → a forma dos códigos que ela já mandou de verdade, ver `codes.py`."""
        return self._object("codes.json")

    def learned(self, node: str, codes: Mapping[str, Any]) -> None:
        with self._lock:
            self.write("codes.json", self.codes | {node: codes})

    def read(self, name: str) -> Any:
        """Um JSON desta pasta, ou None. Arquivo estragado vale como ausente: quem escreve troca o arquivo inteiro, então só estraga quem mexeu."""
        try:
            return json.loads((self.folder / name).read_text("utf-8"))
        except (FileNotFoundError, ValueError, RecursionError):
            return None

    def write(self, name: str, data: Any) -> None:
        save(self.folder / name, _text(data, indent=1))

    def _object(self, name: str) -> dict[str, Any]:
        data = self.read(name)
        return data if isinstance(data, dict) else {}

    def _thing(self, name: str, make: Callable[[Any], Any]) -> Any:
        """O que `make` fez deste arquivo, ou None: não existe, está estragado, ou é de um Racky que esta versão não entende."""
        try:
            about = os.stat(f"{self.folder}/{name}")
            print_ = about.st_ino, about.st_mtime_ns, about.st_size
            known = self._known.get(name)
            if known is None or known[0] != print_:
                known = self._known[name] = print_, make(json.loads((self.folder / name).read_text("utf-8")))
            return known[1]
        except (FileNotFoundError, ValueError, RecursionError, TypeError, KeyError, AttributeError):
            self._known.pop(name, None)
            return None

    # Um arquivo por coisa: planos, mudanças, consertos ------------------------------------------------------------------------------
    def new_id(self, kind: str) -> str:
        """`p-…` plano, `c-…` mudança, `r-…` conserto. Em ordem de criação, também dentro do mesmo milésimo: o mais novo é o que a tela mostra."""
        with self._lock:
            kept = (int(file.stem[2:13], 16) for shelf in SHELVES for file in (self.folder / shelf).glob("?-*.json") if _OURS.fullmatch(file.stem))
            self._last = max(int(self.now() * 1000), self._last + 1, *(one + 1 for one in kept))    # o relógio do Mac pode ter voltado
            return f"{kind}-{self._last:011x}{secrets.token_hex(3)}"

    @property
    def versions(self) -> list[Version]:
        found = []
        for line in self.lines("versions.jsonl"):
            with contextlib.suppress(TypeError):
                found.append(_made(Version, line))
        return found

    def add_version(self, version: Version) -> Version:
        """O número é dado aqui."""
        with self._lock:
            known = self.versions
            version = replace(version, number=max((one.number for one in known), default=0) + 1)
            self.append("versions.jsonl", asdict(version))
            return version

    @property
    def changes(self) -> list[Change]:
        """As mais novas primeiro."""
        return self._all(Change)

    def change(self, id: str) -> Change:
        return self._one(Change, id, "This change is not here any more.")

    @property
    def plans(self) -> list[Planned]:
        return self._all(Planned)

    def plan(self, id: str) -> Planned:
        return self._one(Planned, id, "This plan is not here any more.")

    @property
    def repairs(self) -> list[Repair]:
        return self._all(Repair)

    def repair(self, id: str) -> Repair:
        return self._one(Repair, id, "This fix is not here any more.")

    def keep(self, thing: Change | Planned | Repair) -> None:
        """Grava por cima do que tinha o mesmo id."""
        self.write(_FILES[type(thing)].format(_id(thing.id)), asdict(thing))

    def pack(self, shelf: str, id: str) -> Path:
        """O pacote congelado de um plano ou de uma mudança."""
        assert shelf in SHELVES
        return self.folder / shelf / f"{_id(id)}.zip"

    def _all(self, kind: type) -> list[Any]:
        shelf, _, inner = _FILES[kind].partition("/{}")
        try:
            names = sorted(os.listdir(self.folder / shelf), reverse=True)
        except FileNotFoundError:
            return []
        ids = [name.removesuffix(inner) for name in names if inner[0] == "/" or name.endswith(inner)]
        return [found for id in ids if ID.fullmatch(id) and (found := self._thing(_FILES[kind].format(id), _READ[kind]))]

    def _one(self, kind: type, id: str, gone: str) -> Any:
        found = self._thing(_FILES[kind].format(_id(id)), _READ[kind])
        if found is None:
            raise Problem(gone, 404)
        return found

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
        """Um registro inteiro. Do disco só vem o que ele cresceu desde a última vez."""
        with self._lock:
            try:
                file = open(self.folder / name, "rb")
            except FileNotFoundError:
                self._logs.pop(name, None)
                return []
            with file:
                about = os.fstat(file.fileno())
                which, end, found = self._logs.get(name, (0, 0, []))
                if which != about.st_ino or end > about.st_size:
                    end, found = 0, []
                file.seek(end)
                *whole, last = file.read().split(b"\n")   # em bytes: uma letra partida por uma queda estraga só a linha dela
            found += [line for one in whole if (line := _line(one))]
            self._logs[name] = about.st_ino, end + sum(len(one) + 1 for one in whole), found
            return [*found, *([line] if (line := _line(last)) else [])]

    def append(self, name: str, line: Mapping[str, Any]) -> None:
        with self._lock, _room():
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            file = os.open(self.folder / name, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                size = os.fstat(file).st_size
                cut = b"\n" if size and os.pread(file, 1, size - 1) != b"\n" else b""  # a última escrita foi cortada: não estraga esta
                data = cut + _text(line) + b"\n"
                while data:                            # disco quase cheio grava só um pedaço, e não reclama
                    data = data[os.write(file, data):]
            finally:
                os.close(file)


def save(file: Path, data: bytes) -> None:
    """Grava inteiro ou nada, só para a pessoa."""
    with _room():
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = file.with_name(f".{file.name}.{secrets.token_hex(4)}")
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
                out.flush()
                _sync(out.fileno())
            os.replace(part, file)
        except BaseException:
            part.unlink(missing_ok=True)
            raise


def same_place(one: Deployment, other: Deployment | None) -> bool:
    return other is not None and (one.place, one.account.id, one.region) == (other.place, other.account.id, other.region)


def deployment(data: Mapping[str, Any]) -> Deployment:
    return _made(Deployment, {**data, "account": _made(Account, data["account"])})


def _planned(data: Mapping[str, Any]) -> Planned:
    plan = data["plan"]
    return _made(Planned, {**data, "plan": _made(Plan, {**plan, "account": _made(Account, plan["account"]), "items": [_made(Item, item) for item in plan["items"]]})})


def _made(kind: Any, data: Mapping[str, Any]) -> Any:
    """Um registro de volta do disco. O que esta versão não conhece fica de fora: quem voltou de um Racky mais novo ainda vê o que tem."""
    return kind(**{name: tuple(value) if isinstance(value, list) else value for name, value in data.items() if name in kind.__slots__})


_FILES = {Change: "changes/{}.json", Planned: "plans/{}.json", Repair: "repairs/{}.json"}
_READ: dict[type, Callable[[Any], Any]] = {Change: lambda data: _made(Change, data), Planned: _planned, Repair: lambda data: _made(Repair, data)}


def _id(id: str) -> str:
    if not ID.fullmatch(id):
        raise Problem("There is nothing here.", 404)
    return id


def _nothing(name: str) -> Problem:
    """Letra que não é ASCII aparece por extenso: um nome com um "а" russo é igual, na tela, ao do pipeline que existe."""
    return Problem(f"There is no pipeline called {ascii(name[:40])[1:-1]}.", 404)


def _text(data: Any, indent: int | None = None) -> bytes:
    """Um emoji cortado ao meio por quem escreveu vira "?": sozinha, a metade não cabe em arquivo nenhum."""
    return json.dumps(data, ensure_ascii=False, indent=indent).encode("utf-8", "replace")


def _line(text: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(text.decode("utf-8")) if text else None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


@contextlib.contextmanager
def _room() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise Problem("This Mac has no space left. Free some and try again.", 507) from None
        raise


def _sync(handle: int) -> None:
    """Até o disco de verdade: no macOS o `fsync` não esvazia a memória dele, e uma queda de luz deixaria o arquivo novo sem o conteúdo."""
    try:
        fcntl.fcntl(handle, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):    # outro sistema, ou um disco de rede que não sabe fazer isto
        os.fsync(handle)


def _erase(folder: Path) -> None:
    """Um link sai, e o que está do outro lado dele fica."""
    folder.unlink() if folder.is_symlink() else shutil.rmtree(folder, ignore_errors=True)
