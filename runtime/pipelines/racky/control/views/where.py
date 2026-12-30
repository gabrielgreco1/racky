"""A vista Where it runs: uma faixa por peça do lugar. Mostra o rascunho, que é o que o próximo plano cria; o que já existe igual aparece como está."""

from __future__ import annotations

from racky.control import words
from racky.control.look import Look
from racky.control.views import facts, layout, live, steps
from racky.control.views.facts import Doc, icon, logo
from racky.model import Node

NEEDS = {"browser": "needs a real browser", "function": "short steps", "job": "long or heavy steps"}
PIECES = {
    "aws": {"clock": ("aws_eventbridge", "EventBridge"), "browser": ("aws_fargate", "Fargate browser"), "function": ("aws_lambda", "Lambda"),
            "job": ("aws_fargate", "Fargate")},
    "gcp": {"clock": ("gcp_scheduler", "Cloud Scheduler"), "browser": ("gcp_run", "Cloud Run job"), "function": ("gcp_run", "Cloud Run"),
            "job": ("gcp_run", "Cloud Run job")},
    "azure": {"clock": ("azure_timer", "Timer"), "browser": ("azure_container_apps", "Container job"), "function": ("azure_functions", "Functions"),
              "job": ("azure_container_apps", "Container job")}}
MOST = 6         # neste Mac, até tantas fontes cada uma tem a caixa dela


def canvas(look: Look) -> Doc:
    if look.draft.place == "mac":
        return _here(look)
    place, runs = PIECES[look.draft.place], look.pipeline.mode == "runs"
    ends = _ends(look)
    found = any(node.connection in look.found for node in ends)
    data = {"id": "data", "mark": logo(look.draft.place) if found else icon("table"), "title": "Your data", "text": "found in your account" if found
            else "where it ends up", "drop": None}
    lanes = [{"id": id, "mark": logo(mark), "title": title, "text": NEEDS.get(id) or ("starts the run" if runs else "checks every minute"), "drop": id
              if id in NEEDS else None}
             for id, (mark, title) in place.items()] + [data]
    boxes, links = _boxes(look)
    start = _start(look) if any(a == _clock(look) for a, _ in links) else None
    return live.named(layout.where(lanes, start, boxes, [_end(look, node) for node in ends], links, making=bool(look.plan and look.plan.state == "creating")))


def first(look: Look) -> str:
    alone = look.draft.place == "mac" and len([node for node in look.nodes if node.kind == "source"]) <= MOST
    boxes = [] if alone else _boxes(look)[0]
    return boxes[0]["id"] if boxes else look.nodes[0].id


def _clock(look: Look) -> str:
    return "start" if look.pipeline.mode == "runs" else "clock"


def _start(look: Look) -> Doc:
    if look.pipeline.mode == "runs":
        title, text, _ = steps.clock(look.pipeline)
    else:
        asked = [node.timing for id, nodes in live.arrivals(look).items() if id not in ("webhooks", "sites") for node in nodes if node.timing]
        title, text = "Clock", live.often(asked or [node.timing for node in look.nodes if node.timing])
    return _card(_clock(look), icon("clock"), title, text, "ok" if look.live else "new")


def _card(id: str, mark: Doc, title: str, text: str | None, state: str, **more: object) -> Doc:
    return {"id": id, "shape": "card", "mark": mark, "title": title, "text": text, "mono": False, "state": state, "drag": False, "body": [], "foot": None,
            **more}


def _ends(look: Look) -> list[Node]:
    return [node for node in look.nodes if node.kind == "destination"]


def _planned(look: Look, node: Node) -> Node:
    """Como este nó está no rascunho."""
    return next((one for one in look.draft.nodes if one.id == node.id), node)


def _boxes(look: Look) -> tuple[list[Doc], list[tuple[str, str]]]:
    """Os passos, cada um com a faixa dele, e as setas. Ao vivo os apps vêm juntos, uma caixa por jeito de chegar."""
    box_of: dict[str, str] = {}
    boxes, links = [], []
    if look.pipeline.mode == "live":
        for id, nodes in live.arrivals(look).items():
            box = _group(look, id, nodes)
            boxes.append(box)
            box_of |= {node.id: box["id"] for node in nodes}
            if any(node.timing and not node.webhook for node in nodes):
                links.append(("clock", box["id"]))
    for node in look.nodes:
        if node.kind == "destination" or node.id in box_of:
            continue
        box_of[node.id] = node.id
        boxes.append(_card(node.id, facts.mark(look, node), facts.name(node), _cost(look, node), _state(look, node), lane=_planned(look, node).runs))
        if node.kind == "source":
            links.append(("start", node.id))
    links += [(box_of.get(before, before), box_of.get(node.id, node.id)) for node in look.nodes for before in node.after]
    return boxes, list(dict.fromkeys(links))


def _group(look: Look, id: str, nodes: list[Node]) -> Doc:
    mark, title = live.GROUPS[id]
    marks = [facts.mark(look, node) for node in nodes]
    states = [_state(look, node) for node in nodes]
    work = {_planned(look, node).runs for node in nodes}
    card = _card(f"service:{id}", mark, title, None, next((one for one in ("ok", "new") if one in states), states[0]),
                 lane="browser" if "browser" in work else "job" if "job" in work else "function")
    return card | {"body": [{"type": "marks", "marks": marks[:4], "more": max(0, len(marks) - 4)}]}


