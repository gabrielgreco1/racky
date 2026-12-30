"""As corridas: o pipeline inteiro, nó por nó, com o resultado de cada um guardado.

`run/<mais novo primeiro>` é a corrida toda num documento, e cada nó dela anda assim: wait, ready, running, done (ou failed, ou skipped). Uma mudança só
vale se ninguém mexeu no documento desde a leitura; é isso que impede dois processos de fazerem o mesmo nó, e que tira a vez de quem morreu ou
demorou demais. O que foi feito nunca se refaz: `resume` continua do nó que parou, `replay` é outra corrida com os mesmos arquivos crus.

O documento: id, why, by, note, state (running, waiting, done, failed, stopped), started, ended e
  code, sha256  a versão com que ela anda do primeiro nó ao último, mesmo que outra passe a valer no meio; só `resume` troca
  day         o dia do horário, ou da chegada, que a abriu, no fuso do pipeline; num `replay`, o da original. É o `ctx.day` de todos os nós
  origin, at  a corrida e a hora de quem são os dados: num `replay`, as da original. Daqui sai a versão que vai para o destino
  inputs      {fonte: entradas} quando os dados já estavam guardados; None quando se pergunta aos apps
  nodes       {nó: {state, tries, turn, by, until, next, started, seconds, rows, files, note, error, checks, raw, keep, incident, slips, tally}}. `slips`: {many,
              since}, as vezes que o lugar falhou com ele na mão e desde quando. `tally` é a vez que tem o que contar, e a conta fica em `told/`: as de 35 fontes não cabem num
              documento, e ele é gravado inteiro a cada mudança de cada nó
  held        {incident, rows, why, turn} da que parou com o que chegou por aviso: a próxima corrida não traz de novo, então isto fica em `held:` até ela
              terminar, e o incidente não fecha antes
`active/<corrida>` lista as que não terminaram, `slot/<nome>` dá o número a quem começa a mesma corrida duas vezes, `inbox:<fonte>` tem o que chegou e
espera a próxima.
"""

from __future__ import annotations

import collections
import contextlib
import math
import secrets
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine import hold
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.hands import Trouble, crashed
from racky.engine.intake import Row
from racky.engine.kit import GRACE, KEEP, day
from racky.engine.nodes import Later, Nodes, Shift, raw_files
from racky.engine.swap import Gone
from racky.ports import ABSENT, Conflict, Message, PlaceError, Unavailable

if TYPE_CHECKING:
    from racky.engine.core import Engine

WAITS = (25, 65, 180, 600, 900, 900, 900)  # segundos entre uma tentativa e outra
WRITES = 8          # tentativas de gravar: um destino costuma voltar em uma hora, e a corrida inteira já está pronta
SIGN_IN = 900       # segundos até ver se a pessoa já entrou de novo
SLIPS = 24          # vezes que o lugar pode falhar com um nó na mão até a corrida parar e dizer,
PATIENCE = 6 * 3600  # e nunca antes destes segundos desde a primeira: uma falha do lugar costuma passar sozinha
REFUSED = 8         # vezes que ele pode recusar: isso não passa sozinho
STUCK = 600         # segundos sem nada andar até o relógio mandar de novo as mensagens de uma corrida
INBOX = 100 * 1024  # bytes de entradas numa corrida: ficam duas vezes no documento, no que a abriu e na fonte, e ele tem limite
KEPT = 3 * KEEP     # segundos em que uma corrida fica depois da última mudança: os arquivos dela somem no mesmo dia
OPEN = ("running", "waiting")


