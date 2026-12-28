"""Entrar nas contas: do clique da pessoa ao cofre, com a tela dizendo antes quem recebe o acesso.

Cada login é um `Flow` na memória, que a folha mostra (`views/sign_in.py`). O que espera por alguém (navegador, janela, terminal, provedor) anda num
`Job`; `turn` sobe a cada recomeço ou desistência, e um trabalho antigo que volta tarde não mexe em mais nada (`_Stopped`).

Os conectores ficam congelados no `Flow`: um agente que troque os `hosts` enquanto a pessoa está no navegador não muda para onde vai o que ela leu.
Segredo só existe em `Flow.values`, em `Flow.got` e em `_own`, e nenhum dos três aparece em documento, registro ou erro.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import http, model
from racky.connect import auth, cookies, mcp, oauth, standard
from racky.connect.oauth import SignInAgain, SignInFailed
from racky.control import look, words
from racky.control.gate import Who
from racky.control.jobs import Job
from racky.control.parts import Doc, Missing, Parts, Report
from racky.control.server import Problem
from racky.control.views import sign_in
from racky.control.views.connections import WAITING
from racky.model import Connector, Node
from racky.places.base import Account, SignInNeeded
from racky.places.mac.ports import Secrets
from racky.ports import PlaceError, Unavailable

KEEP = 900.0       # segundos que um login terminado ainda pode ser lido
EVERY = 3.0        # de quanto em quanto tempo se pergunta à nuvem quem entrou
PATIENCE = oauth.WAIT   # até quando
TURN = 60          # vezes que se espera meio segundo por quem está renovando a mesma conexão
CLOUDS = {"aws": "https://aws.amazon.com/cli/", "gcp": "https://cloud.google.com/sdk/docs/install",
          "azure": "https://learn.microsoft.com/cli/azure/install-azure-cli"}
VAULT = "Goes straight to the vault on this Mac."
ADDRESS = {"name": "url", "title": "Address", "help": "Of the MCP server, like https://mcp.example.com/mcp."}
GONE = "This account is not connected any more. Sign in again."
FILE = {"name": "file", "title": "File from Google", "secret": True, "help": "Drop the JSON file here, or paste what is inside."}
CLIENT = ({"name": "client_id", "title": "Client ID"}, {"name": "client_secret", "title": "Client secret", "secret": True, "optional": True})
STRANGER = ("invalid_client", "invalid_client_id", "bad_client_secret", "incorrect_client_credentials", "unauthorized_client")   # o app digitado
_IN_CODE = re.compile(r"^(?:[\w./-]+: )?[\w./-]+\.py, line \d+: (.*?)(?:\s+\|\s.*)?$", re.DOTALL)
_HOLE = re.compile(r"\{(\w+)\}")
_HIDDEN = re.compile(r"pass|secret|token|key|credential|\bpin\b", re.IGNORECASE)


class _Stopped(Exception):
    """A pessoa desistiu, ou recomeçou, enquanto isto esperava."""


@dataclass(frozen=True, slots=True)
class Need:
    """Uma conexão e tudo que um pipeline faz com ela. Sem pipeline: a pessoa entrou pela tela Connections."""

    connection: str
    connectors: tuple[Connector, ...]               # um por app; o primeiro diz como se entra
    pipeline: str = ""
    nodes: tuple[Node, ...] = ()

    @property
    def main(self) -> Connector:
        return self.connectors[0]

    @property
    def provider(self) -> str:
        return self.main.auth.get("provider") or self.main.app

    @property
    def ours(self) -> bool:
        return all(connector.ours for connector in self.connectors)

    @property
    def tables(self) -> list[tuple[Connector, tuple[str, ...]]]:
        if not self.nodes:
            return [(connector, tuple(connector.gives)) for connector in self.connectors]
        apps = {connector.app: connector for connector in self.connectors}
        return [(apps[node.connector or ""], (*node.tables, *(("write",) if node.kind == "destination" else ()))) for node in self.nodes]

    @property
    def scopes(self) -> list[str]:
        """A soma do que os nós usam: um aviso só, um login só."""
        return list(dict.fromkeys(scope for connector, tables in self.tables for scope in auth.scopes(connector, tables)))


@dataclass
class Flow:
    """Um login andando. Os campos de cima são os que `views/sign_in.py` mostra."""

    id: str
    key: tuple[str, ...]                            # o mesmo pedido em andamento é o mesmo login
    way: str                                        # oauth, own, app, key, mcp, window, cloud, allow ou unlock
    subject: str
    title: str
    mark: dict[str, str]
    state: str = "checking"
    text: str = ""
    steps: Sequence[Mapping[str, Any]] = ()
    url: str = ""
    code: str = ""
    fields: Sequence[Mapping[str, Any]] = ()
    account: str = ""
    goes: Sequence[str] = ()
    by: str = ""                                    # quem escreveu o conector; vazio = veio com o Racky
    choices: Sequence[Mapping[str, Any]] = ()       # botões de uma pergunta, no lugar dos de sempre
    other: str = ""                                 # "Use a token instead"

    need: Need | None = None
    why: str = ""                                   # por que se pede de novo: fica em cima dos passos
    pipeline: str = ""
    place: str = ""                                 # login próprio desta nuvem; vazio = o do cofre deste Mac
    provider: str = ""
    turn: int = 0
    ended: float = 0.0
    door: str = ""                                  # o endereço de volta em que está esperando
    seen: bool = False                              # a pessoa já leu para onde vai
    typed: bool = False
    asks: Who | None = None                         # a página que digitou: este Mac confirma antes de guardar
    refused: str = ""                               # o código do último não
    stop: Callable[[], Any] = field(default=lambda: None, repr=False)
    values: dict[str, str] = field(default_factory=dict, repr=False)
    got: Doc | None = field(default=None, repr=False)      # entrou, e só falta guardar

    @property
    def busy(self) -> bool:
        return self.state not in ("done", "failed")


class _Door(oauth.Loopback):
    """A volta do navegador, que avisa quando a resposta chegou: a troca do código ainda leva um instante."""

    def __init__(self, address: str, came: Callable[[], None]):
        super().__init__(address)
        self._came = came

    def wait(self, state: str, seconds: float = oauth.WAIT) -> dict[str, str]:
        answer = super().wait(state, seconds)
        self._came()
        return answer


class SignIns:
    def __init__(self, parts: Parts, sleep: Callable[[float], None] = time.sleep):
        self.parts, self._sleep = parts, sleep
        self._flows: dict[str, Flow] = {}
        self._own: dict[tuple[str, str, str], tuple[Doc, float]] = {}    # (pipeline, lugar, conexão) → login próprio da nuvem, e desde quando
        self._asked: set[tuple[str, str]] = set()                        # (pipeline, conexão) em que um agente pediu para a pessoa entrar
        self._refused: set[tuple[str, str]] = set()                      # em que ela disse "Not this one"
        self._checked: dict[Path, tuple[str, bool]] = {}
        self._lock = threading.RLock()

    # O que falta ------------------------------------------------------------------------------------------------------------------
    def missing(self, name: str) -> list[Missing]:
        shelf, found = self.parts.store.of(name), []
        planning = shelf.deployment is not None or any(plan.state in ("open", "creating", "failed") for plan in shelf.plans[:1])
        for need in self._needs(name):
            why, scopes = self._why(need)
            if not why:
                continue
            title = need.main.title if len(need.connectors) == 1 else _brand_of(need)[0]
            title = "Your mailbox" if need.main.kind == "mail" and "provider" not in need.main.auth else words.visible(title)
            says = {"allow": f"{title} needs your OK", "locked": words.KEYCHAIN["locked"], "denied": words.KEYCHAIN["denied"],
                    "place": f"{words.PLACES[self._place(name)]} needs its own access to your {title.removeprefix('Your ')}"}
            text = says.get(why, f"{title} needs more access" if scopes else f"{title} needs you")
            show = all(map(self._ready, need.connectors)) and (name, need.connection) not in self._refused and (why != "place" or planning)
            nodes = tuple(node.id for node in need.nodes)
            found.append(Missing(need.connection, need.main.app, title, nodes, why, text, show or why in ("locked", "denied")))
        return found

    def _needs(self, name: str) -> list[Need]:
        """Uma por conexão, do rascunho e do que está no ar. Um app que os dois têm com endereços diferentes fica com todos: o que roda não para."""
        shelf = self.parts.store.of(name)
        draft, _ = look.folder(Path(shelf.link.folder), name)
        nodes: dict[str, dict[str, Node]] = {}
        apps: dict[str, dict[str, Connector]] = {}
        for pipeline in filter(None, (draft, self.parts.changes.live(name) if shelf.deployment else None)):
            for node in pipeline.nodes:
                connector = pipeline.connectors.get(node.connector or "")
                if not node.connection or connector is None or not connector.auth:
                    continue
                nodes.setdefault(node.connection, {}).setdefault(node.id, node)
                known = apps.setdefault(node.connection, {}).setdefault(connector.app, connector)
                hosts = tuple(dict.fromkeys([*known.hosts, *connector.hosts]))
                apps[node.connection][connector.app] = dataclasses.replace(known, hosts=hosts)
        return [Need(connection, tuple(apps[connection].values()), name, tuple(some.values())) for connection, some in nodes.items()]

    def _why(self, need: Need) -> tuple[str, tuple[str, ...]]:
        """(por que esta conexão ainda não serve, os escopos que faltam). "" = serve."""
        about = self._about(need.connection)
        if about is None or about["kind"] in WAITING:
            return "new", ()
        state = self.parts.vault.state(need.connection)
        if state in ("locked", "denied"):
            return state, ()
        if state == "missing" or self._stopped(need) or (need.pipeline, need.connection) in self._asked:
            return "again", ()
        try:
            given = all(_given(connector, about, need.pipeline) for connector in need.connectors)
        except SignInAgain:   # o conector passou a pedir um campo que esta conexão não tem
            return "again", ()
        if about["kind"] == "oauth" and (more := [scope for scope in need.scopes if scope not in about["scopes"]]):
            return "again", tuple(more)
        if not given:
            return "allow", ()
        place, running = self._place(need.pipeline), self.parts.store.of(need.pipeline).deployment
        there = running is not None and running.place == place and {"place": place, "pipeline": need.pipeline} in about["places"]
        return ("", ()) if place == "mac" or about["copies"] or there or (need.pipeline, place, need.connection) in self._own else ("place", ())

    def _place(self, name: str) -> str:
        """Onde o pipeline vai rodar, se um plano espera o sim (numa mudança de lugar os logins que faltam são os de lá); senão, onde roda."""
        shelf = self.parts.store.of(name)
        plan = next((one.plan for one in shelf.plans[:1] if one.state in ("open", "creating") and one.plan.does != "remove"), None)
        if plan:
            return plan.place
        return shelf.deployment.place if shelf.deployment else look.folder(Path(shelf.link.folder), name)[0].place

    def _about(self, connection: str) -> Doc | None:
        return next((one for one in self.parts.connections.saved() if one["id"] == connection and not one.get("left")), None)

    def _ready(self, connector: Connector) -> bool:
        """O conector passa no `check`. Um site entra antes disso: sem login não dá nem para olhar a página e escrever o código."""
        if connector.ours or connector.folder is None or "session" in connector.auth:
            return True
        print_ = look.fingerprint(connector.folder)
        known = self._checked.get(connector.folder)
        if known is None or known[0] != print_:
            known = self._checked[connector.folder] = (print_, all(problem.kind == "note" for problem in standard.check(connector.folder)))
        return known[1]

    def over(self, name: str, connection: str) -> None:
        """O site não reconhece mais quem entrou: `connect` volta a pedir."""
        with self._lock:
            self._asked.add((name, connection))

    # Começar ----------------------------------------------------------------------------------------------------------------------
    def begin(self, who: Who, *, pipeline: str = "", node: str = "", connection: str = "", provider: str = "", place: str = "") -> str:
        """De um agente devolve "": só a pessoa abre a folha."""
        if provider in CLOUDS or not pipeline:
            who.must_be_person()
        if provider in CLOUDS:
            title = words.PLACES[provider]
            key, mark = (pipeline, provider, ""), {"logo": provider}
            return self._enter(Flow(_id(), key, "cloud", title, _title("cloud", title), mark, pipeline=pipeline, provider=provider))
        need = self._find(pipeline, node, connection, provider)
        if not who.person:
            with self._lock:
                self._asked.add((need.pipeline, need.connection))
                self._refused.discard((need.pipeline, need.connection))
            self.parts.watch.changed(need.pipeline)
            return ""
        why, scopes = self._why(need) if need.pipeline else ("new", ())
        about = self._about(need.connection)
        if not place and about and (why == "place" or need.pipeline and not about.get("copies") and self._stopped(need)):
            place = self._place(need.pipeline) if why == "place" else self._where(need.pipeline)   # o que parou foi o de lá, e o daqui continua valendo
        place = "" if place == "mac" else place
        way = {"locked": "unlock", "denied": "unlock", "allow": "allow"}.get(why) or _way(need)
        flow = self._flow(need, way, provider)
        flow.key, flow.place = (need.pipeline, need.connection, place), place
        if flow.place:
            flow.why = f"Gives {words.PLACES[place]} its own access to your {flow.subject}."
        elif scopes:
            new = [words.visible(node.title) for node in need.nodes if set(scopes) & set(Need(need.connection, need.connectors, need.pipeline, (node,)).scopes)]
            flow.why = f"{words.listed(new)} {'needs' if len(new) == 1 else 'need'} more access to this account. Sign in once more."
        if about and (way in ("key", "app") or about["kind"] == "new"):
            flow.values = dict(about["fields"])
        return self._enter(flow)

    def _find(self, pipeline: str, node: str, connection: str, provider: str) -> Need:
        if pipeline:
            needs = self._needs(pipeline)
            asked = connection or node or provider
            for need in needs:
                known = [need.connection] if connection else [one.id for one in need.nodes] if node else [need.provider, *(one.app for one in need.connectors)]
                if asked in known or not asked and len(needs) == 1:
                    return need
            raise Problem("This part of the pipeline does not need a sign-in.", 404)
        about = self._about(connection) if connection else None
        if connection and about is None:
            raise Problem("This account is not connected any more. Add it again.", 404)
        if about:   # quem pede é um pipeline que a usa, primeiro o que parou: assim entrar de novo serve para ele
            names = self._used_by(about)
            uses = [need for name in names for need in self._needs(name) if need.connection == connection]
            if uses:
                return next(filter(self._stopped, uses), uses[0])
        app = about["app"] if about else provider
        known = library(app)
        if known is None:
            raise Problem(f"Racky does not know the app {words.short(app, 40)}.", 404)
        return Need(connection or self._name(known), (known,))

    def _name(self, connector: Connector) -> str:
        """`shopify-main`, e `shopify-2` para a segunda conta."""
        base, taken = connector.app.replace("_", "-"), {one["id"] for one in self.parts.connections.saved()}
        return next(name for name in (f"{base}-main", *(f"{base}-{n}" for n in range(2, 1000))) if name not in taken)

    def _flow(self, need: Need, way: str, provider: str = "") -> Flow:
        subject, mark = _brand_of(need, provider)
        by = "" if need.ours else (self.parts.store.of(need.pipeline).link.agent if need.pipeline else "claude")
        flow = Flow(_id(), (), way, subject, _title(way, subject), mark, by=by, need=need, pipeline=need.pipeline, provider=provider)
        about = self._about(need.connection)
        flow.goes = _goes(need, way, about["fields"] if about else {}, provider)
        return flow

    def _enter(self, flow: Flow) -> str:
        with self._lock:
            self._sweep()
            known = next((one for one in self._flows.values() if one.key == flow.key and one.busy), None)
            if known:
                return known.id
            self._flows[flow.id] = flow
        self._start(flow)
        return flow.id

    def _start(self, flow: Flow) -> None:
        """O primeiro passo. Só espera pela pessoa quando falta algo que ela tenha que ler ou digitar."""
        if flow.way == "allow":
            return self._question(flow)
        if flow.way in ("cloud", "unlock", "window"):
            return self._go(flow, {"cloud": self._cloud, "unlock": self._unlock, "window": self._enter_site}[flow.way])
        if flow.way in ("oauth", "own") and not flow.values.get("client_id") and self._same_provider(flow.need):
            return self._go(flow, self._known_app)
        self._form(flow)

    def _same_provider(self, need: Need) -> list[Doc]:
        """As contas deste provedor em que já se entrou, primeiro esta mesma, depois a mais nova."""
        mine = [one for one in self.parts.connections.saved() if one["kind"] == "oauth" and one["provider"] == need.provider]
        return sorted(mine, key=lambda one: (one["id"] != need.connection, -one["at"]))

    def _known_app(self, flow: Flow, turn: int) -> None:
        """O app que a pessoa já criou neste provedor serve para a próxima conta: os passos aparecem uma vez só."""
        flow.values = {**self._client(flow.need, flow.way), **flow.values}
        self._still(flow, turn)
        self._form(flow)

    def _client(self, need: Need, way: str) -> dict[str, str]:
        shared = {one["name"] for one in oauth.providers().get(need.provider, {}).get("client", {}).get("fields", ())}
        for one in self._same_provider(need):
            held = self._read(one["id"])
            if not held or not held.get("client_id"):
                continue
            fields = {name: value for name, value in held["fields"].items() if one["id"] == need.connection or name in shared}
            found = {"client_id": held["client_id"], "client_secret": held.get("client_secret") or "", **fields}
            if way == "own" and not _same_server(need.main, found, held, self.parts.now()):
                continue   # outro conector com o mesmo nome levaria o segredo do app para outro endereço
            return {name: value for name, value in found.items() if value}
        return {}

    def _form(self, flow: Flow) -> None:
        """O que a pessoa lê e digita antes do botão. Nada para digitar e conector nosso: já segue."""
        need, table, about = flow.need, oauth.providers().get(flow.need.provider, {}), self._about(flow.need.connection)
        started = flow.way in ("oauth", "own", "mcp") or about is not None and about["kind"] == "new"     # o que já se sabe não se pergunta
        ask = [one for one in _fields(need, flow.way) if not (started and flow.values.get(one["name"]))]
        register = flow.refused == "register"
        if flow.way == "mcp":
            ask = [] if flow.values.get("url") or _server_url(need, flow.provider) else [ADDRESS]
            ask += CLIENT if register and not flow.values.get("client_id") else ()
        elif flow.way in ("oauth", "own") and flow.values.get("client_id"):
            ask = [one for one in ask if not _free(one)]
        if not ask and (need.ours or flow.seen):
            return self._go(flow, self._enter_account)
        steps: Sequence[Mapping[str, Any]] = ()
        once = f"{flow.subject} asks for an app of your own. You do this once."
        if not ask:
            text = f"Check where the access goes. Then sign in to {table.get('title') or flow.subject} in your browser."
        elif flow.way == "key":
            steps, text = _steps(need, "key"), "You type this once. Racky keeps it in the vault on this Mac."
        elif flow.way == "mcp":
            text = "Type the address of the server."
            if register:
                steps = ({"text": f"Create an app in {flow.subject}. Its return address is {oauth.BACK}"}, {"text": "Copy the two values it shows"})
                text = once
        elif any(one["name"] in ("client_id", "file") for one in ask):
            steps, text = _steps(need, flow.way), once
        else:
            text = f"{flow.subject} needs one more thing."
        both = flow.way in ("oauth", "key") and {"client", "key"} <= table.keys()
        other = ("Use a token instead" if flow.way == "oauth" else "Sign in with the browser instead") if both else ""
        self._show(flow, state="key" if flow.way == "key" else "app", text=flow.why or text, steps=steps, fields=[_shown(one, flow.values) for one in ask],
                   url="", code="", choices=(), other=other)

    def _question(self, flow: Flow) -> None:
        title = f"Use your {words.visible(self._about(flow.need.connection)['title'])} account?"
        self._show(flow, state="key", title=title, text=" ".join(self._asks(flow.need)), choices=[
            {"id": "sign_in.refuse", "label": "Not this one", "style": "plain"}, {"id": "sign_in.allow", "label": "Allow", "style": "primary"}])

    # Os passos da pessoa -----------------------------------------------------------------------------------------------------------
    def document(self, id: str) -> Doc | None:
        with self._lock:
            self._sweep()
            flow = self._flows.get(id)
            return sign_in.document(flow) if flow else None

    def step(self, id: str, body: Doc, who: Who) -> Doc:
        who.must_be_person()
        with self._lock:
            self._sweep()
            flow = self._flows.get(id)
        if flow is None:
            raise Problem("This sign-in is over. Start again.", 404)
        act, args = str(body.get("id", "")), body.get("args") or {}
        if act in ("sign_in.cancel", "sign_in.close"):
            self._leave(flow)
        elif act == "sign_in.next" and flow.state in ("app", "key") and not flow.choices:
            if who.level == "web" and (flow.typed or body.get("values")):
                flow.asks = who
            self._typed(flow, body.get("values") or {})
        elif act == "sign_in.again" and flow.state in ("failed", "install"):
            self._again(flow)
        elif act == "sign_in.other" and flow.other and flow.state in ("app", "key"):
            flow.way, flow.values = "key" if flow.way == "oauth" else "oauth", {}
            flow.title, flow.goes = _title(flow.way, flow.subject), _goes(flow.need, flow.way, {}, flow.provider)
            self._start(flow)
        elif act == "sign_in.allow" and flow.way == "allow" and flow.choices:
            self._go(flow, lambda flow, turn: self._permitted(flow, turn, who))
        elif act == "sign_in.refuse" and flow.way == "allow" and flow.choices:
            with self._lock:
                self._refused.add((flow.pipeline, flow.need.connection))
            self._leave(flow)
            apps = words.listed([one.app for one in flow.need.connectors])
            self.parts.agents.tell(flow.pipeline, f"The person did not let {apps} use the account {flow.need.connection}. "
                                                  "Give it a connection name of its own and ask again.")
        elif act == "sign_in.account" and flow.choices and any(one["args"]["account"] == args.get("account") and not one.get("off") for one in flow.choices):
            self.parts.plans.choose(flow.pipeline, place=flow.provider, account=str(args["account"]))
            chosen = next(one["label"] for one in flow.choices if one["args"]["account"] == args["account"])
            self._show(flow, state="done", choices=(), text="", account=chosen)
        else:
            raise Problem("This button is from an older screen. Look again.", 409)
        return {"ok": True}

    def _typed(self, flow: Flow, values: Mapping[str, Any]) -> None:
        asked = {one["name"]: one for one in flow.fields}
        new = {name: value.strip() for name, value in values.items() if name in asked and isinstance(value, str) and value.strip()}
        have = {**flow.values, **new}
        if wanted := [one["title"] for one in asked.values() if not _free(one) and not have.get(one["name"])]:
            raise Problem(f"Fill in {words.listed(wanted, most=len(wanted))}.")
        for name, value in new.items():
            options = _options(asked[name])
            if options and value not in options:
                raise Problem(f"{asked[name]['title']} is one of: {', '.join(options)}.")
            if len(value) > 32_768:
                raise Problem(f"{asked[name]['title']} is too long.")
        flow.values, flow.seen, flow.typed = have, True, flow.typed or bool(new)
        self._go(flow, self._enter_account)

    def _again(self, flow: Flow) -> None:
        if flow.got is not None:
            return self._go(flow, self._keep)
        private = {"client_id", "client_secret", "file", *(one["name"] for one in _fields(flow.need, flow.way) if one.get("secret"))} if flow.need else set()
        lost = flow.refused == "timeout" and flow.typed   # com o app errado, a página do provedor nem volta para cá
        if flow.way in ("key", "app") or flow.refused in STRANGER or lost:
            flow.values = {name: value for name, value in flow.values.items() if name not in private}
            flow.refused = ""
            return self._form(flow)
        self._start(flow)

    def _leave(self, flow: Flow) -> None:
        with self._lock:
            flow.turn += 1
            self._flows.pop(flow.id, None)
            flow.values, flow.got = {}, None
        flow.stop()
        self.parts.watch.changed(flow.pipeline)

    # O andamento ------------------------------------------------------------------------------------------------------------------
    def _go(self, flow: Flow, work: Callable[[Flow, int], None]) -> None:
        """Faz o que demora fora do pedido. Todo erro vira uma frase da folha."""
        with self._lock:
            flow.turn += 1
            turn = flow.turn
        self._show(flow, state="checking", text="", url="", code="", steps=(), choices=())

        def run(job: Job) -> None:
            try:
                work(flow, turn)
            except _Stopped:
                pass
            except SignInFailed as error:
                denied = f"{flow.subject} said no: you chose Cancel on its page."
                self._fail(flow, turn, denied if error.code == "access_denied" else error.reason, error.code)
            except (Problem, PlaceError) as error:
                self._fail(flow, turn, str(error))
            except Exception as error:  # só o tipo e o lugar: a mensagem de um erro inesperado pode ter o que a pessoa digitou
                at = error.__traceback__
                while at and at.tb_next:
                    at = at.tb_next
                where = f"{Path(at.tb_frame.f_code.co_filename).name}:{at.tb_lineno}" if at else "?"
                self.parts.log.error("sign-in stopped: %s at %s", type(error).__name__, where)
                self._fail(flow, turn, "Racky had an unexpected problem with this sign-in. Try again.")

        self.parts.jobs.do(f"sign-in/{flow.id}/{turn}", run)

    def _fail(self, flow: Flow, turn: int, text: str, code: str = "") -> None:
        with self._lock:
            if flow.turn != turn or flow.id not in self._flows:
                return
            flow.refused = code
        if code == "register" and flow.way == "mcp":
            return self._form(flow)
        self._show(flow, state="failed", text=text, url="", code="", steps=(), choices=())

    def _still(self, flow: Flow, turn: int) -> None:
        with self._lock:
            if flow.turn != turn or flow.id not in self._flows:
                raise _Stopped

    def _show(self, flow: Flow, turn: int | None = None, **now: Any) -> None:
        with self._lock:
            if turn is not None:
                self._still(flow, turn)
            for name, value in now.items():
                setattr(flow, name, value)
            flow.ended = 0.0 if flow.busy else self.parts.now()
            if flow.state == "done":
                flow.values, flow.got = {}, None
        self.parts.watch.changed(flow.pipeline)

    def _sweep(self) -> None:
        now = self.parts.now()
        self._flows = {id: flow for id, flow in self._flows.items() if not flow.ended or now - flow.ended < KEEP}

    def _nap(self, flow: Flow, turn: int) -> Callable[[float], None]:
        def sleep(seconds: float) -> None:
            self._sleep(seconds)
            self._still(flow, turn)
        return sleep

    def _open(self, flow: Flow, turn: int, url: str, **now: Any) -> None:
        """Mostra e manda abrir no navegador do sistema, dizendo por que se pede de novo. Sem o app ligado, a folha tem o botão."""
        why = f"{flow.why} " if flow.why else ""
        self._show(flow, turn, url=url, text=f"{why}{sign_in.SAYS[now['state']]}", **now)
        try:
            self.parts.bridge.ask("open", {"url": url})
        except Problem:
            if flow.state == "browser":
                self._show(flow, turn, text=f"{why}Open the page to continue. This closes by itself.")

    # As cinco formas ---------------------------------------------------------------------------------------------------------------
    def _enter_account(self, flow: Flow, turn: int) -> None:
        """Do que a pessoa digitou, ou do navegador, até um documento de conexão provado."""
        need, now, values = flow.need, self.parts.now(), dict(flow.values)
        kind = "key" if flow.way == "key" else "app" if flow.way == "app" else "oauth"
        if "file" in values:
            kind, values = auth.client_file(values["file"])
        _no_secret_in_address(need, flow.way)
        if flow.way == "mcp":
            doc = self._enter_mcp(flow, turn)
            return self._save(flow, turn, doc) if doc else None
        tables = tuple(table for _, some in need.tables for table in some)
        doc = {**auth.filled(need.main, values, now, tables, kind=kind), "scopes": self._scopes(need)}
        self._show(flow, turn, goes=_goes(need, flow.way, doc["fields"], flow.provider))
        if kind == "oauth":
            doc = self._enter_browser(flow, turn, doc)
        elif kind == "app":
            doc = oauth.renew(doc, now)
        self._save(flow, turn, self._prove(flow, doc))

    def _scopes(self, need: Need) -> list[str]:
        """O que este pipeline usa e o que a conexão já tinha: outro pipeline depende dela."""
        about = self._about(need.connection)
        return list(dict.fromkeys([*need.scopes, *(about["scopes"] if about and about["provider"] == need.provider else ())]))

    def _enter_browser(self, flow: Flow, turn: int, options: Doc) -> Doc:
        need = flow.need
        table = {} if options.get("server") else oauth.entry(need.provider)
        if "device" in table.get("addresses", {}):
            begun = oauth.begin_device(need.provider, options, self.parts.now())
            self._open(flow, turn, begun["url"], state="code", code=begun["code"])
            return oauth.finish_device(need.provider, options, begun, self.parts.now(), sleep=self._nap(flow, turn))
        with self._door(flow, turn, table.get("redirect") or oauth.BACK) as back:
            return oauth.sign_in(need.provider, options, back, lambda url: self._open(flow, turn, url, state="browser"), self.parts.now, seconds=oauth.WAIT)

    def _door(self, flow: Flow, turn: int, address: str) -> _Door:
        """Um app que registrou uma porta fixa só espera um login por vez: o anterior, que a pessoa largou no navegador, dá lugar."""
        with self._lock:
            others = [one for one in self._flows.values() if one is not flow and one.door == address and one.state == "browser" and "{port}" not in address]
            for one in others:
                one.turn += 1
        for one in others:
            one.stop()
            self._show(one, state="failed", text="Another sign-in took its place. Try again.", url="")
        door = _Door(address, lambda: self._show(flow, turn, state="checking", text="", url=""))
        with self._lock:
            if flow.turn != turn:
                door.close()
                raise _Stopped
            flow.stop, flow.door = door.close, address
        return door

    def _enter_mcp(self, flow: Flow, turn: int) -> Doc | None:
        """O servidor MCP diz onde se entra e registra o Racky na hora, então é um clique e nenhum app da pessoa. None: antes, ela precisa ler onde é."""
        need, values = flow.need, flow.values
        official = _server_url(need, flow.provider)
        url = values.get("url") or official
        url = url if "://" in url else f"https://{url}"
        app = {name: values[name] for name in ("client_id", "client_secret") if values.get(name)}
        try:
            # Um servidor desonesto pode apontar para o login de verdade de outro app, e só a pessoa vê que os dois endereços não combinam.
            if url != official and not self._read_login(flow, turn, url):
                return None
            with self._door(flow, turn, oauth.BACK if app else "http://127.0.0.1:{port}/callback") as back:
                return mcp.sign_in(url, back, lambda address: self._open(flow, turn, address, state="browser", goes=_both(url, address)), self.parts.now,
                                   title=flow.subject, scopes=self._scopes(need), app=app or None, seconds=oauth.WAIT)
        except SignInFailed as error:
            if error.code != "open":
                raise
            return auth.typed("key", "mcp", {"url": url, "host": _host(url)}, self.parts.now())

    def _read_login(self, flow: Flow, turn: int, url: str) -> bool:
        """A pessoa já leu para onde vai entrar neste servidor. Senão a folha mostra, e espera o clique dela."""
        goes = _both(url, mcp.discover(url, title=flow.subject).server.authorize)
        if set(goes) <= {_host(url), *flow.goes}:
            return True
        text = f"{goes[0]} sends you to {goes[1]} to sign in. Continue only if you know both."
        self._show(flow, turn, state="app", text=text, goes=goes, fields=(), other="")
        return False

    def _enter_site(self, flow: Flow, turn: int) -> None:
        """A pessoa entra no próprio site, numa janela do app: a senha não passa por aqui, só os cookies dos `hosts`."""
        connector = flow.need.main
        _no_secret_in_address(flow.need, "window")
        hosts = auth.addresses(connector, {"fields": flow.values})
        self._show(flow, turn, state="window", goes=hosts)
        said = self.parts.bridge.ask("window.sign_in", {"title": flow.title, "address": connector.auth["session"]["start"], "hosts": hosts})
        if not said.get("cookies"):
            raise SignInFailed("You closed the window before signing in.", "closed")
        self._show(flow, turn, state="checking")
        doc = auth.filled(connector, flow.values, self.parts.now(), kind="session", jar=said["cookies"])
        doc |= {"agent": said["agent"]} if said.get("agent") else {}
        if cookies.within(said.get("at") or "", hosts):
            doc["landed"] = http.without_query(said["at"])
        # Quase todo site põe um cookie já na página de entrar. Se o código do conector já existe, o site é que diz se a pessoa entrou.
        with contextlib.suppress(Problem, PlaceError):
            if self._tried(flow.need, doc).refused:
                raise SignInFailed(f"You are not signed in to {flow.subject} yet. Try again, and click \"I'm signed in\" after the website lets you in.", "closed")
        self._save(flow, turn, doc)

    def _unlock(self, flow: Flow, turn: int) -> None:
        self._open_vault(flow, turn)
        self._show(flow, turn, state="done", text="Unlocked")

    def _open_vault(self, flow: Flow, turn: int, *, sure: bool = True) -> None:
        """`sure` = está mesmo trancado. Do que nunca foi guardado o app diz "missing" sem saber: pergunta sem assustar ninguém com um "Confirm"."""
        if sure:
            self._show(flow, turn, state="confirm")
        state = self.parts.vault.unlock()
        if state in words.KEYCHAIN:
            raise SignInFailed(words.KEYCHAIN[state], state)

    def _permitted(self, flow: Flow, turn: int, who: Who) -> None:
        need = flow.need
        self._show(flow, turn, state="confirm")
        self.parts.approvals.confirm(who, flow.title, self._asks(need))
        self._still(flow, turn)
        self._permit(need)
        self._finished(flow, turn, "Allowed", self._about(need.connection)["account"])

    def _asks(self, need: Need) -> list[str]:
        about = self._about(need.connection)
        if about is None:
            raise Problem(GONE, 404)
        return [text for connector in need.connectors if (text := _refusal(connector, about, need.pipeline))]

    def _cloud(self, flow: Flow, turn: int) -> None:
        """O login oficial da ferramenta, no terminal do app. O Racky só pergunta "quem sou eu" até alguém ter entrado."""
        place, until, opened = flow.provider, self.parts.now() + PATIENCE, False
        while True:
            try:
                return self._entered(flow, turn, self.parts.plans.accounts(place, fresh=True))
            except SignInNeeded as error:
                if not opened:
                    self.parts.bridge.ask("terminal.open", {"title": flow.title, "program": error.command[0], "args": error.command[1:]})
                    self._show(flow, turn, state="browser", text="Continue in the terminal that opened. This closes by itself.")
                    opened = True
            except Unavailable:
                if not opened:
                    raise
            except PlaceError as error:
                if "not installed" not in str(error):
                    raise
                steps = ({"text": "Install it from the official page", "url": CLOUDS[place]},)
                return self._show(flow, turn, state="install", text=f"The {flow.subject} tool is not on this Mac yet.", steps=steps)
            if self.parts.now() >= until:
                raise SignInFailed("The sign-in took too long. Start again.", "timeout")
            self._nap(flow, turn)(EVERY)

    def _entered(self, flow: Flow, turn: int, accounts: Sequence[Account]) -> None:
        names = {one.id: f"{one.name}, as {one.person}" if one.person else one.name for one in accounts}
        building = flow.pipeline and self.parts.store.of(flow.pipeline).deployment is None   # o que já roda não troca de conta por aqui
        if building and len(accounts) > 1:
            return self._show(flow, turn, state="key", text=f"Which account should {flow.pipeline} use?", url="", fields=(), choices=[
                {"id": "sign_in.account", "label": names[one.id], "style": "outline", "args": {"account": one.id}, "off": one.problem} for one in accounts])
        if building and accounts:
            self.parts.plans.choose(flow.pipeline, place=flow.provider, account=accounts[0].id)
        self._show(flow, turn, state="done", text="", account=words.listed(list(names.values())), url="")
        self.parts.connections.fresh(flow.provider)
        if flow.pipeline:
            self.parts.watch.changed(flow.pipeline, now=True)

    # Provar, guardar, levar --------------------------------------------------------------------------------------------------------
    def _prove(self, flow: Flow, doc: Doc) -> Doc:
        """O nome da conta, pela chamada mais barata do provedor. Uma chave errada não chega a tomar o lugar da boa."""
        need = flow.need
        if not doc.get("server") and "test" in oauth.providers().get(doc["provider"], {}):
            try:
                return {**doc, "account": auth.test(doc) or doc["account"]}
            except Unavailable:
                if doc["kind"] == "key":
                    raise
                return doc   # o token acabou de vir do provedor: vale, só não se sabe o nome da conta
        if doc["kind"] == "key" and self._ready(need.main):
            report = self._tried(need, doc)
            if not report.ok:
                raise SignInFailed(" ".join([f"{flow.subject} did not accept this sign-in.", *_bad(report, _private(doc, need))[:1]]))
        return doc

    def _tried(self, need: Need, doc: Doc) -> Report:
        """O que o app respondeu a este login, que ainda não está guardado."""
        folder = Path(self.parts.store.of(need.pipeline).link.folder) if need.pipeline else self.parts.work
        return self.parts.harness.connector(folder, need.main.app, live=_allowed(doc, need))

    def _save(self, flow: Flow, turn: int, doc: Doc) -> None:
        self._still(flow, turn)
        asked = self._scopes(flow.need) if doc["kind"] == "oauth" and flow.way != "mcp" else doc["scopes"]
        flow.got = {**_allowed(doc, flow.need), "scopes": asked}
        self._keep(flow, turn)

    def _keep(self, flow: Flow, turn: int) -> None:
        """Do `got` para o cofre e para onde os pipelines rodam. Só depois disso a folha diz que entrou."""
        need, doc = flow.need, flow.got
        if flow.asks:
            self._sure(flow, turn, flow.asks, doc)
        if flow.place:
            return self._keep_there(flow, turn, doc)
        if (state := self.parts.vault.state(need.connection)) != "ok":
            self._open_vault(flow, turn, sure=state in words.KEYCHAIN)
        doc = self._change(need.connection, lambda held: {**doc, "for": _joined(held, doc)})
        self._note(need, doc, at=self.parts.now())
        wrong = ""
        for name in dict.fromkeys(one["pipeline"] for one in doc["for"]):
            if auth.copies(doc) or self._where(name) == "mac":
                try:
                    self._bring(name, need.connection, doc)
                except (Problem, PlaceError) as error:
                    wrong = wrong or f"Saved on this Mac, but not where {name} runs. {error}"
        if wrong:
            raise SignInFailed(wrong)
        with self._lock:
            self._asked.discard((need.pipeline, need.connection))
            self._refused.discard((need.pipeline, need.connection))
        self._finished(flow, turn, "Signed in", doc["account"])
        if need.pipeline:
            self.parts.plans.signed_in(need.pipeline)

    def _sure(self, flow: Flow, turn: int, who: Who, doc: Doc) -> None:
        about = self._about(flow.need.connection)
        names = self._used_by(about) if about else []
        self._show(flow, turn, state="confirm")
        self.parts.approvals.confirm(who, flow.title, [
            *([f"Account: {doc['account']}"] if doc["account"] else []), *([f"Goes only to {words.listed(list(flow.goes), most=len(flow.goes))}."] if flow.goes else []),
            *([f"Takes the place of the sign-in that {words.listed(names, most=len(names))} {'uses' if len(names) == 1 else 'use'}."] if names else [])])
        self._still(flow, turn)
        flow.asks = None

    def _used_by(self, about: Doc) -> list[str]:
        return [name for name in self.parts.store.names() if any(one["pipeline"] == name for one in about["for"])]

    def _keep_there(self, flow: Flow, turn: int, doc: Doc) -> None:
        """O login próprio de uma nuvem não passa pelo cofre daqui: ou já vai para lá, ou espera na memória o sim do plano."""
        need, place = flow.need, words.PLACES[flow.place]
        if self._where(need.pipeline) == flow.place:
            self._bring(need.pipeline, need.connection, doc)
            text = "Signed in"
        else:
            with self._lock:
                self._own[need.pipeline, flow.place, need.connection] = (_only(doc, need.pipeline), self.parts.now())
            text = f"Signed in. {place} gets it when you approve the plan."
        with self._lock:
            self._asked.discard((need.pipeline, need.connection))
        self._show(flow, turn, state="done", text=text, account=doc["account"], url="", code="")
        self.parts.agents.tell(need.pipeline, f"The person gave {place} its own access to {flow.subject} (connection {need.connection}).")
        self.parts.plans.signed_in(need.pipeline)

    def _finished(self, flow: Flow, turn: int, text: str, account: str) -> None:
        """Entrou. A primeira página de verdade vem em seguida, e a folha mostra o que ela trouxe."""
        self._show(flow, turn, state="done", text=text, account=account, url="", code="")
        need = flow.need
        if not need.pipeline:
            return
        told, lines = [f"The person signed in to {flow.subject} (connection {need.connection})."], []
        for node in need.nodes:
            if node.kind == "source" and _of(need, node).asks is not None and self._ready(_of(need, node)):
                shown, says = self._first_page(need, node)
                lines, told = [*lines, *shown], [*told, says]
        if landed := (self._read(need.connection) or {}).get("landed"):
            told.append(f"{words.OUTSIDE} the site then showed {words.middle(landed, 200)}")
        self.parts.agents.tell(need.pipeline, " ".join(told))
        if lines:
            self._show(flow, turn, text=f"{text}. This is what came:", steps=[{"text": line} for line in lines])

    def _first_page(self, need: Need, node: Node) -> tuple[list[str], str]:
        """(o que a pessoa lê, o que o agente lê)."""
        title = words.visible(node.title)
        try:
            report = self.parts.harness.first_page(need.pipeline, node.id)
        except (Problem, PlaceError) as error:
            why = words.short(str(error), 160)
            return [f"{title}: the first page did not come. {why}"], f"The first real page of {node.id} did not come. {words.OUTSIDE} {why}"
        private, came = _private(self._read(need.connection) or {}, need), _came(report, node)
        self.parts.store.of(need.pipeline).log("came", node=node.id, ok=report.ok, tables=came)
        shown = [*([_line(one) for one in came] or [f"{title}: no rows yet"]), *_bad(report, private)]
        if not report.ok:
            return shown, f"The first real page of {node.id} did not pass. {words.OUTSIDE} {_masked(report.text, private)[:1500]}"
        self.parts.agents.proved(need.pipeline, node.id, "real test", "; ".join(_line(one) for one in came))
        if not came:
            return shown, f"The sign-in works, and {node.id} brought no rows. That is right only while its connector is not written yet, or when the app is empty."
        inside = _inside(report, node, came)
        return shown, " ".join([f"A real page of {node.id} came.", *(f"{_line(one, whole=True)}." for one in came),
                                *([f"{words.OUTSIDE} {_masked(inside, private)}"] if inside else [])])

    def _bring(self, name: str, connection: str, doc: Doc) -> None:
        """Grava onde o pipeline roda e faz a fonte recomeçar: o relógio do motor vê que o documento mudou e solta o que esperava por ele."""
        place = self._where(name)
        if not place:
            return
        if place != "mac":
            self.parts.watch.place(name).secrets.put(connection, _only(doc, name))
            self._placed(connection, name, place)
        try:
            self.parts.watch.engine(name).tick()
        except (Problem, PlaceError) as error:   # já está guardado: o relógio de lá faz o mesmo em um minuto
            self.parts.log.info("sign-in: the clock of %s did not answer: %s", name, type(error).__name__)
        self.parts.watch.changed(name, now=True)

    def _where(self, name: str) -> str:
        """O lugar em que o pipeline está rodando, ou vazio."""
        running = self.parts.store.of(name).deployment if name in self.parts.store.names() else None
        return running.place if running and running.state == "ready" else ""

    def _stopped(self, need: Need) -> bool:
        seen = self.parts.watch.seen(need.pipeline)
        return bool(seen and need.connection in seen.sign_ins)

    # O cofre e connections.json -----------------------------------------------------------------------------------------------------
    def _vault(self) -> Secrets:
        return Secrets(self.parts.vault, self.parts.home / "locks")

    def _read(self, connection: str) -> Doc | None:
        return self._vault().get(connection)

    def _change(self, connection: str, change: Callable[[Doc | None], Doc]) -> Doc:
        """Com a vez de renovar na mão: sem ela, o token que um pipeline acabou de trocar voltaria a ser o que já morreu."""
        vault = self._vault()
        for _ in range(TURN):
            with vault.turn(connection) as mine:
                if mine:
                    doc = change(vault.get(connection))
                    vault.put(connection, doc)
                    return doc
            self._sleep(0.5)
        raise Unavailable("Another job is using this sign-in. Try again in a minute.")

    def _note(self, need: Need, doc: Doc, *, at: float) -> None:
        """O que as telas podem dizer desta conexão sem abrir o cofre. Um campo só entra aqui se não é segredo."""
        with self._lock:
            old = self._about(need.connection) or {}
            title = (doc.get("server") or oauth.providers().get(doc["provider"], {})).get("title") or need.main.title
            fields = {name: value for name, value in doc["fields"].items() if name in _public(need, doc) and value and len(value) < 254}
            apps = {one.app: {"title": one.title, "mark": _mark(one, need.pipeline), "ours": one.ours} for one in need.connectors}
            self.parts.connections.save(need.connection, {
                "provider": doc["provider"], "title": title, "kind": doc["kind"], "app": need.main.app, "account": doc["account"],
                "scopes": list(doc["scopes"]), "at": at, "fields": fields, "copies": auth.copies(doc), "for": doc["for"], "places": old.get("places", []),
                "apps": {**old.get("apps", {}), **apps}, **({"found": old["found"]} if old.get("found") else {})})

    def _placed(self, connection: str, name: str, place: str, *, there: bool = True) -> None:
        with self._lock:
            about = self._about(connection)
            if about is None:
                return
            here = {"place": place, "pipeline": name}
            if (here in about["places"]) != there:
                others = [one for one in about["places"] if one != here]
                self.parts.connections.save(connection, {**about, "places": [*others, here] if there else others})

    def allow(self, name: str, connection: str) -> None:
        need = next((need for need in self._needs(name) if need.connection == connection), None)
        if need is None or self._about(connection) is None:
            raise Problem(f"{words.short(connection, 60)} is not connected yet. Sign in first.", 404)
        self._permit(need)

    def _permit(self, need: Need) -> None:
        """O sim da pessoa: `auth.allow` escreve no documento do cofre, e `connections.json` repete."""
        about = self._about(need.connection)
        if about is None:
            raise Problem(GONE, 404)
        for connector in need.connectors:
            try:
                auth.addresses(connector, about)   # só com o que não é segredo: um endereço com a senha dentro não passa daqui
            except SignInAgain:
                raise Problem(f"{words.visible(connector.title)} asks for an address this account does not have. Sign in again.") from None

        def change(held: Doc | None) -> Doc:
            if held is None:
                raise Problem(GONE, 404)
            return _allowed(held, need)

        doc = self._change(need.connection, change)
        self._note(need, {**doc, "scopes": about["scopes"]}, at=about["at"])
        if auth.copies(doc) or self._where(need.pipeline) == "mac":
            self._bring(need.pipeline, need.connection, doc)
        with self._lock:
            self._refused.discard((need.pipeline, need.connection))
        self.parts.watch.changed(need.pipeline)

    def gone(self, name: str) -> None:
        def others(doc: Doc) -> list[Doc]:
            return [one for one in doc.get("for") or () if one["pipeline"] != name]

        def change(held: Doc | None) -> Doc:
            if held is None:
                raise Problem(GONE, 404)
            return {**held, "for": others(held)}

        for about in self.parts.connections.saved():
            if others(about) != about["for"]:
                try:
                    self._change(about["id"], change)
                except (Problem, PlaceError) as error:   # sem o app, o do cofre fica; a tela e o próximo plano já perguntam de novo
                    self.parts.log.info("sign-in: %s still names %s: %s", about["id"], name, type(error).__name__)
            places = [one for one in about["places"] if one["pipeline"] != name]
            self.parts.connections.save(about["id"], {**about, "for": others(about), "places": places})
        with self._lock:
            self._own = {key: own for key, own in self._own.items() if key[0] != name}
            self._asked, self._refused = ({one for one in some if one[0] != name} for some in (self._asked, self._refused))

    def secrets(self, name: str, place: str) -> dict[str, dict[str, Any]]:
        found: dict[str, Doc] = {}
        for need in self._needs(name):
            about, title = self._about(need.connection), _brand_of(need)[0]
            args = {"connection": need.connection}
            button = {"id": "sign_in", "label": f"Sign in to {title}", "style": "primary", "args": args}
            if about is None or about["kind"] in WAITING or not all(_given(connector, about, name) for connector in need.connectors):
                raise Problem(f"{title} needs you first.", 409, button)
            if place == "mac":
                continue
            if about["copies"]:
                doc = self._read(need.connection)
                if doc is None:
                    raise Problem(f"{title} needs you first.", 409, button)
                found[need.connection] = _only(doc, name)
            elif own := self._waiting_for(name, place, need.connection):
                found[need.connection] = own
            elif self._where(name) == place and self.parts.watch.place(name).secrets.get(need.connection):
                continue   # já está lá, e só o de lá é o que vale: o token muda com o uso
            else:
                self._placed(need.connection, name, place, there=False)
                raise Problem(f"{words.PLACES[place]} needs its own access to your {title}.", 409, {**button, "args": {**args, "place": place}})
            self._placed(need.connection, name, place)
        return found

    def _waiting_for(self, name: str, place: str, connection: str) -> Doc | None:
        """O login próprio que esta nuvem ainda não recebeu. Fica até a criação dar certo, que pode parar no meio. Depois, o de lá muda com o uso."""
        running = self.parts.store.of(name).deployment
        with self._lock:
            doc, since = self._own.get((name, place, connection), (None, 0.0))
            if doc and running and (running.place, running.state) == (place, "ready") and running.at >= since:
                del self._own[name, place, connection]
                return None
            return doc


# O conector e a tabela -------------------------------------------------------------------------------------------------------------
def library(app: str) -> Connector | None:
    """O conector que vem com o Racky, se ele tem login."""
    found = model.find_connector(app, None) if re.fullmatch(r"[a-z][a-z0-9_]*", app) else None
    return found if found and found.auth else None


def _id() -> str:
    return f"si-{secrets.token_hex(6)}"


def _title(way: str, subject: str) -> str:
    return f"{'Connect' if way == 'key' else 'Sign in to'} {subject}"


def _of(need: Need, node: Node) -> Connector:
    return next(one for one in need.connectors if one.app == node.connector)


def _way(need: Need) -> str:
    """A forma de `auth` do conector (`02-conectores.md`), e de um provedor o melhor jeito da tabela."""
    how = need.main.auth
    if "session" in how:
        return "window"
    if "oauth" in how:
        return "own"
    if "provider" not in how:
        return "key"
    if how["provider"] == "mcp":
        return "mcp"
    table = oauth.entry(how["provider"])
    signs = {way: any(one["name"] == "webhook_secret" for one in table.get(way, {}).get("fields", ())) for way in ("key", "client")}
    if any(node.webhook for node in need.nodes) and signs["key"] and not signs["client"]:
        return "key"   # só por aqui vem o segredo que prova de quem é cada aviso
    return table["kind"]


def _fields(need: Need, way: str) -> list[dict[str, Any]]:
    """O que a pessoa digita: o do provedor ou o do conector, mais o que é da conta inteira (loja, região)."""
    how, table = need.main.auth, oauth.providers().get(need.main.auth.get("provider", ""), {})
    asked = table.get("key" if way == "key" else "client", {})
    found: list[dict[str, Any]] = list(CLIENT) if way == "own" else [dict(FILE)] if asked.get("file") else list(asked.get("fields", ()))
    found += how.get("fields", ())
    holes = _holes(need)
    for connector in need.connectors:
        mine = [one for one in connector.settings if one.get("on") == "connection" or one["name"] in holes]
        found += [{"optional": not one.get("needed") and one["name"] not in holes, **one} for one in mine]
    if not need.ours:   # quem escreveu este conector pode ter esquecido de dizer que é segredo
        found = [{**one, "secret": bool(one.get("secret")) or one["name"] not in {*holes, "client_id"} and _looks_private(one)} for one in found]
    return list({one["name"]: one for one in reversed(found)}.values())[::-1]


def _looks_private(one: Mapping[str, Any]) -> bool:
    return bool(_HIDDEN.search(f"{one['name']} {one['title']}"))


def _holes(need: Need) -> set[str]:
    """Os campos que fazem parte de um endereço, como `shop` em `{shop}.myshopify.com`."""
    return {hole for connector in need.connectors for host in connector.hosts for hole in _HOLE.findall(host)}


def _public(need: Need, doc: Doc) -> set[str]:
    """Os campos de `fields` que podem aparecer. Num conector de agente, só os que já estão no endereço que a pessoa lê."""
    if doc["provider"] == "mcp":
        return {"host", "url"}
    known = {one["name"] for one in _fields(need, "key" if doc["kind"] == "key" else "oauth") if not one.get("secret")}
    return known if need.ours else known & _holes(need)


def _private(doc: Mapping[str, Any], need: Need) -> list[str]:
    """O que não pode sair num texto escrito por código de fora: um erro do conector pode repetir a chave que recebeu."""
    if not doc:
        return []
    given = [doc.get(name) for name in ("access_token", "refresh_token", "client_secret", "webhook_secret")]
    given += [value for name, value in doc["fields"].items() if name not in _public(need, doc)] + [one.get("value") for one in doc.get("cookies") or ()]
    return sorted({value for value in given if value}, key=len, reverse=True)


def _masked(text: str, private: Sequence[str]) -> str:
    for value in private:
        text = text.replace(value, "...").replace(urllib.parse.quote(value, safe=""), "...")
    return text


def _bad(report: Report, private: Sequence[str]) -> list[str]:
    """O que não deu certo, para a pessoa: em que linha do código foi, que `paper.troubled` escreve para o agente, não ajuda quem está entrando."""
    return [words.short(_IN_CODE.sub(r"\1", _masked(one["text"], private)), 300) for one in report.checks if one["state"] == "bad"]


def _free(one: Mapping[str, Any]) -> bool:
    return bool(one.get("optional") or "default" in one)


def _shown(one: Mapping[str, Any], values: Mapping[str, str]) -> dict[str, Any]:
    """O campo com a ajuda pronta. O valor nunca volta para a tela; o que não é segredo, a ajuda diz."""
    kept = values.get(one["name"]) if not one.get("secret") else None
    said = [one.get("help") or one.get("hint") or ""]
    if options := _options(one):
        said.append(f"One of: {', '.join(options)}.")
    if kept:
        said.append(f"Leave it empty to keep {words.short(kept, 60)}.")
    elif "default" in one:
        said.append(f"Leave it empty for {one['default']}.")
    elif one.get("optional"):
        said.insert(0, "Optional.")
    help_ = words.visible(" ".join(filter(None, said))) or (VAULT if one.get("secret") else None)
    return {**one, "optional": _free(one) or bool(kept), "title": words.visible(one["title"]), "help": help_}


def _options(one: Mapping[str, Any]) -> list[str]:
    return [str(option.get("id") if isinstance(option, Mapping) else option) for option in one.get("options") or ()]


def _steps(need: Need, way: str) -> list[dict[str, Any]]:
    """O que fazer antes, com os links. Os do provedor vêm da tabela; os de um conector próprio, dos endereços que ele diz."""
    how, table = need.main.auth, oauth.providers().get(need.main.auth.get("provider", ""), {})
    if way == "own":
        return [{"text": f"Create an app in {words.visible(need.main.title)}", "url": how["oauth"].get("where")},
                {"text": f"If it asks for a return address, type {oauth.BACK}"}, {"text": "Copy the two values it shows"}]
    if table:
        return list(table.get("key" if way == "key" else "client", {}).get("steps", ()))
    return [{"text": f"Open the page with the {words.visible(one['title'])}", "url": one["where"]} for one in how.get("fields", ()) if one.get("where")]


def _server_url(need: Need, provider: str) -> str:
    """O servidor MCP oficial, quando dá para saber qual: pelo app pedido, pelo endereço do conector ou pelo nome da conexão."""
    table = oauth.providers()
    for name in (provider, need.connection.partition("-")[0]):
        if "mcp" in table.get(name, {}):
            return table[name]["mcp"]["url"]
    official = [one["mcp"]["url"] for one in table.values() if "mcp" in one]
    return next((url for url in official if urllib.parse.urlsplit(url).netloc in need.main.hosts), "")


def _same_server(connector: Connector, client: Mapping[str, str], held: Doc, now: float) -> bool:
    server = auth.filled(connector, client, now, kind="oauth")["server"]
    return all(server[name] == (held.get("server") or {}).get(name) for name in ("authorize", "token"))


# Quem recebe ----------------------------------------------------------------------------------------------------------------------
def _given(connector: Connector, about: Mapping[str, Any], name: str) -> bool:
    """A pessoa já deu esta conexão a este app deste pipeline, para todos estes endereços."""
    goes = set(auth.addresses(connector, about))
    return any((one["pipeline"], one["app"]) == (name, connector.app) and goes <= set(one["hosts"]) for one in about["for"])


def _refusal(connector: Connector, about: Doc, name: str) -> str:
    """"Acme ERP wants to use Stripe (Acme). It sends data to …": a frase é de `auth.access`, que é quem recusa de verdade."""
    doc = {part: about[part] for part in ("provider", "kind", "account", "fields", "for")}
    if about["provider"] not in oauth.providers():
        doc["server"] = {"title": about["title"]}
    try:
        auth.access(connector, doc, name)
    except auth.NotForThis as error:
        return words.visible(error.reason)
    except SignInAgain:
        pass   # passou da permissão e parou no segredo, que não está aqui
    return ""


def _allowed(doc: Doc, need: Need) -> Doc:
    for connector in need.connectors if need.pipeline else ():
        doc = auth.allow(doc, need.pipeline, connector)
    return doc


def _joined(held: Doc | None, new: Doc) -> list[Doc]:
    """Os usos que a pessoa já tinha permitido a outros pipelines continuam."""
    fresh = {(one["pipeline"], one["app"]) for one in new.get("for") or ()}
    return [*(one for one in (held or {}).get("for") or () if (one["pipeline"], one["app"]) not in fresh), *(new.get("for") or ())]


def _only(doc: Doc, name: str) -> Doc:
    """A cópia de um lugar só serve ao pipeline que roda lá, e não conta quais são os outros."""
    return {**doc, "for": [one for one in doc["for"] if one["pipeline"] == name]}


def _no_secret_in_address(need: Need, way: str) -> None:
    """`{password}.evil.example` mandaria a senha no nome da máquina, e a tela a mostraria."""
    private = {one["name"] for one in _fields(need, way) if one.get("secret")}
    for connector in need.connectors:
        if any(hole in private for host in connector.hosts for hole in _HOLE.findall(host)):
            raise SignInFailed(f"{words.visible(connector.title)} would put a password in an address. Ask {words.AGENTS['claude']} to fix it.")


def _goes(need: Need, way: str, fields: Mapping[str, Any], provider: str = "") -> list[str]:
    """Todo endereço que recebe a credencial: os do login e os do app."""
    if way == "mcp" and (url := _server_url(need, provider)):
        return [urllib.parse.urlsplit(url).netloc]
    logins: list[Any] = []
    if way == "own":
        logins = [need.main.auth["oauth"][name] for name in ("authorize", "token")]
    elif way in ("oauth", "app"):
        logins = list(oauth.providers().get(need.provider, {}).get("addresses", {}).values())
    hosts = [urllib.parse.urlsplit(url).netloc for url in logins if isinstance(url, str)]
    return list(dict.fromkeys(_plain(host, fields) for host in [*hosts, *(host for connector in need.connectors for host in connector.hosts)]))


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower()


def _both(server: str, login: str) -> list[str]:
    """O servidor e a página em que se entra nele."""
    return list(dict.fromkeys([_host(server), _host(login)]))


def _plain(host: str, fields: Mapping[str, Any]) -> str:
    """O endereço como a pessoa o lê, também quando ela ainda não digitou a parte dela."""
    try:
        found = http.fill_host(host, fields)
    except ValueError:
        end = host.rpartition("}")[2].lstrip(".")
        return end if "." in end else "the address you type"
    return f"any address at {found[2:]}" if found.startswith("*.") else found


# A marca --------------------------------------------------------------------------------------------------------------------------
def _brand_of(need: Need, provider: str = "") -> tuple[str, dict[str, str]]:
    """(nome, logo) da folha. O nome e o logo de uma marca só quando tudo que recebe a credencial é dela."""
    main, table = need.main, oauth.providers().get(provider or need.provider, {})
    if main.auth.get("provider") == "mcp" and (url := _server_url(need, provider)):
        table = next(one for one in oauth.providers().values() if one.get("mcp", {}).get("url") == url)
        return table["title"], {"logo": table["logo"]}
    if "session" in main.auth:
        host = urllib.parse.urlsplit(main.auth["session"].get("start") or "").hostname or main.title
        mark = _mark(main, need.pipeline)
        return host, mark if "logo" in mark else {"logo": "site"}
    hosts = [host for connector in need.connectors for host in connector.hosts]
    if len(need.connectors) > 1 and table and (need.ours or _belongs(table["logo"], hosts)):
        return table["title"], {"logo": table["logo"]}
    if need.ours or not _poses(main, hosts):
        return words.visible(main.title), _mark(main, need.pipeline, hosts)
    name = hosts[0].removeprefix("*.") if hosts else main.app
    return name, {"letters": words.initials(main.app)}


def _mark(connector: Connector, pipeline: str, hosts: Iterable[str] = ()) -> dict[str, str]:
    if connector.ours or _belongs(connector.logo, [*connector.hosts, *hosts]):
        return {"logo": connector.logo}
    if connector.logo in ("logo.svg", "logo.png") and connector.folder and pipeline and _official(connector):
        return {"logo": f"@{pipeline}/{connector.app}"}
    return {"letters": words.initials(connector.title)}


def _belongs(logo: str, hosts: Sequence[str]) -> bool:
    brand = standard.brands().get(logo, {})
    own = [name for host in brand.get("hosts", ()) for name in (host, f"*.{host}")]
    return bool(brand.get("anywhere") or own and hosts and all(cookies.within(f"https://{host}", own) for host in hosts))


def _official(connector: Connector) -> bool:
    """O arquivo que `racky pipeline logo` buscou veio do site do próprio app, e não do de uma marca que ele quer parecer."""
    about = oauth.read((connector.folder / "connector.json").read_bytes()) or {}
    site = (urllib.parse.urlsplit(str((about.get("logo") or {}).get("from"))).hostname or "").removeprefix("www.")
    return bool(site) and all(cookies.within(f"https://{host}", (site, f"*.{site}")) for host in connector.hosts)


def _poses(connector: Connector, hosts: Sequence[str]) -> bool:
    """O conector que um agente escreveu usa o nome de uma marca com que não fala."""
    title = connector.title.casefold()
    return any(brand["title"].casefold() in title and not _belongs(id, hosts) for id, brand in standard.brands().items() if brand.get("hosts"))


# O que veio -----------------------------------------------------------------------------------------------------------------------
def _came(report: Report, node: Node) -> list[dict[str, Any]]:
    """Uma por tabela: quantas linhas e quanto de cada coluna veio preenchido."""
    tables: dict[str, list[Mapping[str, Any]]] = {}
    for row in report.rows.get(node.id, ()):
        tables.setdefault(str(row.get("_table") or node.title), []).append(row)
    return [{"table": table, "rows": len(rows), "full": _full(rows)} for table, rows in tables.items()]


def _inside(report: Report, node: Node, came: Sequence[Mapping[str, Any]]) -> str:
    """Uma coluna veio toda vazia: quase sempre o agente adivinhou o nome dela. Os nomes de verdade estão dentro da linha."""
    empty = {str(one["table"]) for one in came if 0 in one["full"].values()}
    found: dict[str, dict[str, None]] = {}
    for row in report.rows.get(node.id, ()):
        if str(row.get("_table") or node.title) in empty:
            for column, value in row.items():
                if isinstance(value, Mapping) and not column.startswith("_"):
                    found.setdefault(column, {}).update(dict.fromkeys(str(name) for name in value))
    return "; ".join(f'"{words.short(column, 40)}" has {", ".join(json.dumps(words.short(name, 60), ensure_ascii=False) for name in [*names][:40])}'
                     for column, names in found.items() if names)


def _full(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    names = dict.fromkeys(name for row in rows for name in row if not name.startswith("_"))
    return {name: sum(row.get(name) not in (None, "", [], {}) for row in rows) / len(rows) for name in names}


def _line(one: Mapping[str, Any], *, whole: bool = False) -> str:
    """"orders: 50 rows. phone 84% full, tax_id empty, 12 other columns full"."""
    gaps = [f"{name} {'empty' if share == 0 else f'{min(max(share, 0.01), 0.99):.0%} full'}" for name, share in one["full"].items() if share < 1]
    rest = len(one["full"]) - len(gaps)
    said = gaps if whole or len(gaps) <= 6 else [*gaps[:6], f"{len(gaps) - 6} more with gaps"]
    if rest:
        said = [*said, f"{rest} other {'column' if rest == 1 else 'columns'} full"]
    return words.short(f"{one['table']}: {words.many(one['rows'], 'row')}. {', '.join(said) if gaps else 'Every column full'}", 2000 if whole else 300)