def _state(look: Look, node: Node) -> str:
    """`new` = o próximo plano é que cria. O resto é como na outra vista."""
    running = next((one for one in look.live.nodes if one.id == node.id), None) if look.live else None
    if running is None or look.place != look.draft.place or running.runs != _planned(look, node).runs:
        return "new"
    return facts.state(look, node).state


def _cost(look: Look, node: Node) -> str:
    """Quanto demora, que é o que decide a faixa."""
    if look.pipeline.mode == "live":
        return words.short(node.text, 80) or (words.many(len(node.rules) or 1, "check") if node.kind == "check" else "")
    if node.kind == "check":
        return words.many(len(node.rules) or 1, "check")
    chosen = (look.choice.get("claude") or {}).get(node.id) or {}
    if look.live and any(one.id == node.id and one.runs == "browser" for one in look.live.nodes) and _planned(look, node).runs != "browser":
        return f"{words.took(chosen['seconds'])}, API only" if chosen.get("seconds") else "API only"
    seconds = facts.seen(look, node.id).get("seconds")
    return words.took(seconds) if seconds else words.short(node.text, 80)


def _end(look: Look, node: Node) -> Doc:
    state = _state(look, node)
    if about := look.found.get(node.connection or ""):
        return _card(node.id, logo(about["logo"]), words.middle(node.connection or "", 40), _said(about["text"]), "ok" if state == "new" else state)
    app = facts.connector(look, node)
    title = app.short or app.title if app else facts.name(node)
    for key, what in (("table", "table"), ("channel", "channel"), ("path", "files"), ("file", "file")):
        if node.config.get(key):
            return _card(node.id, facts.mark(look, node), words.middle(str(node.config[key]), 40), f"{title} {what}", state)
    return _card(node.id, facts.mark(look, node), facts.name(node), title, state)


def _said(text: str) -> str:
    """"Postgres on RDS, closed to the internet" → "RDS Postgres": a caixa tem uma linha curta."""
    return words.short(" ".join(reversed(text.split(",")[0].split(" on ", 1))), 60)


def _here(look: Look) -> Doc:
    """Neste Mac tudo roda no mesmo lugar: cada fonte tem a caixa dela enquanto couber."""
    sources = [node for node in look.nodes if node.kind == "source"]
    boxes, links = [], []
    grouped = {}
    if len(sources) > MOST:
        for id, nodes in live.arrivals(look).items():
            boxes.append({name: one for name, one in _group(look, id, nodes).items() if name != "lane"})
            grouped |= {node.id: f"service:{id}" for node in nodes}
    else:
        boxes = [_card(node.id, facts.mark(look, node), facts.name(node), words.short(node.text, 80) or live.often([node.timing] if node.timing else []),
                       _state(look, node)) for node in sources]
    for node in look.nodes:
        if node.kind == "destination":
            boxes.append(_end(look, node))
        elif node.kind != "source":
            boxes.append(_card(node.id, facts.mark(look, node), facts.name(node), _cost(look, node), _state(look, node)))
        links += [(grouped.get(before, before), node.id) for before in node.after]
    for alert in look.pipeline.alerts:
        boxes.append(live.bell(look, alert))
        links.append((alert.node, alert.id))
    return live.named(layout.here({"id": "mac", "mark": logo("mac"), "title": "This Mac", "text": "everything runs here"}, boxes, list(dict.fromkeys(links))))


# ---- escolher


def places(look: Look) -> list[Doc]:
    off = {"mac": "Apps that send events need a cloud: nothing outside can call this Mac."} if any(node.webhook for node in look.draft.nodes) else {}
    return [{"id": id, "label": label, "logo": id, "selected": id == look.draft.place, "off": off.get(id)} for id, label in words.PLACES.items()]


def strip(look: Look) -> Doc:
    """Today = o que roda. As outras só existem quando alguém escolheu alguma coisa."""
    want = {node.id: node.runs for node in look.draft.nodes}
    ours = {id: one["runs"] for id, one in (look.choice.get("claude") or {}).items() if id in want}
    today = {node.id: node.runs for node in look.live.nodes if node.id in want} if look.live else None
    same = today is not None and look.place == look.draft.place and all(want[id] == runs for id, runs in today.items())
    selected = "today" if same else "claude" if not ours or all(want[id] == runs for id, runs in ours.items()) else "mine"
    options = [("today", "Today")] if today is not None else []
    if ours or selected == "claude":
        options.append(("claude", f"{facts.agent(look)}'s choice"))
    if selected == "mine":
        options.append(("mine", "Your choice"))
    return {"kind": "where", "options": [{"id": id, "label": label} for id, label in options], "selected": selected, "text": _price(look)}


def _price(look: Look) -> str:
    if look.draft.place == "mac":
        return "Works while this Mac is on and Racky is open. Free."
    cost = next((one.plan.cost for one in look.plans if one.state in ("open", "creating", "done") and one.plan.place == look.draft.place and one.plan.cost
                 and one.plan.does != "remove"), "")
    return f"Nothing stays on between {'runs' if look.pipeline.mode == 'runs' else 'events'}." + (f" {words.short(cost, 80).rstrip('.')}." if cost else "")
