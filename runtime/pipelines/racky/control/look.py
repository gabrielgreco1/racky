"""A foto de um pipeline num instante: tudo que uma tela dele precisa, já lido. As telas (`views/`) são contas puras sobre ela.

Tirar uma foto lê só o disco daqui: o que a nuvem disse já está em `Seen`, que a vigia (`watch.py`) mantém. O que um painel mostra e não cabe aqui
(linhas de uma tabela, log, rastro) ele pede ao `Reader`, fora da foto.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from racky import model
from racky.control import named
from racky.control.server import Problem
from racky.control.store import Change, Link, Planned, Repair, Shelf, Version, save
from racky.model import Connector, Node, Pipeline
from racky.places.base import Deployment

if TYPE_CHECKING:
    from racky.control.parts import Missing, Parts, Stage

SIGN_IN, NO_ANSWER = "sign_in", "no_answer"
HEALING, HEALS = ("thinking", "judging"), 3600.0    # um conserto na nuvem andando, e em quantos segundos ele já teria desistido sozinho
_IGNORED = {".git", ".racky", "__pycache__", "packages", ".venv", "node_modules"}


@dataclass(frozen=True, slots=True)
class Seen:
    """O que o lugar disse por último. Os documentos são os do `State` do motor, sem mexer (`03-motor.md`, "Mapa do estado")."""

    at: float                                                       # quando ele respondeu pela última vez
    problem: str = ""                                               # "", SIGN_IN (o login daqui venceu) ou NO_ANSWER; o resto é da última vez
    stopped: str = ""                                               # só no Mac: por que não consegue andar agora, na frase da tela; "" = anda
    count: int = 0                                                  # meta/now: só cresce
    code: Mapping[str, Any] = field(default_factory=dict)           # meta/code: a versão que vale
    paused: Mapping[str, Any] | None = None                         # meta/paused: {"why", "at", "until"}
    auto_fix: Mapping[str, Any] | None = None                       # meta/auto_fix: {"on", "by", "at"}
    nodes: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)     # node/<id>
    today: Mapping[str, Any] = field(default_factory=dict)          # count/day:<hoje>
    total: Mapping[str, Any] = field(default_factory=dict)
    into: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)      # count/dest:<id>
    feed: tuple[Mapping[str, Any], ...] = ()                        # os 50 últimos, o mais novo primeiro; "key" = a chave dele
    runs: tuple[Mapping[str, Any], ...] = ()                        # as 30 últimas, a mais nova primeiro
    incidents: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # os abertos e os fechados na última semana
    sign_ins: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # conexão que parou de valer → {"node", "at"}
    fixes: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)     # fix/<incidente>: conserto feito na nuvem
    notices: tuple[Mapping[str, Any], ...] = ()                     # avisos de `alerts`, o mais novo primeiro; "key" = a chave dele
    waiting: int = 0                                                # mensagens na fila; parado, os avisos guardados em `held:paused`
    # nó → {"rows", "types", "request"}: as 3 primeiras linhas da última corrida, ou do último evento, em que ele terminou (numa fonte, como vieram), e o
    # último pedido que ela fez {"method", "address", "status"}. Falta um nó = a tela não mostra linha nenhuma dele
    peeks: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def open(self) -> dict[str, Mapping[str, Any]]:
        """Os incidentes abertos, o que segura mais primeiro."""
        found = {id: one for id, one in self.incidents.items() if one.get("state") == "open"}
        return dict(sorted(found.items(), key=lambda pair: (-pair[1].get("waiting", 0), -pair[1].get("last", 0))))

    @property
    def healing(self) -> Mapping[str, Any]:
        """O conserto que anda na nuvem agora; vazio quando não há. Um que passou do tempo dele parou junto com o motor de lá."""
        return next((one for one in self.fixes.values() if one.get("state") in HEALING and one.get("at", 0) > self.at - HEALS), {})

    def healed(self, incident: str) -> Mapping[str, Any]:
        """O que a nuvem fez com este incidente por último; vazio quando nada."""
        return next((one for one in self.fixes.values() if one.get("incident") == incident), {})


@dataclass(frozen=True, slots=True)
class Look:
    name: str
    now: float
    link: Link
    draft: Pipeline                                                 # a pasta agora, mesmo pela metade
    problems: tuple[model.Problem, ...] = ()                        # o que falta ou está errado nela
    live: Pipeline | None = None                                    # o que está no ar, do pacote aprovado; None = nunca foi ligado
    deployment: Deployment | None = None
    seen: Seen | None = None                                        # None = ainda não deu para ler nada
    versions: tuple[Version, ...] = ()
    plans: tuple[Planned, ...] = ()                                 # os mais novos primeiro
    changes: tuple[Change, ...] = ()
    repairs: tuple[Repair, ...] = ()
    lines: tuple[Mapping[str, Any], ...] = ()                       # build.jsonl
    stages: Mapping[str, Stage] = field(default_factory=dict)       # o que está sendo construído ou já ficou pronto, por nó
    missing: tuple[Missing, ...] = ()                               # logins que faltam
    choice: Mapping[str, Any] = field(default_factory=dict)         # onde cada passo roda: {"claude": {nó: {"runs", "why"}}, "mine", "account"}
    positions: Mapping[str, list[int]] = field(default_factory=dict)
    session: Mapping[str, Any] | None = None                        # {"state", "text", "said"}; None = sem sessão
    talk: tuple[Mapping[str, Any], ...] = ()                        # a conversa: {"id", "who": "user"|"agent", "text", "at"}
    others: tuple[Deployment, ...] = ()                             # o que ainda existe dele em outro lugar, parado: cada um com "Remove from ..."
    found: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)     # conexão que é uma coisa da conta da nuvem → {"logo", "text"}
    named: tuple[Connector, ...] = ()                               # os sites e apps que a pessoa citou no pedido, com o logo que já chegou

    @property
    def pipeline(self) -> Pipeline:
        """O que a tela desenha por baixo: o que roda, ou o rascunho enquanto nada roda."""
        return self.live or self.draft

    @property
    def nodes(self) -> list[Node]:
        """Todas as caixas: as que rodam e as que só existem no rascunho, na ordem do dado."""
        if self.live is None:
            return self.draft.order()
        known = {node.id for node in self.live.nodes}
        return [*self.live.order(), *(node for node in self.draft.order() if node.id not in known)]

    @property
    def asked(self) -> list[Node]:
        """Enquanto o agente não desenhou nada: o que a pessoa citou, como fontes."""
        return [] if self.nodes else [Node(id=one.app, kind="source", title=one.title, connector=one.app) for one in self.named]

    @property
    def place(self) -> str:
        return self.deployment.place if self.deployment else self.draft.place

    @property
    def plan(self) -> Planned | None:
        """O plano que a pessoa tem que ver: aberto, andando ou parado no meio."""
        return next((plan for plan in self.plans[:1] if plan.state in ("open", "creating", "failed")), None)

    @property
    def ready(self) -> list[Change]:
        """Código esperando um sim, o mais antigo primeiro."""
        return [change for change in reversed(self.changes) if change.state == "ready"]

    @property
    def repair(self) -> Repair | None:
        """O conserto que está andando agora."""
        return next((repair for repair in self.repairs if repair.state in ("working", "testing")), None)

    @property
    def mending(self) -> tuple[str, str]:
        """(o nó, o incidente) que alguém conserta agora, aqui ou na nuvem; vazios quando ninguém."""
        if self.repair:
            return self.repair.node, self.repair.incident
        healing = self.seen.healing if self.seen else {}
        return str(healing.get("node") or ""), str(healing.get("incident") or "")


def take(parts: Parts, name: str) -> Look:
    """`Problem` 404 quando o pipeline não existe."""
    shelf = parts.store.of(name)
    link, deployment = shelf.link, shelf.deployment
    draft, problems = folder(Path(link.folder), name)
    return Look(name, parts.now(), link, draft, problems, parts.changes.live(name) if deployment else None, deployment, parts.watch.seen(name),
                tuple(shelf.versions), tuple(shelf.plans), tuple(shelf.changes), tuple(shelf.repairs), tuple(shelf.lines("build.jsonl")), parts.agents.stages(name),
                tuple(parts.signin.missing(name)), shelf.choice, shelf.positions, parts.agents.state(name), tuple(parts.chat.talk(link.session)) if link.session else (), shelf.others,
                {one["id"]: {"logo": one["apps"][one["app"]]["mark"].get("logo", "app"), "text": one["title"]}
                 for one in parts.connections.saved() if one.get("found")}, named.kept(shelf))


_known: dict[Path, tuple[str, tuple[Pipeline, tuple[model.Problem, ...]]]] = {}
_lock = threading.Lock()


def folder(path: Path, name: str) -> tuple[Pipeline, tuple[model.Problem, ...]]:
    """O rascunho, relido só quando algum arquivo da pasta mudou: uma tela aberta pergunta quatro vezes por segundo."""
    print_ = fingerprint(path)
    with _lock:
        known = _known.get(path)
    if known and known[0] == print_:
        return known[1]
    draft, problems = model.draft(path)
    if known and not draft.nodes and any(problem.path == "file" for problem in problems):
        draft = known[1][0]  # o agente está no meio da gravação: a tela não pisca vazia
    found = (draft, tuple(problems))
    with _lock:
        _known[path] = (print_, found)
    return found


def questions(lines: Sequence[Mapping[str, Any]]) -> Iterator[tuple[Mapping[str, Any], str | None]]:
    """Cada pergunta de `build.jsonl` com a última resposta dela."""
    answers = {line["question"]: line["text"] for line in lines if line["kind"] == "answer"}
    for line in lines:
        if line["kind"] == "question":
            yield line, answers.get(line["id"])


def within(folder: Path, relative: str) -> Path | None:
    """O caminho dentro da pasta, exista ou não. None quando sai dela, ou quando um link no caminho levaria para fora: quem escreveu a pasta foi um agente."""
    root = folder.resolve()
    target = Path(os.path.normpath(root / relative))
    return target if target.is_relative_to(root) and target.resolve() == target else None


def repairing(shelf: Shelf, repair: Repair) -> Path:
    """Onde o agente mexe num conserto. O Codex só escreve na pasta em que nasceu: a sessão que já trabalha no pipeline recebe a cópia dentro dela."""
    if not repair.here:
        return shelf.folder / "repairs" / repair.id
    if place := within(Path(shelf.link.folder), f".racky/repairs/{repair.id}"):
        return place
    raise Problem(".racky in the folder of the pipeline is a link to another place. Take it out.", 409)


def private(folder: Path) -> Path:
    """`.racky/`, na pasta do pipeline: o que o comando guarda ali não entra no pacote, nem no resumo, nem em git nenhum."""
    place = within(folder, ".racky")
    if place is None:
        raise Problem(".racky in this folder is a link to another place. Take it out.")
    if not (place / ".gitignore").is_file():
        save(place / ".gitignore", b"*\n")
    return place


def fingerprint(path: Path) -> str:
    """Muda quando qualquer arquivo da pasta muda. Barato: só nome, hora e tamanho."""
    found: list[str] = []
    waiting = [os.fspath(path)]
    while waiting:
        try:
            entries = sorted(os.scandir(waiting.pop()), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name in _IGNORED:
                continue
            if entry.is_dir(follow_symlinks=False):
                waiting.append(entry.path)
            else:
                about = entry.stat(follow_symlinks=False)
                found.append(f"{entry.path}\0{about.st_mtime_ns}\0{about.st_size}")
    return "\n".join(found)