class Runs:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self._nodes = Nodes(engine)

    # Começar -------------------------------------------------------------------------------------------------------------------------
    def start(self, why: str, *, by: str | None = None, inputs: Mapping[str, Any] | None = None, code: str | None = None, note: str = "",
              once: str = "", like: Mapping[str, Any] | None = None, day: str = "") -> int:
        """Devolve o número. `once` é o nome do que a fez começar: começar de novo pelo mesmo motivo é a mesma corrida. `day`: o de hoje, sem dizer."""
        swap = self._engine.swap
        swap.look(now=True)
        code = swap.version if code is None else code
        with swap.under(code):
            nodes = {node.id: _fresh("wait" if node.after else "ready") for node in self._order()}
        (number, at), now = self._number(once), self._kit.now()
        run = {"id": number, "why": why, "by": by, "note": note, "state": "running", "started": now, "ended": None, "code": code,
               "sha256": swap.sha256 if code == swap.version else "", "day": self._day(like) if like else day or self._kit.day(),
               "origin": like["origin"] if like else number, "at": like["at"] if like else at, "inputs": inputs, "touched": now, "nodes": nodes}
        self._kit.state.put("active", _key(number), {"at": now})
        try:
            self._kit.state.put("run", _key(number), run, expect=ABSENT, ttl=KEPT)
            self._engine.hands.log("", f"run {number} started", run=number)
        except Conflict:
            run = self.read(number)  # quem começou esta morreu antes de mandar as mensagens
            if run["state"] not in OPEN:  # ou ela até já acabou
                self._kit.state.delete("active", _key(number))
        self._push(run, run["nodes"])
        return number

    def replay(self, number: int) -> int:
        """Outra corrida com os mesmos arquivos crus. Os dados são daquela hora: não passam por cima do que chegou depois."""
        run = self.read(number)
        sources = [node for node in self._engine.pipeline.of("source") if node.id in run["nodes"]]
        inputs = {node.id: run["nodes"][node.id].get("raw") for node in sources}
        if None in inputs.values():
            raise ValueError(f"Run {number} stopped before everything was read. Start a new run instead.")
        files = [file for entries in inputs.values() for entry in entries for file in raw_files(entry)[:1]]
        if None in self._kit.each(self._kit.files.get, files):
            raise ValueError(f"The files of run {number} are not kept any more.")
        return self.start("replay", inputs=inputs, note=f"Same files as run {number}", like=run)

    def resume(self, number: int) -> None:
        """Continua do nó que parou, com o código de agora. O que estava pronto fica pronto, a não ser que apareceu um nó novo antes dele."""
        self._engine.swap.look(now=True)
        run, now = self.read(number), self._kit.now()
        if run["state"] == "done":
            raise ValueError(f"Run {number} already finished.")

        swap = self._engine.swap
        with swap.under():
            order = self._order()

        def edit(run: dict[str, Any]) -> dict[str, Any] | None:
            if run["state"] == "done":  # terminou agora mesmo, por outro que também mandou continuar
                return None
            nodes: dict[str, Any] = {}
            for node in order:
                old, free = run["nodes"].get(node.id), all(nodes[one]["state"] == "done" for one in node.after)
                keep = old and free and (old["state"] == "done" or old["state"] == "running" and old["until"] > now)
                nodes[node.id] = old if keep else {**_fresh("ready" if free else "wait"), "turn": old["turn"] if old else 0}
            return {**run, "nodes": nodes, "state": "running", "ended": None, "touched": now, "code": swap.version, "sha256": swap.sha256}
        for id in run["nodes"]:  # quem parou nela pode ter morrido antes de contar, e daqui em diante o nó é outro
            self._count(run, id)
        self._kit.state.put("active", _key(number), {"at": now})
        run = self._change(_key(number), edit)
        self._push(run, run["nodes"])

    def stop(self, number: int) -> None:
        """Para. O que está no meio não conta mais, e o que não começou não começa."""
        now, left = self._kit.now(), []

        def edit(run: dict[str, Any]) -> dict[str, Any]:
            if run["state"] not in OPEN:
                raise ValueError(f"Run {number} is not running.")
            left[:] = [id for id, node in run["nodes"].items() if node["state"] in ("wait", "ready", "running")]
            nodes = {id: {**node, "state": "skipped", "by": ""} if id in left else node for id, node in run["nodes"].items()}
            return {**run, "nodes": nodes, "state": "stopped", "ended": now, "touched": now}
        run = self.read(number)
        for id in run["nodes"]:
            self._count(run, id)
        self._let_go(number, *_holding(self._change(_key(number), edit)))
        for id in left:
            job = self._kit.state.get("job", _job(number, id))
            if job and self._kit.jobs:
                self._kit.jobs.stop(job.data["job"])
        self._kit.state.delete("active", _key(number))
        self._engine.hands.log("", f"run {number} stopped", run=number)

    def again(self, since: Mapping[str, float]) -> None:
        """Uma corrida já, que pergunta de novo tudo que cada fonte trouxe desde a hora dela. Um destino que só acrescenta ficaria com a mesma linha duas
        vezes: as fontes dele seguem de onde estão."""
        pipeline = self._engine.pipeline
        ends = [one for one in pipeline.of("destination") if one.how == "append"]
        asked = [id for id in since if pipeline.connectors[pipeline.node(id).connector or ""].asks is not None and
                 not any(id in pipeline.upstream(one.id) for one in ends)]
        if not asked:
            return
        back: dict[str, Any] = {}
        for run in self._newest():
            for id in asked if run["state"] == "done" else ():
                if id not in back and run["started"] < since[id] and (kept := (run["nodes"].get(id) or {}).get("keep")):
                    back[id] = kept["cursor"]
            if len(back) == len(asked):
                break
        last = self._kit.state.get("meta", "runs")
        after = max(self._kit.now(), last.data["at"] + 0.5 if last else 0)  # nenhuma que já foi aberta anda mais o cursor, e a próxima, sim
        for id in asked:
            self._kit.change("cursor", id, lambda old: {**old, "cursor": back.get(id), "at": after})
        self.start("again")

    def _change(self, key: str, edit: Callable[[dict[str, Any]], dict[str, Any] | None]) -> dict[str, Any]:
        return self._kit.change("run", key, edit, ttl=KEPT)

    def _newest(self) -> Iterator[dict[str, Any]]:
        after = ""
        while docs := self._kit.state.list("run", after=after, limit=50):
            after = docs[-1].key
            yield from (doc.data for doc in docs)

    def _order(self) -> list[model.Node]:
        """Os nós de uma corrida. Um destino que só existe para um aviso não faz parte de nenhuma."""
        return [node for node in self._engine.pipeline.order() if node.after or node.kind == "source"]

    def let_go(self, number: int, incident: str, rows: int) -> None:
        """`release` soltou o que esta corrida segurava: ela continua, se há nela um nó parado."""
        doc = self._kit.state.get("run", _key(number))
        if doc is None:
            self._engine.hands.log("", f"Run {number} is not kept any more. What it held did not arrive.", "error")
            self._let_go(number, {"incident": incident, "rows": rows, "turn": 0})
        elif doc.data["state"] != "stopped" and any(node["state"] == "failed" for node in doc.data["nodes"].values()):
            self.resume(number)

    def _let_go(self, number: int, *holds: Mapping[str, Any]) -> None:
        """O que ela segurava por estes motivos chegou, não vem mais, ou espera por outro."""
        for held in holds:
            if self._kit.state.get(f"held:{held['incident']}", f"run-{number}"):
                tally = Tally(self._kit.day())
                tally.freed(held["incident"], held["rows"])
                tally.count("held", -held["rows"])
                self._engine.desk.note(tally.data, once=f"run-{number}.free.{held.get('node', '')}.{held['turn']:04d}")
                self._kit.state.delete(f"held:{held['incident']}", f"run-{number}")

    def going(self, number: int) -> bool:
        """Ainda anda, ou espera por um login? De uma que terminou há muito tempo já não há ficha."""
        doc = self._kit.state.get("run", _key(number))
        return doc is not None and doc.data["state"] in OPEN

    def read(self, number: int) -> dict[str, Any]:
        doc = self._kit.state.get("run", _key(number))
        if doc is None:
            raise ValueError(f"There is no run {number}.")
        return doc.data

    # O que chega ---------------------------------------------------------------------------------------------------------------------
    def expect(self, source: model.Node, rows: list[Row]) -> None:
        """O que chegou por uma fonte que abre corridas: fica em `inbox:<fonte>` quando o lote valer, e uma mensagem junta tudo no fim do minuto."""
        came: dict[Task, list[int]] = {}
        for row in rows:
            unit = row.units[0]
            came.setdefault(unit.task, []).extend([] if unit.line is None else [unit.line])
        for task, lines in came.items():
            entry = {"file": task.message.body["file"], "day": self._kit.day(task.message.body.get("got")), **({"only": lines} if lines else {}),
                     **({"again": True} if task.message.body.get("counted") else {})}  # já passou numa corrida, e só volta porque foi lido errado
            task.put.append({"part": f"inbox:{source.id}", "key": task.id, "doc": entry})
        if came:
            next(iter(came)).send.append({"t": "arrive", "source": source.id, "at": self._kit.now() // 60 * 60 + 60})

    def arrive(self, source: model.Node, message: Message) -> None:
        """Abre uma corrida com o que chegou no minuto que acabou."""
        kit, turns, part, now = self._kit, self._engine.turns, f"inbox:{source.id}", self._kit.now()
        if now < message.body["at"]:
            return kit.later(message, message.body["at"] - now)
        while turn := turns.begin(f"arrive:{source.id}", lambda _: self._inbox(part), now + 60 + GRACE):
            with turns.care(turn):
                entries = [entry for entry in kit.each(lambda key: kit.state.steady(lambda: self._entry(part, key, turn.number)), turn.items) if entry]
                if entries:
                    days, first = {entry.pop("day") for entry in entries}, {entry["file"] for entry in entries if "again" not in entry}
                    entries = [entry for entry in entries if "again" not in entry or entry["file"] not in first]  # ainda não tinha passado: vai uma vez, já com o código novo
                    self.start("arrival", by=source.title, inputs={source.id: entries}, once=f"arrive-{source.id}@{turn.number}", day=min(days))
                kit.each(lambda key: kit.state.steady(lambda: kit.state.delete(part, key)), turn.items)
            turns.end(turn)
        busy = turns.busy(f"arrive:{source.id}")
        kit.later(message, busy) if busy else kit.queue.ack(message)

    def _entry(self, part: str, key: str, turn: int) -> dict[str, Any] | None:
        """O que está nesta ficha, se ela ainda não entrou numa corrida: um lote que morreu no meio de terminar pode tê-la posto de volta."""
        taken = self._kit.change("counted", f"{part}/{key}", lambda old: None if old else {"turn": turn}, ttl=KEEP)
        doc = self._kit.state.get(part, key)
        return doc.data if doc and taken["turn"] == turn else None

    def _inbox(self, part: str) -> list[str]:
        """As fichas que cabem no documento de uma corrida, todas do mesmo dia; o resto abre outra."""
        keys, size, docs = [], 0, self._kit.state.list(part, limit=500)
        first = min((doc.data["day"] for doc in docs), default="")
        for doc in (doc for doc in docs if doc.data["day"] == first):
            size += len(values.dumps(doc.data))
            if keys and size > INBOX:
                break
            keys.append(doc.key)
        return keys

    # Fazer um nó ---------------------------------------------------------------------------------------------------------------------
    def work(self, message: Message, deadline: float) -> None:
        """Um nó de uma corrida, com o código dela."""
        number, id = message.body["run"], message.body["node"]
        doc = self._kit.state.get("run", _key(number))
        if doc is None:
            return self._kit.queue.ack(message) if message.id else None
        run = doc.data
        try:
            with self._engine.swap.under(run["code"], run.get("sha256", "")), self._kit.within(deadline):
                self._work(number, self._engine.pipeline.node(id), message, deadline)
        except Gone as gone:
            stopped = Trouble("stop", f"This run started with code that is not kept any more. Resume it to go on with the code of now. {gone}", mark="gone")
            self._work(number, model.Node(id, "step", id), message, deadline, stopped)

    def _work(self, number: int, node: model.Node, message: Message, deadline: float, stopped: Trouble | None = None) -> None:
        kit = self._kit
        if self._engine.away.sent(node, message, _job(number, node.id), lambda dead: self._due(number, node.id, dead)):
            return
        if hold.waiting_sign_in(kit, node):  # nas nuvens o relógio pode só passar daqui a um minuto
            self._engine.clock.signed_in()
        shift = self._claim(number, node, min(deadline, kit.now() + node.timeout))
        if shift is None:
            due = self._due(number, node.id, False)
            if message.id:
                kit.queue.ack(message) if due is None else kit.later(message, max(1, due - kit.now() + 1))
            return
        self._told(self._do(shift, stopped), node.id, again=bool(message.id))
        if message.id:
            kit.queue.ack(message)

    def _day(self, run: Mapping[str, Any]) -> str:
        return run.get("day") or self._kit.day(run["at"])

    def _claim(self, number: int, node: model.Node, deadline: float) -> Shift | None:
        """Pega este nó, se for a vez dele e ninguém estiver com ele. Quem estava e passou do prazo morreu, e isso conta como tentativa."""
        token, now = secrets.token_hex(8), self._kit.now()

        def edit(run: dict[str, Any]) -> dict[str, Any] | None:
            mine = run["nodes"].get(node.id) if run.get("state") in OPEN else None
            if mine is None or _due(mine) is None or _due(mine) > now:
                return None
            run["nodes"][node.id] = {**mine, "state": "running", "tries": mine["tries"] + (mine["state"] == "running"), "turn": mine["turn"] + 1, "by": token,
                                     "until": deadline + GRACE, "started": now}
            return {**run, "state": "running", "touched": now}
        run = self._kit.state.steady(lambda: self._change(_key(number), edit))  # a resposta que se perdeu deixaria o nó na mão de ninguém até o prazo
        mine = run["nodes"].get(node.id, {}) if run else {}
        return Shift(_key(number), run, node, now, deadline, Tally(self._kit.day()), self._day(run)) if mine.get("by") == token else None

    def _do(self, shift: Shift, stopped: Trouble | None) -> dict[str, Any]:
        """Faz e anota como terminou. Devolve a corrida como ficou."""
        node, tries, now = shift.node, shift.mine["tries"], self._kit.now
        try:
            if stopped:
                raise stopped
            if tries >= self._limit(node):
                raise crashed()
            if hold.waiting_sign_in(self._kit, node):
                raise Trouble("sign_in", "The sign-in is no longer valid.")
            self._nodes.work(shift)
        except Later as later:
            return self._end(shift, state="ready", next=now() + later.seconds, **shift.notes)
        except Trouble as trouble:
            return self._failed(shift, trouble)
        except Exception as error:  # rede ou limite do lugar não são culpa do nó, mas também não podem ser para sempre; qualquer outro erro conta
            slips = shift.mine.get("slips")
            if isinstance(error, PlaceError):
                slips = {"many": slips["many"] + 1 if slips else 1, "since": slips["since"] if slips else now()}
                if _hopeless(error, slips, now()):
                    return self._failed(shift, _given_up(node, error, slips["many"]))
            with contextlib.suppress(PlaceError):  # o erro que importa é o que está subindo
                self._end(shift, state="ready", next=now(), tries=tries + (not isinstance(error, PlaceError)), slips=slips)
            raise
        rows, seconds = shift.notes["rows"], round(now() - shift.begun, 3)
        shift.tally.node(node.id, now(), rows=rows, seconds=seconds, state="ok", text="", real=now(), incident=shift.notes.get("incident"),
                         **({"changes": shift.notes.pop("changes")} if "changes" in shift.notes else {}))
        if node.kind == "source" and node.id not in (shift.run["inputs"] or {}):  # o que já estava guardado foi contado quando chegou
            shift.tally.count("rows", rows)
        self._engine.hands.log(node.id, f"{node.id} ok, {rows} row{'' if rows == 1 else 's'}", run=shift.number)
        return self._end(shift, state="done", seconds=seconds, error=None, **shift.notes)

    def _failed(self, shift: Shift, trouble: Trouble) -> dict[str, Any]:
        node, before, now = shift.node, shift.mine, self._kit.now()
        incident, about = hold.about(node, trouble)
        error = {**about, "incident": incident, "at": now}
        if trouble.kind == "sign_in" and node.connection:
            if (before["error"] or {}).get("kind") != "sign_in":  # avisar uma vez basta
                self._report(shift, incident, about, trouble, "needs_sign_in")
                hold.needs_sign_in(self._kit, node)
            return self._end(shift, state="ready", next=now + SIGN_IN, error={**error, "connection": node.connection}, **shift.notes)
        tries = before["tries"] + (trouble.kind != "crash")
        waited = f" after a {before['waited']} s wait" if before.get("waited") else ""
        self._engine.hands.log(node.id, f"{node.id} try {tries} failed{waited}: {trouble.text}", "error", run=shift.number)
        if tries < self._limit(node) and self._worth(node, trouble):
            wait = max(trouble.after or 0, WAITS[tries - 1])
            shift.tally.node(node.id, now, calls=0, state="waiting", text=f"Try {tries + 1} of {self._limit(node)} soon")
            return self._end(shift, state="ready", next=now + wait, waited=round(wait), tries=tries, error=error, **shift.notes)
        if trouble.more.get("mark") != "gone" and self._engine.swap.old():  # um conserto entrou enquanto ela andava: segue já com ele, em vez de parar pelo que ele resolveu
            if self._end(shift, state="failed", tries=tries, error=error, **shift.notes)["nodes"][node.id]["state"] == "failed":
                self.resume(shift.number)
            return self.read(shift.number)
        held = self._holds(shift, incident, trouble)
        self._report(shift, incident, about, trouble, "problem")
        self._engine.hands.log("", "run paused, finished steps kept", run=shift.number)
        self._answers(shift.run, "bad")
        return self._end(shift, held, state="failed", tries=tries, error=error, **shift.notes)

    def _holds(self, shift: Shift, incident: str, trouble: Trouble) -> dict[str, Any] | None:
        run = shift.run
        if run["why"] != "arrival":
            return None
        rows = sum(len(entry.get("only") or "1") for entries in run["inputs"].values() for entry in entries)
        return {"incident": incident, "rows": rows, "why": trouble.text[:500], "node": shift.node.id, "turn": shift.mine["turn"]}

    def _report(self, shift: Shift, incident: str, about: dict[str, Any], trouble: Trouble, state: str) -> None:
        now, sample = self._kit.now(), {"run": shift.number, "why": trouble.text[:500], "at": self._kit.now(), "row": hold.example(trouble.more.get("row"))}
        shift.tally.incident(incident, now, {**about, "run": shift.number}, example=sample)
        shift.tally.node(shift.node.id, now, calls=0, state=state, text=about["title"], incident=incident)

    def _limit(self, node: model.Node) -> int:
        return max(node.tries, WRITES) if node.kind == "destination" else node.tries

    def _worth(self, node: model.Node, trouble: Trouble) -> bool:
        """Adianta tentar de novo? Uma página que hoje não abriu pode abrir daqui a pouco; um passo com um erro erra igual."""
        return trouble.kind == "retry" or node.kind == "source" and trouble.kind != "crash"

    # Andar ---------------------------------------------------------------------------------------------------------------------------
    def _end(self, shift: Shift, held: dict[str, Any] | None = None, **ends: Any) -> dict[str, Any]:
        """Como o nó terminou, numa gravação só: ele, quem pode começar agora e o que há para contar. Se demoramos e outro assumiu, nada muda."""
        now, turn = self._kit.now(), shift.mine["turn"]
        old = self.read(shift.number).get("held") if held else None
        stands = old and self._kit.state.get(f"held:{old['incident']}", f"run-{shift.number}") and old  # a pessoa pode ter desistido dela
        steady, once = self._kit.state.steady, _once(shift.number, shift.node.id, turn)
        steady(lambda: self._kit.state.put("told", once, shift.tally.data, ttl=KEEP))  # antes: quem morrer aqui não deixa um nó pronto sem a conta dele

        def edit(run: dict[str, Any]) -> dict[str, Any] | None:
            nodes, mine = run["nodes"], run["nodes"].get(shift.node.id, {})
            if mine.get("by") != shift.mine["by"]:
                return None
            nodes[shift.node.id] = {**mine, "next": 0, **ends, "by": "", "until": 0, "tally": turn}
            for node in self._engine.pipeline.nodes:
                if nodes.get(node.id, {}).get("state") == "wait" and all(nodes.get(one, {}).get("state") == "done" for one in node.after):
                    nodes[node.id]["state"] = "ready"
            state = _standing(nodes)
            run = {**run, "state": state, "ended": now if state == "failed" else None, "touched": now}
            return {**run, "held": _holds(run, held, stands)} if held else run
        return steady(lambda: self._change(shift.key, edit))  # o que valeu e não se soube não vale de novo: `by` já não é o nosso

    def _count(self, run: dict[str, Any], id: str) -> None:
        """Soma o que este nó tem a contar. O que a corrida trouxe só é contado como esperando pelo nó que a segura."""
        turn, held = run["nodes"].get(id, {}).get("tally", 0), run.get("held") or {}
        told = self._kit.state.get("told", once := _once(run["id"], id, turn)) if turn else None
        if told is None:
            return
        if (held.get("node"), held.get("turn")) == (id, turn):
            incident, rows = held["incident"], held["rows"]
            self._let_go(run["id"], *held["was"])
            [(source, [entry, *_])] = run["inputs"].items()
            self._kit.state.put(f"held:{incident}", f"run-{run['id']}", {
                "run": run["id"], "source": source, "file": entry["file"], "only": entry.get("only"), "rows": rows, "at": run["touched"],
                "why": held["why"], "title": f"Run {run['id']}"})
            told.data["count"]["held"] = rows
            told.data["incidents"][incident] |= {"count": rows, "waiting": rows}
        self._engine.desk.note(told.data, once=once)
        self._kit.state.delete("told", once)

    def _told(self, run: dict[str, Any], id: str, *, again: bool = True) -> None:
        """Conta o que este nó fez e chama os que ele soltou. Tudo sai do documento, então refazer dá na mesma. `again` falso: se ele mesmo ainda não
        acabou, quem o chama de novo é a mensagem que toma conta do contêiner."""
        self._count(run, id)
        freed = [one.id for one in self._engine.pipeline.next(id) if "started" not in run["nodes"].get(one.id, {})]
        self._push(run, [*freed, id] if again else freed)

    def _push(self, run: dict[str, Any], ids: Iterable[str]) -> None:
        """Manda fazer os que estão prontos entre estes, ou termina a corrida quando não falta nenhum. Repetir não faz nada duas vezes."""
        if run["state"] in OPEN:
            now, waits = self._kit.now(), collections.defaultdict(list)
            for id in ids:
                node = run["nodes"].get(id, {})
                if node.get("state") == "ready":
                    waits[max(0, math.ceil(node["next"] - now))].append({"t": "node", "run": run["id"], "node": id})
            for wait, messages in waits.items():
                self._kit.queue.send(messages, delay=wait)
            if all(node["state"] == "done" for node in run["nodes"].values()):
                self._finish(run)

    def _finish(self, run: dict[str, Any]) -> None:
        """Tudo chegou ao destino: só agora os cursores andam. Uma corrida que não termina não faz a próxima pular nada."""
        number, now = run["id"], self._kit.now()
        for id, node in run["nodes"].items():
            keep = node.get("keep")
            if keep:
                self._kit.change("cursor", id, lambda old: None if old.get("at", 0) > run["at"] else {**old, **keep, "at": run["at"]})
        self._let_go(number, *_holding(run))
        self._change(_key(number), lambda old: {**old, "state": "done", "ended": now} if old["state"] == "running" else None)
        self._kit.state.delete("active", _key(number))
        self._answers(run, "good")
        self._engine.hands.log("", f"run {number} finished", run=number)
        with self._engine.swap.under():  # o próximo horário já é do código de agora
            self._engine.clock.runs_due()

    def _answers(self, run: Mapping[str, Any], how: str) -> None:
        """De cada fonte ficam as respostas da última corrida boa e da última que falhou. As de todas seriam alguns MB por corrida."""
        for node in self._engine.pipeline.of("source"):
            if node.id not in run["nodes"] or node.id in (run["inputs"] or {}) or self._engine.pipeline.connectors[node.connector or ""].asks is None:
                continue
            gone: set[int] = set()

            def edit(old: dict[str, Any]) -> dict[str, Any]:
                new = {**old, how: max(old.get(how, 0), run["id"])}
                gone.clear()
                gone.update({*old.values(), run["id"]} - {*new.values()})
                return new
            self._kit.change("answers", node.id, edit)
            files = self._kit.files
            files.delete([file.key for number in gone for part in ("answers", "evidence") for file in files.list(f"runs/{number}/{node.id}/{part}/")])

    def told(self, run: Mapping[str, Any], id: str) -> dict[str, Any]:
        """O que este nó contou, enquanto ninguém somou."""
        doc = self._kit.state.get("batch", _once(run["id"], id, run["nodes"][id].get("tally", 0)))
        return doc.data["tally"] if doc else {}

    def _due(self, number: int, id: str, dead: bool) -> float | None:
        """Quando este nó pode começar, ou None quando não há mais o que fazer nele; aí conta e chama os próximos, porque quem fez pode ter morrido
        antes disso. `dead`: o contêiner que estava com ele morreu, então outro pode pegá-lo já."""
        def edit(run: dict[str, Any]) -> dict[str, Any] | None:
            mine = run.get("nodes", {}).get(id, {})
            if not dead or mine.get("state") != "running":
                return None
            return {**run, "nodes": {**run["nodes"], id: {**mine, "until": 0}}}
        run = self._change(_key(number), edit)
        due = _due(run["nodes"][id]) if run and run["state"] in OPEN and id in run["nodes"] else None
        if run and due is None:
            self._told(run, id)
        return due

    def mind(self, back: Iterable[str] = ()) -> float | None:
        """O relógio olha as que não terminaram: as que pararam no meio andam de novo, e as que esperavam por um login que voltou (`back`) também.
        Devolve quando olhar outra vez, se há alguma andando."""
        now, back, soon = self._kit.now(), set(back), []

        def signed(run: dict[str, Any]) -> dict[str, Any] | None:
            waiting = [node for node in run["nodes"].values() if node["state"] == "ready" and (node["error"] or {}).get("connection") in back]
            for node in waiting:
                node |= {"next": 0, "error": None}
            return {**run, "state": "running", "touched": now} if waiting and run["state"] in OPEN else None
        for doc in self._kit.state.list("active", limit=1000):
            found = self._kit.state.get("run", doc.key)
            run = found.data if found else {"state": "done", "touched": doc.data["at"]}
            soon.append((now if run["touched"] < now - STUCK else run["touched"] + 1) + STUCK)
            if run["state"] not in OPEN and run["touched"] < now - STUCK:
                self._kit.state.delete("active", doc.key)
            elif run["state"] == "waiting" and back:
                self._push(self._change(doc.key, signed), run["nodes"])
            elif run["state"] in OPEN and run["touched"] < now - STUCK and any(_overdue(node, now) for node in run["nodes"].values()):
                self._push(self._change(doc.key, lambda old: _again(old, now)), run["nodes"])
        return min(soon, default=None)

    def _number(self, once: str) -> tuple[int, float]:
        """O número e a hora dos dados. É da hora que sai a versão do que a corrida grava, então nunca há duas iguais: entre uma e a seguinte fica ao
        menos um segundo, onde cabem as repetições da primeira."""
        state, now = self._kit.state, self._kit.now()
        doc = state.get("slot", once) if once else None
        if doc:
            return doc.data["run"], doc.data["at"]
        last = self._kit.change("meta", "runs", lambda old: {"last": old.get("last", 0) + 1, "at": max(now, old.get("at", 0) + 1)})
        if once:
            try:
                state.put("slot", once, {"run": last["last"], "at": last["at"]}, expect=ABSENT, ttl=KEEP)
            except Conflict:
                return self._number(once)  # outro começou a mesma agora; o nosso número fica sem uso
        return last["last"], last["at"]


def _key(number: int) -> str:
    return f"{9_999_999_999_999 - number:013d}-{number}"


def _once(number: int, id: str, turn: int) -> str:
    return f"run-{number}.{id}.{turn:04d}"


def _job(number: int, id: str) -> str:
    return f"run-{number}.{id}"


def _fresh(state: str) -> dict[str, Any]:
    return {"state": state, "tries": 0, "turn": 0, "by": "", "until": 0, "next": 0, "error": None}


def _hopeless(error: PlaceError, slips: Mapping[str, Any], now: float) -> bool:
    if isinstance(error, Unavailable):
        return slips["many"] >= SLIPS and now - slips["since"] >= PATIENCE
    return slips["many"] >= REFUSED


def _given_up(node: model.Node, error: PlaceError, slips: int) -> Trouble:
    how = "did not answer" if isinstance(error, Unavailable) else "refused to work"
    return Trouble("stop", f"The place this pipeline runs in {how} {slips} times during this step, so the run stopped. Nothing was lost. "
                           f"Resume it when the place works again. {error}", mark="place", title=f"{node.title} could not save its work")


def _due(node: Mapping[str, Any]) -> float | None:
    """Quando alguém pode pegar este nó: quando a espera dele passar, ou quando vencer o prazo de quem está com ele."""
    return {"ready": node["next"], "running": node["until"]}.get(node["state"])


def _again(run: dict[str, Any], now: float) -> dict[str, Any]:
    """Solta o que estava na mão de quem morreu."""
    nodes = {id: {**node, "state": "ready", "tries": node["tries"] + 1, "next": 0} if node["state"] == "running" and node["until"] <= now else node
             for id, node in run["nodes"].items()}
    return {**run, "nodes": nodes, "touched": now}


def _overdue(node: Mapping[str, Any], now: float) -> bool:
    due = _due(node)
    return due is not None and due <= now


def _holds(run: Mapping[str, Any], held: dict[str, Any], stands: Mapping[str, Any] | None) -> dict[str, Any]:
    """Quem segura o que a corrida trouxe, agora que mais um nó parou. É um só: as linhas são as mesmas. `stands`: quem as segurava até aqui."""
    old = run.get("held")
    if old and old == stands and (old["incident"] == held["incident"] or
                                  old.get("node") != held["node"] and run["nodes"].get(old.get("node"), {}).get("state") == "failed"):
        return old
    return {**held, "was": [one for one in _holding(run) if one["incident"] != held["incident"]]}


def _holding(run: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Os motivos por que ela já parou, o último primeiro."""
    held = run.get("held")
    return [{name: value for name, value in held.items() if name != "was"}, *held.get("was", ())] if held else []


def _standing(nodes: Mapping[str, Mapping[str, Any]]) -> str:
    """Como está a corrida. Um nó que falha não para o que está em outro galho; ela só falhou quando não há mais nada andando."""
    moving = [node for node in nodes.values() if node["state"] in ("ready", "running")]
    if moving:
        signing = all(node["state"] == "ready" and (node["error"] or {}).get("kind") == "sign_in" for node in moving)
        return "waiting" if signing else "running"
    return "failed" if any(node["state"] == "failed" for node in nodes.values()) else "running"
