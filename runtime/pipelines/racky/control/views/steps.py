"""A vista Steps de um pipeline que roda por horário: cada passo com o que ele fez na última corrida, e a faixa das últimas 30."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from racky import checks, clean
from racky.control import words
from racky.control.look import Look
from racky.control.views import facts, layout, live
from racky.control.views.facts import Doc, act, icon
from racky.model import Node, Pipeline

ADD = act("ui.add", "Add a step", "plain", icon="plus")
DOING = {"source": "Reading", "step": "Working on", "check": "Checking", "destination": "Writing"}
VERBS = {"clean": "Cleaning", "join": "Joining"}
_REQUEST = re.compile(r"(GET|POST|PUT) /\S*")


def canvas(look: Look) -> Doc:
    nodes = look.nodes
    boxes = [start(look), *(card(look, node) for node in nodes)] if nodes else []
    links = [*(("start", node.id) for node in nodes if node.kind == "source"), *((before, node.id) for node in nodes for before in node.after)]
    for alert in look.pipeline.alerts:
        boxes.append(live.bell(look, alert) | {"role": "destination", "drag": True})
        links.append((alert.node, alert.id))
    spots = {**look.pipeline.layout.get("steps", {}), **look.positions}
    moved = {id: (at[0], at[1]) for id, at in spots.items()}
    ghost = {"id": "add", "shape": "ghost", "title": ADD["label"], "state": "idle", "drag": False, "action": ADD}
    return live.named(layout.steps(boxes, links, moved=moved, ghost=ghost))


def start(look: Look) -> Doc:
    title, text, next = clock(look.pipeline)
    foot = next(look) if look.live and callable(next) else ""
    if facts.stopped(look):
        foot = "Paused"
    return {"id": "start", "shape": "card", "mark": icon("clock"), "title": title, "text": text, "mono": False, "state": "ok" if look.live else "idle",
            "drag": True, "body": [],
            "foot": {"text": foot, "tone": "neutral"} if foot else None, "role": "start"}


def clock(pipeline: Pipeline) -> tuple[str, str, Any]:
    """O que começa uma corrida: o nome, a hora, e como dizer a próxima."""
    timing = pipeline.schedule
    if timing is None:
        return "Start", "When you press Run now", None

    def coming(look: Look) -> str:
        at, zone = timing.next(look.now), timing.zone if timing.at else pipeline.zone
        day = words.day(at, look.now, zone)
        return f"Next: {words.clock(at, zone) if day == 'today' else day}"
    if timing.every:
        return "Clock", timing.words(), coming
    when, _, at = timing.words().rpartition(", ")
    return "Daily" if when == "Every day" else when, at, coming


def card(look: Look, node: Node) -> Doc:
    state = facts.state(look, node)
    mine = last(look, node)
    text, mono = says(look, node)
    body = _body(look, node, state.state, mine)
    foot = state.text or (_did(look, node, mine) if state.state == "ok" and mine else _doing(look, node) if state.state == "running" else "")
    return {"id": node.id, "shape": "card", "mark": facts.mark(look, node), "title": facts.name(node), "text": text, "mono": mono, "state": state.state,
            "drag": True, "body": body,
            "foot": {"text": foot, "tone": state.tone} if foot else None, "role": node.kind}


def last(look: Look, node: Node) -> Mapping[str, Any] | None:
    """O que este nó fez na última corrida."""
    return look.seen.runs[0]["nodes"].get(node.id) if look.seen and look.seen.runs else None


def says(look: Look, node: Node) -> tuple[str, bool]:
    """A segunda linha: onde lê, qual função, em que tabela grava."""
    if node.kind == "source":
        if node.runs == "browser":
            return ("Its own computer" if look.place == "mac" else "Cloud computer"), False
        text = words.short(node.text, 80)
        return (text, bool(_REQUEST.fullmatch(text))) if text else (words.middle(_place(node) or _host(look, node), 40), True)
    if node.kind == "check":
        return words.many(len(node.rules) or 1, "check"), False
    if node.kind == "destination":
        return (words.middle(_place(node), 40), True) if _place(node) else (words.short(node.text, 80), False)
    if node.code:
        return f"{words.short(node.function or node.id.replace('-', '_'), 40)}()", True
    return words.short(node.text, 80) or ("same person, one row" if node.match else ""), False


def _place(node: Node) -> str:
    return next((str(node.config[key]) for key in ("table", "path", "channel", "file") if node.config.get(key)), "")


def _host(look: Look, node: Node) -> str:
    """Um endereço que só a conexão sabe (`{host}`) não é nome para mostrar."""
    app = facts.connector(look, node)
    return next((host for host in app.hosts if "{" not in host), app.title) if app else ""


def _did(look: Look, node: Node, mine: Mapping[str, Any]) -> str:
    if node.kind == "check":
        return "All pass"
    if wrote := mine.get("wrote"):
        return f"{words.many(wrote['files'], 'file')}, {words.size(wrote['bytes'])}"
    rows = words.many(mine.get("rows") or 0, "row")
    if node.kind == "destination":
        return f"{rows} {'upserted' if node.how == 'merge' else 'added'}"
    return f"{rows} in {words.took(mine.get('seconds') or 0)}"


def _doing(look: Look, node: Node) -> str:
    coming = [last(look, one) for one in look.nodes if one.id in node.after]
    rows = max((one.get("rows") or 0 for one in coming if one), default=0)
    verb = VERBS.get(node.id.split("-")[0], DOING[node.kind]) if node.kind == "step" else DOING[node.kind]
    return f"{verb} {words.many(rows, 'row')}" if rows else {"source": "Reading", "step": "Working"}.get(node.kind, verb)


def _body(look: Look, node: Node, state: str, mine: Mapping[str, Any] | None) -> list[Doc]:
    if node.kind == "check":
        done = {one["title"]: one["state"] for one in (mine or {}).get("checks") or ()} if state in ("ok", "failed") else {}
        lines = [{"text": words.short(title, 60), "state": done.get(title, "waiting")} for title in map(checks.title, node.rules[:5])]
        return [{"type": "checks", "lines": lines}] if lines else []
    peek = look.seen.peeks.get(node.id) if look.seen else None
    lines = _pairs(peek or {}, 3 if node.kind == "source" else 2)
    if node.kind == "step":
        return [{"type": "pairs", "dim": state != "ok", "lines": lines}] if lines else []
    if node.kind == "source" and node.runs == "browser":
        return [{"type": "page", "address": _address(look, node), "lines": lines, "bar": _bar((peek or {}).get("request"))}]
    return []


def _pairs(peek: Mapping[str, Any], most: int) -> list[list[str]]:
    """Duas colunas que dizem de que linha se trata e quanto: o primeiro texto e o primeiro número."""
    rows, types = list(peek.get("rows") or ())[:most], peek.get("types") or {}
    if not rows:
        return []
    keys = [key for key in rows[0] if not key.startswith("_")]
    amounts = [key for key in keys if types.get(key) in ("money", "number", "percent")] or [key for key in keys if re.search(r"\d", str(rows[0][key]))]
    names = [key for key in keys if key not in amounts]
    shown = [*names[:1], *amounts[:1]] if names and amounts else keys[:2]
    return [[words.short(clean.show(row.get(key), types.get(key)) if row.get(key) is not None else "", 28) for key in shown]
            for row in rows] if len(shown) == 2 else []


def _address(look: Look, node: Node) -> str:
    url = next((str(one) for one in node.config.values() if str(one).startswith("https://")), "")
    return words.middle(url.removeprefix("https://").split("?")[0].rstrip("/") or _host(look, node) or facts.name(node), 60)


def _bar(request: Mapping[str, Any] | None) -> Doc | None:
    if not request:
        return None
    path = re.sub(r"^https?://[^/]*", "", str(request["address"])).split("?")[0] or "/"
    return {"text": f"{request['method']} {words.middle(path, 40)} {request['status']}", "tone": "bad" if request["status"] >= 400 else "neutral"}


# ---- a faixa


def strip(look: Look) -> Doc:
    runs = list(reversed(look.seen.runs[:30])) if look.seen else []
    kinds = [facts.ran(look, run) for run in runs]
    bars = [{"h": facts.height(look, run), "tone": kind.tone, "run": run["id"], "title": _called(run, kind)} for run, kind in zip(runs, kinds)]
    if not runs:
        return {"kind": "runs", "label": "Runs", "bars": [], "text": "None yet", "action": None}
    if (going := runs[-1])["state"] == "running":
        text, action = f"Run {going['id']} started at {words.clock(going['started'], look.pipeline.zone)}", None
    else:
        text, action = facts.listed(kinds), None if facts.stopped(look) else _replay(look, going)
    return {"kind": "runs", "label": f"Last {len(runs)} runs" if len(runs) > 1 else "Last run", "bars": bars, "text": text, "action": action}


def _called(run: Mapping[str, Any], kind: facts.Ran) -> str:
    more = {"fixed": f"fixed by {kind.by}", "waiting": "waiting for you", "failed": "failed", "stopped": "stopped", "running": "running"}.get(kind.kind)
    return f"Run {run['id']}, {more}" if more else f"Run {run['id']}"


def _replay(look: Look, run: Mapping[str, Any]) -> Doc:
    """Repetir usa os arquivos que a corrida leu: sem todos eles não há o que repetir."""
    unread = [id for id, node in run["nodes"].items() if any(one.id == id and one.kind == "source" for one in look.nodes) and not node.get("raw")]
    off = f"Run {run['id']} stopped before it read everything." if unread else ""
    return act("replay", f"Replay run {run['id']}", "plain", icon="replay", args={"run": run["id"]}, **({"off": off} if off else {}))


def badge(look: Look) -> Doc:
    if facts.running(look):
        return {"text": "Running", "tone": "neutral"}
    if not look.live:
        return {"text": "Being built", "tone": "ai"}
    runs = look.seen.runs if look.seen else ()
    if not runs:
        return {"text": "No runs yet", "tone": "neutral"}
    kind = facts.ran(look, runs[0]).kind
    return {"waiting": {"text": "Waiting", "tone": "neutral"}, "failed": {"text": "Run failed", "tone": "bad"},
            "stopped": {"text": "Stopped", "tone": "neutral"}}.get(kind, {"text": "Healthy", "tone": "good"})
