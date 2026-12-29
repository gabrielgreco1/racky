"""O painel de baixo (PanelDoc): as abas de cada tipo de nó e o miolo de cada uma.

O que cabe na foto vem de `Look`. Linhas, log, o último aviso e o que está segurado vêm do `Reader`, na hora. Um `fix` ou um `plan` aberto nunca troca
debaixo da pessoa: com `shown=<id>` na pergunta ele continua lá, sem o botão de aprovar, e `newer` leva ao novo.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import islice
from pathlib import Path
from typing import Any

from racky import clean, model
from racky.control import words
from racky.control.changes import undoing, undone
from racky.control.folder import LIBRARY, OURS
from racky.control.look import Look, within
from racky.control.parts import Doc, Missing, Parts
from racky.control.server import Problem
from racky.control.store import Change, Planned, Version
from racky.control.views import facts, home, live
from racky.control.views.facts import act, icon, logo
from racky.model import Alert, Connector, Node, Timing
from racky.places.base import Account, Item
from racky.ports import PlaceError

ROWS, LINES, HELD = 50, 200, 50       # quantos vêm por vez: linhas de tabela, de log e do que está segurado
MOST_LINES, WIDEST = 5000, 2000       # de um arquivo na tela, e de uma linha dele
BODY, CELL = 400, 200                 # linhas do corpo de um aviso, e letras de uma célula
SET = ("fixing without asking is off", "the pipeline is paused")     # por que um conserto da nuvem não entrou sozinho, sem nada a ver com o código dele
ALONE = ("retry", "sign_in")          # não se conserta com código: um volta sozinho, o outro espera a pessoa entrar
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NUMBERS, MOMENTS = ("integer", "decimal"), ("date", "time")
STEPS = (("docs", "Read the official docs"), ("sign-in", "Sign-in"), ("code", "Code"), ("sample test", "Sample test"), ("real test", "Real test"))
# Por onde um dado passa em cada lugar: quem recebe um aviso, quem pergunta e quem abre um site
RECEIVES = {"aws": (("aws_lambda", "Lambda", "receives it"), ("aws_sqs", "SQS", "queue")),
            "gcp": (("gcp_run", "Cloud Run", "receives it"), ("gcp_firestore", "Firestore", "queue")),
            "azure": (("azure_functions", "Functions", "receives it"), ("azure_queue", "Queue", "queue")), "mac": (("mac", "This Mac", "receives it"),)}
RUNS_ON = {"aws": {"browser": ("aws_fargate", "Fargate browser"), "function": ("aws_lambda", "Lambda"), "job": ("aws_fargate", "Fargate")},
           "gcp": {"browser": ("gcp_run", "Cloud Run browser"), "function": ("gcp_run", "Cloud Run"), "job": ("gcp_run", "Cloud Run job")},
           "azure": {"browser": ("azure_container_apps", "Container job, browser"), "function": ("azure_functions", "Functions"),
                     "job": ("azure_container_apps", "Container job")}}


@dataclass(frozen=True, slots=True)
class Tab:
    """O que uma aba tem dentro."""

    body: Doc
    caption: str | None = None
    actions: list[Doc] = field(default_factory=list)
    newer: Doc | None = None


def document(parts: Parts, look: Look, view: str, node: str, tab: str, query: Mapping[str, str]) -> Doc:
    """`query`: row, file, after, run e shown (o conserto ou o plano que já está na tela). `tab` pode dizer de qual incidente se fala, `held:<id>`. Uma aba
    que não existe mais abre a primeira."""
    name, _, asked = tab.partition(":")
    panel = _Panel(parts, look, view, _find(look, view, node), node, query, asked)
    tabs = panel.tabs()
    tab = next((id for want in (tab, name) for id, _, _ in tabs if id == want), tabs[0][0])
    inside = next(make for id, _, make in tabs if id == tab)()
    mark, title = panel.name()
    return {"node": node, "mark": mark, "title": title, "tabs": [{"id": id, "label": label} for id, label, _ in tabs], "tab": tab, "caption": inside.caption,
            "actions": inside.actions, "newer": inside.newer, "body": inside.body}


def _shows(one: Mapping[str, Any]) -> bool:
    """Um erro que tem a aba Fix: o que para o nó, ou um campo que sumiu sem segurar nada."""
    return one.get("kind") not in (*facts.HELD, *ALONE) or one.get("kind") == "shape" and not one.get("waiting")


def _find(look: Look, view: str, id: str) -> Node | None:
    """O nó, como roda; em `where`, como o rascunho o quer. None para as caixas que não são um nó: o começo, o pipeline inteiro, um aviso e as peças da
    nuvem."""
    nodes = [*look.draft.nodes, *look.nodes] if view == "where" else look.nodes or look.asked
    if found := next((node for node in nodes if node.id == id), None):
        return found
    if id in ("pipeline", live.READER) or id == "start" and look.pipeline.schedule or _alert(look, id) or view == "where" and (id in ("clock", "start") or id.startswith("service:")):
        return None
    raise Problem("This is not in the pipeline any more.", 404)


def _alert(look: Look, id: str) -> Alert | None:
    return next((one for one in (*look.pipeline.alerts, *look.draft.alerts) if one.id == id), None)


@dataclass(frozen=True, slots=True)
class _Panel:
    parts: Parts
    look: Look
    view: str
    node: Node | None
    id: str
    query: Mapping[str, str]
    asked: str = ""       # o incidente que a pessoa abriu

    @property
    def zone(self) -> str:
        return self.look.pipeline.zone

    @property
    def app(self) -> Connector | None:
        return facts.connector(self.look, self.node) if self.node else None

    def name(self) -> tuple[Doc, str]:
        if self.node:
            return facts.mark(self.look, self.node), facts.name(self.node)
        if self.id == "pipeline":
            return logo("python"), self.look.name
        if self.id == live.READER:
            return logo(self.look.link.agent), facts.CODES.get(self.look.link.agent, "Claude Code")
        if alert := _alert(self.look, self.id):
            return (box := live.bell(self.look, alert))["mark"], box["title"]
        if self.id.startswith("service:"):
            return live.GROUPS.get(self.id.removeprefix("service:"), (icon("bolt"), "In the cloud"))
        return icon("clock"), daily(self.look.pipeline.schedule) if self.look.pipeline.schedule else "Clock"

    # As abas ------------------------------------------------------------------------------------------------------------------------------
    def tabs(self) -> list[tuple[str, str, Callable[[], Tab]]]:
        look, node = self.look, self.node
        wrong = self._wrong()
        fix = (self._about("fix", wrong), "Fix" if self._change() is None or self._change().kind == "fix" else "Change", self.fix)
        if node in look.asked or self.id == live.READER:
            return [("build", "Being built", self.asked_)]
        code, settings = ("code", "Code", self.code), ("settings", "Settings", self.settings)
        logs, data = ("logs", "Logs", self.logs), ("data", "Data", self.data)
        if self.view == "where":
            return [("plan", "Plan", self.plan), code, ("terminal", "Terminal", self.terminal)]
        if node is None and (alert := _alert(look, self.id)):
            return [("logs", "Alerts", lambda: self.alerts(alert)), code]
        pending = [fix] if self._change() else []
        if node is None:
            return [*pending, *([("versions", "Versions", self.versions)] if self.id == "pipeline" else []), settings]
        if missing := next((one for one in look.missing if one.show and node.id in one.nodes), None):
            first, label = ("arrives", "What arrives") if node.kind == "source" else ("data", "Data")
            return [(first, label, lambda: self.needs(missing)), settings]
        if not facts.runs(look, node) and (stage := look.stages.get(node.id)) and stage.name != "ready":
            return [("build", "Built" if stage.done else "Being built", self.build), code]
        held = [(self._about("held", waits), "Waiting", self.held)] if (waits := self._holding()) else []
        if look.pipeline.mode == "runs":
            return [*held, fix, data, code, logs, *([settings] if self.app else [])]
        if not pending and (wrong and _shows(wrong[1]) or look.mending[0] == node.id):
            pending = [fix]
        done = [] if pending or facts.alone(look, node.id) is None else [fix]          # já vale: fica no fim, para quem quer ler
        if node.kind == "source":
            table = self._table()
            return [*pending, *held, ("arrives", "What arrives", self.arrives), ("live", "Live", self.live),
                    *([("data", words.sentence(table_of(table)), self.data)] if table else []), code, settings, *done]
        return [*pending, *held, data, settings, logs, *done] if node.kind == "destination" else [*pending, *held, data, code, logs, *done]

    def _change(self) -> Change | None:
        """O código novo deste nó: o que já está na tela, ou o mais antigo dos que esperam. Um sem nó aparece no pipeline, no horário e na primeira
        caixa, que é onde os avisos o abrem."""
        return self._open_change()[0]

    def _open_change(self) -> tuple[Change | None, bool]:
        """E se há outro no lugar dele."""
        nodes = [node.id for node in self.look.nodes]
        mine = [one for one in self.look.ready if one.node == self.id or one.node not in nodes and (self.node is None or self.id == nodes[0])]
        return _open(self.query.get("shown", ""), mine[0] if mine else None, self.look.changes)

    def _holding(self) -> tuple[str, Mapping[str, Any]] | None:
        return self._one(lambda one: bool(one.get("waiting")))

    def _wrong(self) -> tuple[str, Mapping[str, Any]] | None:
        return self._one(_shows) or facts.trouble(self.look, self.id)

    def _one(self, these: Callable[[Mapping[str, Any]], bool]) -> tuple[str, Mapping[str, Any]] | None:
        """Dos erros desta caixa, o que a pessoa abriu ou, sem isso, o que segura mais linhas."""
        found = [(id, one) for id, one in (self.look.seen.open if self.look.seen else {}).items() if one.get("node") == self.id and these(one)]
        return next((pair for pair in found if pair[0] == self.asked), found[0] if found else None)

    def _about(self, tab: str, found: tuple[str, Mapping[str, Any]] | None) -> str:
        """O nome da aba, igual ao que foi pedido enquanto o que ela mostra ainda está aberto."""
        return f"{tab}:{self.asked}" if found and found[0] == self.asked else tab

    def _table(self) -> Node | None:
        """A primeira tabela onde o dado deste nó vai parar; sem tabela nenhuma, o primeiro destino."""
        ends = downstream(self.look.pipeline, self.id)
        return next((one for one in ends if is_table(self.look, one)), ends[0] if ends else None)

    # O que chega --------------------------------------------------------------------------------------------------------------------------
    def arrives(self) -> Tab:
        node, app = self.node, self.app
        sample = self.parts.watch.reader(self.look.name).sample(node.id) if self.look.live and facts.runs(self.look, node) else None
        test = [act("test_event", "Send a test event", args={"node": node.id})] if app and app.receives and facts.runs(self.look, node) else []
        if sample is None:
            when = f"as soon as {facts.name(node)} sends something" if node.webhook else f"the first time Racky asks {facts.name(node)}"
            text = f"It shows up here {when}."
            return Tab(_empty("Nothing arrived yet", text), actions=test)
        fields = {table: {**dict(what.get("fields") or {}), **dict(node.add.get(table) or {})} for table, what in (app.gives if app else {}).items()}
        used, rows = _used(sample["body"], {sample["table"]: fields.get(sample["table"], {})} if sample.get("table")
                           else {table: fields[table] for table in node.tables or fields if table in fields}, self.zone)
        lines = [{"text": _cut(text), "used": any(path == one or path.startswith(f"{one}.") for one in used)}
                 for text, path in islice(_printed(sample["body"]), BODY + 1)]
        address = sample["address"]
        if address.startswith("/"):
            address = (self.look.deployment.address if self.look.deployment else "").rstrip("/") + address
        request = {"method": words.short(sample["method"], 10), "address": words.middle(_host(address), 160), "lines": lines[:BODY]}
        return Tab({"kind": "arrives", "way": self._way(), "request": request, "fields": {"columns": ["Field", "Column", "Value"], "rows": rows},
                    "proof": _proof(app, node)}, f"The first {BODY} lines" if len(lines) > BODY else None, test)

    def _way(self) -> list[Doc]:
        """O caminho de verdade deste dado, do app até a tabela."""
        look, node, place = self.look, self.node, self.look.place
        way = [{"mark": facts.mark(look, node), "title": facts.name(node), "text": "sends" if node.webhook else "answers"}]
        if node.webhook:
            way += [_stop(*one) for one in RECEIVES[place]]
        elif place == "mac":
            way.append(_stop("mac", "This Mac", _asks(node)))
        else:
            way.append(_stop(*RUNS_ON[place].get(node.runs, RUNS_ON[place]["function"]), "opens the site" if node.runs == "browser" else _asks(node)))
        after = [one for one in look.pipeline.order() if one.kind in ("step", "check") and node.id in look.pipeline.upstream(one.id)]
        if after:
            way.append(_stop("python", "Python", _does(after)))
        if end := self._table():
            way.append({"mark": facts.mark(look, end), "title": facts.name(end), "text": table_of(end)})
        return way

    def live(self) -> Tab:
        """O que entrou no pipeline inteiro, o mais novo em cima."""
        look = self.look
        nodes = {node.id: node for node in look.nodes}
        rows = [{"id": one["key"], "mark": facts.mark(look, nodes[one["source"]]), "title": facts.name(nodes[one["source"]]),
                 "event": words.short(one.get("type") or "", 60),
                 "text": words.short(one["text"], CELL), "at": words.clock(one["at"], self.zone, seconds=True),
                 "took": quick(one["took"]) if one.get("took") else None,
                 "tone": {"ok": "good", "held": "warn"}.get(one["state"], "neutral"), **({"mark_text": "Test"} if one.get("test") else {})}
                for one in (look.seen.feed if look.seen else ()) if one["source"] in nodes]
        return Tab({"kind": "live", "rows": rows, "more": None} if rows else _empty("Nothing arrived yet", "Each event shows up here the moment it arrives."))

    # Linhas -------------------------------------------------------------------------------------------------------------------------------
    def data(self) -> Tab:
        look, node = self.look, self.node
        if not facts.runs(look, node) or look.seen is None:
            return Tab(_empty("No rows yet", "They show up here after it goes live."))
        if look.pipeline.mode == "runs":
            asked = _number(self.query.get("run"))
            run = next((run for run in look.seen.runs if run["id"] == asked), None) if asked else last_run(look, node)
            return self._rows(node, run) if run else Tab(_empty("No rows yet", "They show up here when a run gets here."))
        table = self._table() if node.kind == "source" else node if node.kind == "destination" else None
        return self._rows(table, None) if table else self._changes()

    def _changes(self) -> Tab:
        """Ao vivo, as linhas de um passo seguem direto para a tabela, e não ficam guardadas aqui: mostra as últimas trocas que ele fez."""
        changes = facts.seen(self.look, self.id).get("changes") or ()
        if not changes:
            end = self._table()
            see = act("ui.select", f"See {facts.name(end)}", args={"node": end.id, "tab": "data"}) if end else None
            return Tab(_empty("Rows do not stop here", f"They go straight on to {facts.name(end)}." if end else "They go straight on.", see))
        rows = [{"key": str(number), "cells": [words.short(str(one.get(name) or ""), CELL) for name in ("field", "before", "after")]} for number,
                one in enumerate(changes)]
        columns = [{"id": id, "label": label, "align": "left", "mono": id != "field"} for id,
                   label in (("field", "Column"), ("before", "Before"), ("after", "After"))]
        return Tab({"kind": "data", "columns": columns, "rows": rows, "selected": None, "source": None, "more": None}, "The last values it changed")

    def _rows(self, node: Node, run: Mapping[str, Any] | None) -> Tab:
        reader, chosen = self.parts.watch.reader(self.look.name), self.query.get("row", "")
        number = run["id"] if run else None
        found = reader.rows(node.id, run=number, after=self.query.get("after", ""), limit=ROWS)
        if not found.rows and not self.query.get("after"):
            return Tab(_empty("No rows yet" if not run else "No rows", f"Nothing was saved in {table_of(node)} yet." if not run
                              else f"Run {number} brought none."))
        columns, rows = table(found.rows, found.types, self.zone)
        came = reader.source(node.id, chosen) if chosen else []
        body = {"kind": "data", "columns": columns, "rows": rows, "selected": chosen or None, "source": self._came(node, run, came) if came else None,
                "more": found.more or None}
        return Tab(body, count(table_of(node), len(rows), found.total))

    def _came(self, node: Node, run: Mapping[str, Any] | None, came: Sequence[Doc]) -> Doc:
        look, nodes = self.look, {one.id: one for one in self.look.nodes}
        items = []
        if len(came) == 1:
            [one] = came
            items.append(self._item("Request", _asked(one), [nodes[one["source"]]] if one["source"] in nodes else []))
            if one["seconds"]:
                items.append(self._item("Answer", f"{one['status']} in {quick(one['seconds'])}"))
            items.append(self._item("Collected", self._when(one)))
        else:            # a linha juntou vários registros: o que cada um disse
            for one in came[:6]:
                said = words.listed([words.short(column, 40) for column in one["columns"]], 6)
                origin = nodes.get(one["source"])
                items.append(self._item(facts.name(origin) if origin else one["source"], ". ".join(filter(None, (said, self._when(one)))),
                                        [origin] if origin else []))
        ends = [node] if node.kind == "destination" else []
        if run:
            ends = [one for one in look.nodes if one.kind == "destination" and one.id in run["nodes"] and run["nodes"][one.id]["state"] == "done"
                    and (one.id == node.id or node.kind == "destination" and one.after == node.after or node.id in look.pipeline.upstream(one.id))]
        if ends:
            items.append(self._item("Loaded", (f"Run {run['id']}, " if run else "") + words.listed([facts.name(one) for one in ends]), ends))
        return {"title": "Where this row came from", "items": items}

    def _item(self, label: str, text: str, nodes: Sequence[Node] = ()) -> Doc:
        return {"label": label, "marks": [facts.mark(self.look, node) for node in nodes[:4]], "text": words.short(text, 300), "mono": True}

    def _when(self, one: Mapping[str, Any]) -> str:
        day, by = words.day(one["at"], self.look.now, self.zone), f" by {one['by']}" if one.get("by") else ""
        return ("" if day == "today" else f"{words.sentence(day)}, ") + words.clock(one["at"], self.zone, seconds=True) + by

    # Código e log -------------------------------------------------------------------------------------------------------------------------
    def code(self) -> Tab:
        plan = self._planned()[0] if self.view == "where" else None
        made = {words.visible(path): text for path, text in plan.plan.files.items()} if plan else {}
        changed = {words.visible(one["file"]): one["lines"] for one in plan.files} if plan else {}
        folder, files = self._files()
        paths = [*_molds(made), *changed, *(one for one in files if one not in changed)]
        if not paths:
            return Tab(_empty("Not written yet", f"{facts.agent(self.look)} writes this part when it gets here."))
        asked = self.query.get("file", "")
        path = asked if asked in paths else next((one for one in files if one.endswith(".py")), paths[0]) if not made else paths[0]
        text = made[path] if path in made else self._frozen(plan, path) or _read(folder, path)
        lines = words.visible(text).split("\n")
        lines = lines[:-1] if len(lines) > 1 and not lines[-1] else lines
        shown = [{"n": number, "text": _cut(line), "op": None} for number, line in enumerate(lines[:MOST_LINES], 1)]
        first = 1
        if path == "pipeline.json" and self.node and path not in changed and (block := _block(text, self.node.id)):
            first, last = block                             # um nó sem código é o pedaço dele, com o número de linha de verdade
            shown, lines = [{"n": n, "text": _cut(lines[n - 1]), "op": None} for n in range(first, last + 1)][:MOST_LINES], lines[first - 1:last]
        if path in changed:
            lines, shown = [], [{"n": line["n"], "text": words.visible(line["text"]), "op": line["op"]} for line in changed[path]]
        body = {"kind": "code", "files": [{"path": one, "label": template(self.look.place, one) if one in made else one if one in changed
                                           else one.rpartition("/")[2]} for one in paths], "file": path, "editable": False, "lines": shown}
        here = within(self.look.draft.folder, path) if self.look.draft.folder else None     # o que veio com o Racky não está na pasta da pessoa
        return Tab(body, f"The first {MOST_LINES:,} lines" if len(lines) > MOST_LINES else None,
                   [act("ui.open_file", "Open in editor", args={"path": path, **({"line": first} if first > 1 else {})})] if path not in made and here and here.is_file() else [])

    def _frozen(self, planned: Planned | None, path: str) -> str:
        """O arquivo como está no pacote do plano que espera um sim: é ele que vai rodar, e a pasta pode já ser outra."""
        if planned is None or planned.state not in ("open", "creating", "failed"):
            return ""
        try:
            with zipfile.ZipFile(self.parts.store.of(self.look.name).pack("plans", planned.id)) as pack:
                return pack.read(path if path.startswith(LIBRARY) else f"{OURS}{path}").decode("utf-8", "replace")
        except (OSError, KeyError, zipfile.BadZipFile, Problem):
            return ""

    def _files(self) -> tuple[Path | None, list[str]]:
        """Os arquivos deste nó, como rodam agora ou como estão no rascunho. Um nó sem código é o pedaço dele em pipeline.json."""
        look, node = self.look, self.node
        design = look.live if look.live and (node is None or facts.runs(look, node)) and self.view != "where" else look.draft
        folder, app = design.folder, design.connectors.get(node.connector or "") if node else None
        if folder is None:
            return None, []
        if node and node.code:
            files = [node.code]
        elif app and app.folder:
            here = app.folder
            base = f"racky/library/{here.name}" if app.ours else f"connectors/{here.name}"
            files, folder = [f"{base}/connector.json", f"{base}/connector.py"], here.parent.parent.parent if app.ours else folder
        else:
            files = ["pipeline.json"]
        return folder, [file for file in files if (path := within(folder, file)) and path.is_file()]

    def logs(self) -> Tab:
        look, query = self.look, self.query
        if look.seen is None or not facts.runs(look, self.node):
            return Tab(_empty("No log yet", "It shows up here after it goes live."))
        runs = look.pipeline.mode == "runs"
        number = _number(query.get("run")) or (look.seen.runs[0]["id"] if look.seen.runs else 0) if runs else None
        if number == 0:
            return Tab(_empty("No log yet", "It shows up here when a run starts."))
        found = self.parts.watch.reader(look.name).logs("" if runs else self.id, run=number, after=query.get("after", ""), limit=LINES)
        lines = [(one["at"], one["text"], {"error": "bad", "warn": "warn"}.get(one["level"], "neutral")) for one in reversed(found.rows)]
        if not query.get("after"):
            run = next((run for run in look.seen.runs if run["id"] == number), None)
            lines += self._ours(run["started"] if run else 0, None if run is None or run is look.seen.runs[0] else run["ended"]) if not runs or run else []
        shown = [{"at": words.clock(at, self.zone, seconds=True), "text": text, "tone": tone} for at, text,
                 tone in _told(sorted(lines, key=lambda one: one[0]))]
        if not shown and not found.more:
            return Tab(_empty("Nothing in the log", "This part had nothing to say in the last 30 days."), f"Run {number}" if runs else None)
        return Tab({"kind": "logs", "lines": shown, "more": found.more or None}, f"Run {number}" if runs else None)

    def alerts(self, alert: Alert) -> Tab:
        """O que ele já disse. Quando ele só escreve num destino, é lá que a pessoa lê."""
        look, ends = self.look, [node for node in self.look.nodes if node.id in alert.to]
        see = act("ui.select", f"See {facts.name(ends[0])}", args={"node": ends[0].id, "tab": "data"}) if ends else None
        if look.seen is None or not look.live or alert.id not in [one.id for one in look.live.alerts]:
            return Tab(_empty("No alerts yet", "They show up here after it goes live."))
        if model.NOTICE not in alert.to and ends:
            return Tab(_empty(f"This one writes to {facts.name(ends[0])}", "Each alert is saved there.", see))
        found = self.parts.watch.reader(look.name).alerts(alert.id, after=self.query.get("after", ""), limit=LINES)
        if not found.rows:
            return Tab(_empty("No alerts yet", "It tells you once, on this Mac, and they stay here."))
        return Tab({"kind": "logs", "lines": [{"at": self._when(one), "text": words.short(text, 1000), "tone": "warn"} for one in reversed(found.rows) for text in one["text"].split("\n")],
                    "more": found.more or None})

    def _ours(self, since: float, until: float | None) -> Iterator[tuple[float, str, str]]:
        """O que o Racky fez neste meio tempo e o motor não sabe: um agente olhando o erro, um conserto pronto."""
        look, runs = self.look, self.look.pipeline.mode == "runs"
        for repair in look.repairs:
            if since <= repair.at <= (until or look.now) and (runs or repair.node == self.id):
                yield repair.at, repair.text or f"{words.AGENTS.get(repair.agent, 'Claude')} started on it", "ai"
        for change in look.ready:
            if change.kind == "fix" and since <= change.at <= (until or look.now) and (runs or change.node == self.id):
                yield change.at, "fix ready, waiting for approval", "info"

    # O que espera um sim ------------------------------------------------------------------------------------------------------------------
    def fix(self) -> Tab:
        change, replaced = self._open_change()
        if change is None:
            alone = None if self._wrong() or self.look.mending[0] == self.id else facts.alone(self.look, self.id)
            return self._alone(alone) if alone else self._no_fix()
        hosts = [{"host": words.visible(one["host"]), "text": words.visible(one["text"])} for one in change.hosts]
        label = "Approve and resume" if change.kind == "fix" else "Approve and use it"
        if hosts:
            label = "Approve with new address" if len(hosts) == 1 else "Approve with new addresses"
        tested = [{"text": words.visible(one["text"]), "state": one["state"]}
                  for one in change.tested] or [{"text": "Not tested with real data yet", "state": "waiting"}]
        reads = [words.sentence(words.visible(one)) for one in change.auto.split("; ") if one and one not in SET and not (
            hosts and one.startswith("it talks to a new address"))]
        body = self._read(change) | {"warnings": reads, "tested": [*tested, *([{"text": words.visible(change.undoes), "state": "bad"}] if change.undoes else [])],
                                     "hosts": hosts or None, "held": self._waits(change, label)}
        if replaced:
            return Tab(body, newer=self._newer("The fix changed" if change.kind == "fix" else "The change is different now", "fix"))
        return Tab(body, actions=[act("fix.discard", "Discard", "plain", args={"fix": change.id}),
                                  act("fix.approve", label, "primary", args={"fix": change.id, "hash": change.sha256})])

    def _read(self, change: Change) -> Doc:
        """O que mudou, para ler. Os endereços e o que falta provar são de quem ainda pode dizer não."""
        tested = [{"text": words.visible(one["text"]), "state": one["state"]} for one in change.tested]
        return {"kind": "fix", "why": words.visible(change.why) or None, "warnings": [], "tested": tested, "hosts": None, "held": None, "hash": change.sha256,
                "files": [{"mark": logo("python") if one["file"].endswith(".py") else icon("file"), "file": words.visible(one["file"]),
                           "note": words.visible(one["note"]),
                           "lines": [{"op": line["op"], "text": words.visible(line["text"])} for line in one["lines"]]} for one in change.files]}

    def _alone(self, change: Change) -> Tab:
        """Um conserto que já vale e que ninguém aprovou: lê-se igual, e o botão é o de voltar."""
        undo, body = facts.undo(self.look, change), self._read(change)
        body["tested"] = body["tested"] or [{"text": "Every check passed in the cloud", "state": "ok"}]      # sem isso o motor de lá não o põe no ar
        return Tab(body, f"Live since {words.moment(change.at, self.look.now, self.zone)}", [undo] if undo else [])

    def _waits(self, change: Change, label: str) -> str | None:
        """O que anda de novo com este sim. Um botão que já diz "resume" não precisa da frase numa corrida."""
        look = self.look
        if look.pipeline.mode == "runs":
            run = look.seen.runs[0] if look.seen and look.seen.runs else None
            return f"Run {run['id']} is waiting" if run and run["state"] in ("waiting", "failed") and "resume" not in label else None
        incident = look.seen.open.get(change.incident) if look.seen else None
        return home.waiting_(look, incident) if incident and incident.get("waiting") else None

    def _no_fix(self) -> Tab:
        look, wrong = self.look, self._wrong()
        if look.repair and look.repair.node == self.id:
            return Tab(_empty(f"{words.AGENTS.get(look.repair.agent, 'Claude').split(',')[0]} is fixing it",
                              words.short(look.repair.text, CELL) or "The change shows up here for you to approve."))
        if look.mending[0] == self.id:
            alone = look.seen and look.seen.auto_fix and look.seen.auto_fix.get("on")
            return Tab(_empty(facts.IN_CLOUD, "It goes live by itself if every check passes. If not, it waits here for you." if alone else
                              "The change shows up here for you to approve."))
        if not wrong or wrong[1].get("kind") == "sign_in":
            return Tab(_empty("Nothing to fix", "When a run breaks, the change shows up here for you to approve."))
        id, one = wrong
        start = act("fix.start", f"Fix with {facts.agent(look)}", "primary", args={"incident": id}) if one.get("kind") not in ALONE else None
        tried = look.seen.healed(id) if look.seen else {}
        why = f"Claude tried in the cloud and could not fix it. {words.short(str(tried.get('says') or ''), 200)}".rstrip() if tried.get("state") == "gave_up" else ""
        if one.get("kind") == "shape":
            return Tab(_empty(home.changed(look, one), " ".join(filter(None, (words.short(self._gone(one), 300), why))), start), actions=[self._may_lack(id, one)])
        return Tab(_empty(words.short(one["title"], 100), why or words.short(one["text"], 300), start))

    def _gone(self, one: Mapping[str, Any]) -> str:
        """O que a pessoa precisa saber dos campos que sumiram: o que isso faz na tabela dela e, quando dá para ver, o nome novo."""
        lost = facts.lost(self.look, self.id)
        if len(lost) > 1:
            return words.sentence(f"{words.listed([str(each.get('field') or '') for each in lost], 6)} do not come any more.")
        new = next((str(like["field"]) for like in one.get("similar") or ()), "")
        return " ".join(filter(None, (str(one.get("text") or ""), f"It may be called {new} now." if new else "")))

    def _may_lack(self, id: str, one: Mapping[str, Any]) -> Doc:
        """O campo não vem mais, e está certo assim. Nada se perde: as linhas já foram gravadas sem ele."""
        waiting, lost = one.get("waiting", 0), facts.lost(self.look, self.id)
        args, alone = {"incident": id, **({"all": True} if len(lost) > 1 else {})}, len(lost) < 2
        if one.get("back"):      # já voltou: só falta o que veio sem ele
            return act("discard", "Leave it as it is" if waiting == 1 else "Leave them as they are", "plain", args=args)
        name = words.listed([words.short(str(each.get("field") or "it"), 60) for each in lost], 3)
        saved = f" {home.rows(self.look, one)} {'stays as it was' if waiting == 1 else 'stay as they were'} saved." if waiting else ""
        return act("discard", "It can be empty" if alone else "They can be empty", "plain", args=args, ask=f"Let {name} be empty from now on?{saved}")

    def _newer(self, text: str, tab: str) -> Doc:
        return {"text": text, "action": act("ui.select", "Show it", args={"node": self.id, "tab": tab})}

    def _planned(self) -> tuple[Planned | None, bool]:
        """O plano que já está na tela, ou o último. Um que a pessoa jogou fora, e um apagar que terminou, não contam."""
        last = next((one for one in self.look.plans if one.state != "discarded"), None)
        return _open(self.query.get("shown", ""), last if last and not (last.state == "done" and last.plan.does == "remove") else None, self.look.plans)

    def plan(self) -> Tab:
        planned, replaced = self._planned()
        if planned is None:
            return Tab(_empty("Nothing planned yet", "The plan lists everything it creates, before anything exists.",
                              act("plan.make", "Make a plan", "primary")))
        plan, look, mac = planned.plan, self.look, planned.plan.place == "mac"
        rows = [self._row(planned, item) for item in plan.items if not (planned.state == "done" and item.change == "delete" and plan.does != "remove")]
        lost = [planned.error] if planned.error and all(row["error"] is None for row in rows) else []
        caption = f"{'This Mac' if mac else f'{plan.account.name}, {plan.region}'}{'' if plan.does == 'remove' else f'. {plan.cost}'}"
        keep = {"on": planned.keep_data, "label": "Keep my tables and files"}
        body = {"kind": "plan", "question": self._question(planned), "does": plan.does,
                "columns": [_doing(planned, look.deployment is not None), "Name", "Detail"], "rows": rows,
                "warnings": [words.visible(one) for one in (*lost, *also(planned), *plan.warnings)],
                "steps": [{"text": words.visible(one["text"]), "action": act("ui.open", words.visible(one["title"]), args={"url": one["url"]})
                           if one["url"].startswith("https://") else None} for one in plan.steps], "accounts": [] if mac else self._accounts(planned),
                "files": [{"path": words.visible(path), "label": template(plan.place, path)} for path in _molds(plan.files)],
                "keep_data": keep if plan.does == "remove" and planned.keep_data is not None else None,
                "cost": words.visible(plan.cost), "hash": plan.hash}
        if replaced:
            return Tab(body, words.visible(caption), newer=self._newer("The plan changed", "plan"))
        return Tab(body, words.visible(caption), self._buttons(planned))

    def _row(self, planned: Planned, item: Item) -> Doc:
        state = "done" if planned.state == "done" or item.change == "keep" and planned.state != "open" else planned.rows.get(item.name, "todo")
        return {"mark": self._logo(item), "kind": words.visible(item.service), "name": words.visible(item.name), "detail": words.visible(item.detail),
                "change": item.change, "state": state,
                "public": item.public, "keeps": item.keeps, "error": words.visible(planned.error) or None if state == "failed" else None}

    def _logo(self, item: Item) -> Doc:
        """Um conector do pipeline tem o logo na pasta dele, e o plano só diz `logo.svg`."""
        app = next((app for app in self.look.draft.connectors.values() if app.logo == item.logo and app.title in f"{item.service} {item.detail}"), None)
        if item.logo in ("logo.svg", "logo.png"):
            return logo(f"@{self.look.name}/{app.app}") if app else icon("bolt")
        return logo(item.logo) if item.logo in facts.standard.brands() else {"letters": words.initials(app.title if app else item.service)}

    def _buttons(self, planned: Planned) -> list[Doc]:
        plan, place = planned.plan, words.PLACES[planned.plan.place]
        mac, args, there = plan.place == "mac", {"plan": planned.id, "hash": plan.hash}, {"place": plan.place}   # nem sempre onde ele roda agora
        if planned.state == "creating":
            return []
        if planned.state == "failed":
            if plan.does == "remove":
                return [act("remove", "Try again", "danger", args=there | {"keep_data": planned.keep_data is not False})]
            return [act("remove", "Remove", "danger", args=there), act("plan.make", "Continue", "primary")]
        if planned.state == "done":
            return [act("remove", f"Remove from {'this Mac' if mac else place}", args=there)]
        if plan.does == "remove":
            return [act("plan.discard", "Cancel", "plain", args={"plan": planned.id}),
                    act("plan.approve", f"Delete from {'this Mac' if mac else place}", "danger", args=args)]
        missing = [one for one in self.look.missing if one.connection in planned.missing]
        first = f"Sign in to {words.listed([_inside(words.short(one.title, 40)) for one in missing])} first" if missing else ""
        label = "Update this Mac" if mac and self.look.deployment else "Turn on" if mac else f"{'Update' if self.look.deployment else 'Create in'} {place}"
        return [*([act("fix.keep", "Keep the fix", "outline", args={"plan": planned.id})] if planned.undoes else []), *(sign_in(one) for one in missing[:1]),
                act("plan.approve", label, "primary", args=args, **({"off": first} if first else {}))]

    def _question(self, planned: Planned) -> Doc | None:
        """Onde este passo roda, quando o agente já disse onde o poria."""
        look, node, lanes = self.look, self.node, RUNS_ON.get(planned.plan.place)
        choice = (look.choice.get("claude") or {}).get(self.id)
        if not (node and lanes and choice and planned.state == "open" and planned.plan.does != "remove"):
            return None
        return {"title": f"Where {facts.name(node)} runs", "text": words.short(choice.get("why") or "", 300) or None, "options": [
            {"id": id, "mark": logo(mark), "title": title, "text": f"{facts.agent(look)}'s choice" if id == choice["runs"] else None,
             "selected": id == node.runs} for id, (mark, title) in lanes.items()]}

    def _accounts(self, planned: Planned) -> list[Doc]:
        mine = planned.plan.account
        found: list[Account] = [mine]
        if planned.state == "open":
            try:
                known = self.parts.plans.accounts(planned.plan.place)
                found = known if any(_same(one, mine) for one in known) else [mine, *known]
            except (PlaceError, Problem):
                pass       # sem resposta da nuvem, a do plano continua na tela
        return [{"id": one.choice or one.id, "label": words.visible(one.name), "text": words.visible(", ".join(filter(None, (
                    one.person, planned.plan.region if _same(one, mine) else one.region, one.id if one.id not in (one.name, one.choice) else "")))),
                 "selected": _same(one, mine), **({"off": words.visible(one.problem)} if one.problem else {})} for one in found]

    def terminal(self) -> Tab:
        lines = [{"who": words.visible(one["who"]), "mark": logo(one["logo"]) if one.get("logo") else None, "text": words.visible(one["text"]),
                  "tone": one.get("tone") or "neutral"} for one in self.parts.plans.terminal(self.look.name)]
        if not lines:
            return Tab(_empty("No commands yet", f"Everything Racky runs {facts.on(self.look.place)} shows up here."))
        return Tab({"kind": "terminal", "lines": lines})

    def held(self) -> Tab:
        held = self._holding()
        assert held
        incident, about = held
        found = self.parts.watch.reader(self.look.name).held(incident, after=self.query.get("after", ""), limit=HELD)
        nodes, waiting = {node.id: node for node in self.look.nodes}, max(about["waiting"], len(found.rows))
        held_back = home.waiting_(self.look, about).rsplit(" ", 2)[0]        # "12 orders", sem o "are waiting"
        rows = [{"id": one["key"], "mark": facts.mark(self.look, nodes.get(one["source"], self.node)), "title": words.short(one["title"], 100) or "Event",
                 "text": words.short(one["text"], 300), "at": words.clock(one["at"], self.zone, seconds=True)} for one in found.rows]
        fix = [act("fix.start", f"Fix with {facts.agent(self.look)}", args={"incident": incident})] if about.get("kind") not in ALONE and not (
            about.get("back") or self._change() or self.look.mending[0]) else []
        if about.get("kind") == "shape":  # já foram gravadas, sem o campo: mandar de novo só adianta com o conserto, que faz isso sozinho
            return Tab({"kind": "held", "rows": rows, "more": found.more or None}, f"{words.count(len(rows))} of {words.count(waiting)}",
                       [self._may_lack(incident, about), *fix])
        return Tab({"kind": "held", "rows": rows, "more": found.more or None}, f"{words.count(len(rows))} of {words.count(waiting)}", [
            act("discard", "Discard", "plain", args={"incident": incident}, ask=f"Discard {held_back}? {'It' if waiting == 1 else 'They'} will not be saved."), *fix,
            act("release", "Send it again" if waiting == 1 else "Send them again", args={"incident": incident})])

    # Versões, construção e login ----------------------------------------------------------------------------------------------------------
    def versions(self) -> Tab:
        look, versions = self.look, self.look.versions
        if not versions:
            return Tab(_empty("No versions yet", "The first one shows up here when it goes live."))
        runs = (look.seen.code.get("version") if look.seen else "") or (look.deployment.version if look.deployment else "")
        current = next((one for one in reversed(versions) if one.version == runs), versions[-1])
        return Tab({"kind": "versions", "rows": [self._version(one, one is current) for one in reversed(versions)]})

    def _version(self, one: Version, current: bool) -> Doc:
        look = self.look
        lost = [] if current else undone(look.versions, one.files)
        worst = next((version for version in lost if version.kind == "fix"), lost[0] if lost else None)
        by = {"app": "You", "web": "You", "auto": f"{facts.agent(look)}, by itself"}.get(one.by, words.AGENTS["cloud"])
        return {"version": one.number, "at": words.sentence(words.moment(one.at, look.now, self.zone)), "by": by, "why": words.short(one.why, 300),
                "current": current, "action": None if current or look.deployment is None else facts.back(one.number),
                "text": words.short(undoing(worst, look.versions, look.pipeline, look.now) + (f" and {len(lost) - 1} more" if len(lost) > 1 else ""), 300) if worst else None}

    def asked_(self) -> Tab:
        """O pedido ainda está sendo lido: não há parte nenhuma para mostrar."""
        return Tab({"kind": "empty", "title": facts.making(self.look) or "Not started", "text": words.short(self.look.link.asked, 300), "action": None})

    def build(self) -> Tab:
        """Cada linha é um fato do serviço: `docs` e `code` são o que está sendo feito agora, os dois testes são o que já passou."""
        look, stage = self.look, self.look.stages[self.id]
        names = [name for name, _ in STEPS]
        at = names.index("code" if stage.name == "stopped" else stage.name)
        done = set(names[:at + (stage.name in ("sample test", "real test"))]) - ({"sign-in"} if any(self.id in one.nodes for one in look.missing) else set())
        skip = () if self.app and not self.app.optional else ("sign-in",) if self.app else ("docs", "sign-in")
        checks = [{"text": text, "state": "ok" if name in done else "waiting"} for name, text in STEPS if name not in skip]
        planned = stage.done or look.plan is not None and look.plan.state == "open"
        text = "It goes live when you approve the plan." if planned else "It goes live when all pass."
        if stage.name == "stopped" and stage.text:
            text = words.short(stage.text, 300)
        return Tab({"kind": "build", "checks": checks, "progress": stage.progress, "text": text})

    def needs(self, missing: Missing) -> Tab:
        title = words.short(missing.title, 60)
        does = "saving there" if self.node.kind == "destination" else "asking for new data" if not self.node.webhook else "getting new data"
        first = f"Racky starts {does}" if self.look.deployment else f"{facts.agent(self.look)} can finish this part. Nothing runs before you approve the plan"
        said = {"new": (f"{title} needs you once", f"Sign in and {first}."),
                "again": (f"{title} needs you again", f"Sign in and Racky goes on {does}."),
                "place": (f"{title} needs you once", missing.text), "allow": (f"{title} needs your OK", missing.text)}
        head, text = said.get(missing.why, ("Your Keychain is locked", words.KEYCHAIN.get(missing.why, missing.text)))
        return Tab(_empty(head, words.short(text, 300), sign_in(missing, self.id)))

    # Ajustes ------------------------------------------------------------------------------------------------------------------------------
    def settings(self) -> Tab:
        groups = self._pipeline_settings() if self.id == "pipeline" else self._when_it_runs() if self.node is None else self._node_settings(self.node)
        if not groups:
            return Tab(_empty("Nothing to set here", f"Ask {facts.agent(self.look)} to change how it works."))
        return Tab({"kind": "settings", "groups": groups}, actions=[act("settings.save", "Save", "primary", args={"node": self.id})])

    def _when_it_runs(self) -> list[Doc]:
        timing, look = self.look.pipeline.schedule, self.look
        assert timing
        soon = f"Next: {words.moment(timing.next(look.now), look.now, timing.zone)}" if look.deployment and not facts.stopped(look) else None
        return [{"title": "When it runs", "fields": _timing(timing, soon)}]

    def _pipeline_settings(self) -> list[Doc]:
        pipeline, look = self.look.pipeline, self.look
        fixing = [_field("repair.agent", "Who fixes it", "choice", look.link.agent, options=list(facts.CODES.items()))]
        if look.place != "mac":
            help = f"Up to this many dollars a day, in your {words.PLACES[look.place]} account. 0 waits for your Mac."
            fixing.append(_field("limits.repair_usd_per_day", "Fix with this Mac closed", "number", pipeline.limits.get("repair_usd_per_day", 0), help))
        most = pipeline.limits.get("events_per_day", model.EVENTS_PER_DAY)
        about = [_field("zone", "Time zone", "text", pipeline.zone),
                 _field("limits.events_per_day", "Events a day", "number", most, "Racky pauses when it gets there. Nothing is lost.")]
        return [{"title": "This pipeline", "fields": about}, {"title": "When something breaks", "fields": fixing}]

    def _node_settings(self, node: Node) -> list[Doc]:
        app, groups = self.app, []
        if node.kind == "source" and app and (starts := _starts(node, app)):
            groups.append({"title": "How it starts", "fields": starts})
        given = [_setting(one, node.config.get(one["name"])) for one in app.settings
                 if one.get("on") not in ("connection", "read" if node.kind == "destination" else "write") and one.get("type") != "object"] if app else []
        if app and node.kind == "destination" and len(ways := (app.writes or {}).get("how") or ()) > 1:
            names = {"merge": "Update the row that is there", "append": "Always add a row", "replace": "Replace the whole table"}
            given.append(_field("how", "When it saves", "choice", node.how, options=[(way, names[way]) for way in ways]))
        if given:
            groups.append({"title": "Where it goes" if node.kind == "destination" else "What it brings", "fields": given})
        if app and node.connection:
            saved = next((one for one in self.parts.connections.saved() if one["id"] == node.connection), None)
            asked = any(node.id in one.nodes for one in self.look.missing)   # nem todo app diz o nome da conta
            account = words.short(saved.get("account") or ("" if asked else "Signed in"), 100) if saved else ""
            groups.append({"title": "Account", "fields": [_field("connection", words.short(app.title, 60), "sign_in", account)]})
        return groups


# ---- peças que a tela Data também usa


def downstream(pipeline: model.Pipeline, id: str) -> list[Node]:
    """Os destinos onde o dado deste nó chega, na ordem do dado."""
    if all(one.id != id for one in pipeline.nodes):
        return []
    return [one for one in pipeline.order() if one.kind == "destination" and (one.id == id or id in pipeline.upstream(one.id))]


def is_table(look: Look, node: Node) -> bool:
    """Um destino que escreve para gente (uma mensagem no Slack) não é uma tabela."""
    app = facts.connector(look, node)
    return node.kind == "destination" and app is not None and all(one.get("name") != "text" for one in app.settings)


def last_run(look: Look, node: Node) -> Mapping[str, Any] | None:
    """A última corrida que deixou linhas neste nó."""
    return next((run for run in look.seen.runs if run["nodes"].get(node.id, {}).get("files")), None) if look.seen else None


def table_of(node: Node) -> str:
    """O nome da tabela de um destino, como a pessoa o vê lá."""
    return words.short(str(next((node.config[name] for name in ("table", "tab", "folder", "path", "channel") if node.config.get(name)), node.title)), 60)


def table(rows: Sequence[Mapping[str, Any]], types: Mapping[str, str], zone: str) -> tuple[list[Doc], list[Doc]]:
    """Colunas e células. Número e data em letra de largura igual; número à direita. O valor aparece como foi guardado."""
    names = list(dict.fromkeys([*types, *(name for row in rows for name in row if name[0] != "_")]))
    columns = [{"id": name, "label": words.short(name, 60), "align": "right" if types.get(name) in NUMBERS else "left",
                "mono": types.get(name) in (*NUMBERS, *MOMENTS)} for name in names]
    return columns, [{"key": row["_key"], "cells": [cell(row.get(name), types.get(name), zone) for name in names]} for row in rows]


def cell(value: Any, type: str | None, zone: str) -> str:
    return words.short(clean.show(value, type if type in MOMENTS else None, zone=zone), CELL)


def count(name: str, shown: int, total: int | None) -> str:
    """"hotel_prices, 5 of 1,291 rows". Sem o total, só o que está na tela."""
    return f"{name}, {words.many(shown, 'row')}" if total is None or total <= shown else f"{name}, {words.count(shown)} of {words.many(total, 'row')}"


# ---- contas pequenas


def daily(timing: Timing) -> str:
    """O título da caixa do começo: "Daily", "Mondays", "Every 6 hours"."""
    said = timing.words().rpartition(",")[0] or timing.words()
    return "Daily" if said == "Every day" else said


def quick(seconds: float) -> str:
    """34 ms, 0.32 s, 38 s"""
    if seconds < 0.1:
        return f"{max(1, round(seconds * 1000))} ms"
    return f"{seconds:.2f} s" if seconds < 1 else words.took(seconds)


def template(place: str, path: str) -> str:
    """Como o molde do plano se chama. Na AWS são dois, e o do dado fica quando o resto sai."""
    if place == "aws":
        return "CloudFormation, files" if path.endswith("-data.json") else "CloudFormation"
    return words.visible(path.rpartition("/")[2])


def _molds(files: Iterable[str]) -> list[str]:
    """O que corre primeiro, e o do dado depois."""
    return sorted(files, key=lambda path: path.endswith("-data.json"))


def sign_in(missing: Missing, node: str = "") -> Doc:
    title, args = words.short(missing.title, 60), {"provider": missing.app, "node": node or missing.nodes[0]}
    if missing.why in ("locked", "denied"):         # o Keychain, não o app
        return act("vault.unlock", "Unlock", "primary")
    return act("sign_in", f"{'Allow' if missing.why == 'allow' else 'Sign in to'} {_inside(title)}", "primary", args=args)


def _inside(title: str) -> str:
    """O nome no meio de uma frase: "your mailbox"."""
    return title.replace("Your ", "your ", 1) if title.startswith("Your ") else title


def also(planned: Planned) -> list[str]:
    """O que um plano faz além de criar e mudar recursos: o que ele desfaz, para onde o código novo fala e que arquivos são outros."""
    files = words.listed([one["file"] for one in planned.files], 6)
    return [*planned.undoes, *(f"New address: {one['host']}. {one['text']}" for one in planned.hosts),
            *([f"This also changes the code that runs: {files}. Read it in Code."] if files else [])]


def _open(shown: str, now: Any, every: Iterable[Any]) -> tuple[Any, bool]:
    """O que fica na tela: o que a pessoa está lendo, mesmo que já haja outro no lugar. O que ela aprovou sai sozinho."""
    old = next((one for one in every if one.id == shown), None) if shown else None
    if old is None or now is not None and now.id == old.id:
        return now, False
    if old.state not in ("ready", "open", "stale", "discarded") or now is None and old.state == "discarded":
        return now, False
    return old, True


def _doing(planned: Planned, exists: bool) -> str:
    mac, does = planned.plan.place == "mac", planned.plan.does
    if does == "remove":
        return {"creating": "Deleting", "failed": "Deleting stopped"}.get(planned.state, "Will delete")
    if planned.state not in ("open", "discarded"):
        return {"creating": "Turning on" if mac else "Creating", "failed": "Stopped" if mac else "Creation stopped",
                "done": "Turned on" if mac else "Created"}[planned.state]
    return "Will change" if does == "code" else "Will turn on" if mac else "Will create"


def _empty(title: str, text: str, action: Doc | None = None) -> Doc:
    return {"kind": "empty", "title": title, "text": text, "action": action}


def _stop(mark: str, title: str, text: str) -> Doc:
    return {"mark": logo(mark), "title": title, "text": text}


def _asks(node: Node) -> str:
    said = node.timing.words() if node.timing else ""
    return f"asks {said[:1].lower()}{said[1:]}" if said else "asks for new data"


def _does(nodes: Sequence[Node]) -> str:
    """cleans and joins, quando os passos são isso; senão, quantos são."""
    known = ["joins" if one.match else "checks" if one.kind == "check" else "cleans" if one.id.startswith("clean") else "" for one in nodes]
    return words.listed(list(dict.fromkeys(known))) if all(known) else words.many(len(nodes), "step")


def _proof(app: Connector | None, node: Node) -> Doc | None:
    if not (app and app.receives and node.webhook):
        return None
    what = "The secret is" if (app.receives.get("signature") or {}).get("scheme") in ("token", "basic", "google_channel", "microsoft") else "Signature"
    return {"icon": "shield", "text": f"{what} checked on every event. Repeats are dropped.", "tone": "good"}


def _same(one: Account, other: Account) -> bool:
    return (one.id, one.choice) == (other.id, other.choice)


def _number(given: str | None) -> int:
    return int(given) if given and given.isdecimal() and len(given) < 12 else 0


def _host(address: str) -> str:
    return address.partition("://")[2] or address


def _asked(one: Mapping[str, Any]) -> str:
    return f"{one['method']} {_host(one['address'])}".strip()


def _block(text: str, id: str) -> tuple[int, int] | None:
    """A primeira e a última linha do objeto deste nó dentro de "nodes", como a pessoa escreveu."""
    try:
        whole, start = json.JSONDecoder(), text.index("[", re.search(r'"nodes"\s*:', text).end()) + 1  # type: ignore[union-attr]
        while (at := text.find("{", start)) >= 0 and not text[start:at].strip(" \t\r\n,"):
            node, start = whole.raw_decode(text, at)
            if node.get("id") == id:
                return text.count("\n", 0, at) + 1, text.count("\n", 0, start) + 1
    except (ValueError, AttributeError):   # um rascunho pela metade: aparece inteiro
        pass
    return None


def _cut(line: str) -> str:
    line = words.visible(line)
    return line if len(line) <= WIDEST else f"{line[:WIDEST]}…"


def _read(folder: Path | None, path: str) -> str:
    file = within(folder, path) if folder else None
    return file.read_bytes().decode("utf-8", "replace") if file and file.is_file() else ""


def _told(lines: Sequence[tuple[float, str, str]]) -> Iterator[tuple[float, str, str]]:
    """O mesmo erro em cada tentativa se lê uma vez: "try 2 failed after a 25 s wait" quer dizer que o motivo foi o de antes."""
    before = ""
    for at, text, tone in lines:
        if found := re.fullmatch(r"(\S+ try \d+ failed)( after a \d+ s wait)?: (.*)", text, re.DOTALL):
            text = found[1] + (found[2] or "") + ("" if found[3] == before and found[2] else f": {found[3]}")
            before = found[3]
        yield at, words.short(text, 1000), tone


# ---- campos de um ajuste


def _field(id: str, label: str, type: str, value: Any, help: str | None = None, options: Iterable[tuple[str, str]] | None = None) -> Doc:
    return {"id": id, "label": label, "help": help, "type": type, "value": value,
            "options": [{"id": one, "label": text} for one, text in options] if options else None, "error": None}


def _timing(timing: Timing, soon: str | None, prefix: str = "") -> list[Doc]:
    if timing.every:
        return [_every(f"{prefix}every", "How often", timing, soon, ("15m", "1h", "6h", "1d"), never=False)]
    days = [str(day) for day in (range(7) if timing.days is None else timing.days)]
    return [_field(f"{prefix}at", "Time", "time", timing.at),
            _field(f"{prefix}days", "Days", "list", days, options=[(str(n), day) for n, day in enumerate(DAYS)]),
            _field(f"{prefix}zone", "Time zone", "text", timing.zone, soon)]


def _every(id: str, label: str, timing: Timing | None, help: str | None, choices: Sequence[str], *, never: bool) -> Doc:
    """O valor de agora está sempre entre as opções, mesmo que não seja uma das de sempre."""
    now = timing.json().get("every", "") if timing else ""
    known = {one: replace(Timing(), every=int(one[:-1]) * {"m": 60, "h": 3600, "d": 86400}[one[-1]]) for one in (*choices, *([now] if now else []))}
    options = [(one, every.words()) for one, every in sorted(known.items(), key=lambda pair: pair[1].every or 0)]
    return _field(id, label, "choice", now, help, [*options, *([("", "Never")] if never else [])])


def _starts(node: Node, app: Connector) -> list[Doc]:
    if not node.triggers:
        return []        # numa corrida com horário, quem começa é o relógio do pipeline
    title, fields = words.short(app.title, 60), []
    if app.receives:
        fields.append(_field("start.webhook", "Receive webhooks", "switch", node.webhook, f"{title} calls Racky when something happens."))
    if app.asks and node.timing and node.timing.at:
        fields += _timing(node.timing, None, "start.")
    elif app.asks:
        fields.append(_every("start.every", "Also ask", node.timing, "Catches what a webhook may have missed.", ("1h", "6h"), never=True) if app.receives else
                      _every("start.every", "Ask", node.timing, f"How often Racky asks {title} for new data.", ("5m", "15m", "1h", "6h"), never=False))
    return fields


def _setting(one: Mapping[str, Any], value: Any) -> Doc:
    """Um campo que o conector pede, com as palavras dele. Uma lista se escreve com vírgulas."""
    kind = one.get("type") if one.get("type") in ("number", "switch", "choice", "time") else "text"
    options = [(str(name), words.short(str(name), 60)) for name in one.get("options") or ()] if kind == "choice" else None
    given = ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else value if value is not None else False if kind == "switch" else ""
    return _field(f"config.{one['name']}", words.short(str(one.get("title") or one["name"]), 60), kind,
                  words.visible(given) if isinstance(given, str) else given,
                  words.short(str(one["hint"]), 200) if one.get("hint") else None, options)


# ---- o corpo de um aviso


def _printed(value: Any, path: str = "", before: str = "", after: str = "", indent: str = "") -> Iterator[tuple[str, str]]:
    """O JSON em linhas, cada uma com o caminho do que ela mostra. Posição numa lista não entra no caminho."""
    if not isinstance(value, (Mapping, list)) or not value:
        text = value if isinstance(value, str) and not path and not before else json.dumps(value, ensure_ascii=False)
        return (yield from ((f"{indent}{before}{line}{after}", path) for line in text.split("\n")))
    pair = "{}" if isinstance(value, Mapping) else "[]"
    yield f"{indent}{before}{pair[0]}", path
    items = [(f"{json.dumps(str(name), ensure_ascii=False)}: ", f"{path}.{name}" if path else str(name), one) for name,
             one in value.items()] if isinstance(value, Mapping) else [("", path, one) for one in value]
    for number, (label, where, one) in enumerate(items, 1):
        yield from _printed(one, where, label, "," if number < len(items) else "", f"{indent}  ")
    yield f"{indent}{pair[1]}{after}", path


def _used(body: Any, tables: Mapping[str, Mapping[str, Any]], zone: str) -> tuple[set[str], list[list[str]]]:
    """Os caminhos do corpo que viram coluna, e cada um com o valor que ficou. Há app que embrulha o registro (`data.object`): vale o pedaço do corpo e
    a tabela em que mais campos aparecem."""
    best: tuple[int, str, Any, list[tuple[str, str]], Mapping[str, Any]] = (0, "", None, [], {})
    for prefix, item in _pieces(body):
        for fields in tables.values():
            hits = [(column, path) for column, about in fields.items() if (path := _hit(item, str(about.get("from") or column)))]
            if len(hits) > best[0]:
                best = (len(hits), prefix, item, hits, fields)
    _, prefix, item, hits, fields = best
    if not hits:
        return set(), []
    row = clean.item(item, fields)[0]
    return ({f"{prefix}.{path}".lstrip(".") for _, path in ((column, re.sub(r"\[[^\]]*\]|\.\d+(?=\.|$)", "", path)) for column, path in hits)},
            [[words.short(path, 100), words.short(column, 60), words.short(clean.show(row[column], zone=zone), CELL)] for column,
             path in hits if row.get(column) is not None])


def _hit(item: Any, paths: str) -> str:
    return next((path for one in paths.split("|") if (path := one.strip()) and clean.pick(item, path) is not None), "")


def _pieces(body: Any) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """O corpo e os objetos dentro dele, de fora para dentro."""
    waiting, seen = [("", body)], 0
    while waiting and seen < 200:
        path, one = waiting.pop(0)
        if isinstance(one, list) and one:
            waiting.append((path, one[0]))
        elif isinstance(one, Mapping):
            seen += 1
            yield path, one
            waiting += [(f"{path}.{name}" if path else str(name), inner) for name, inner in one.items() if isinstance(inner, (Mapping, list))]
