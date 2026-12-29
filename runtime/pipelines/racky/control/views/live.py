"""A vista Steps de um pipeline ao vivo: de onde o dado vem, por qual peça da nuvem ele entra e o que acontece com ele."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from racky import checks
from racky.control import words
from racky.control.look import Look
from racky.control.views import facts, layout
from racky.control.views.facts import Doc, act, icon, logo
from racky.model import Alert, Node, Timing

READER = "reader"                     # a caixa do agente enquanto não há desenho
ADD = act("ui.add", "Add an app", "plain", icon="plus")
SITES = (logo("chromium"), "Browser", "opens the site")
# As duas peças de cada jeito de chegar. Texto vazio = de quanto em quanto tempo
_AWS, _GCP, _AZURE = logo("aws_lambda"), logo("gcp_run"), logo("azure_functions")
PIECES = {
    "aws": {"webhooks": ((_AWS, "Lambda", "receives webhooks"), (logo("aws_sqs"), "SQS", "queue, none lost")),
            "asked": ((logo("aws_eventbridge"), "EventBridge", ""), (_AWS, "Lambda", "asks for new data")),
            "sites": ((logo("aws_fargate"), "Fargate", ""), SITES)},
    "gcp": {"webhooks": ((_GCP, "Cloud Run", "receives webhooks"), (logo("gcp_pubsub"), "Pub/Sub", "queue, none lost")),
            "asked": ((logo("gcp_scheduler"), "Cloud Scheduler", ""), (_GCP, "Cloud Run", "asks for new data")),
            "sites": ((_GCP, "Cloud Run job", ""), SITES)},
    "azure": {"webhooks": ((_AZURE, "Functions", "receives webhooks"), (logo("azure_queue"), "Queue", "none lost")),
              "asked": ((logo("azure_timer"), "Timer", ""), (_AZURE, "Functions", "asks for new data")),
              "sites": ((logo("azure_container_apps"), "Container job", ""), SITES)}}
ANY = ("app", "webhook", "mcp")      # servem para qualquer app: o nome curto deles não diz qual
GROUPS = {"webhooks": (logo("webhook"), "Webhooks"), "asked": (icon("clock"), "APIs and databases"), "mail": (icon("mail"), "E-mail"),
          "sites": (icon("monitor"), "No API")}


def canvas(look: Look) -> Doc:
    sources = {node.id for node in look.nodes if node.kind == "source"}
    cards = [card(look, node) for node in look.nodes if node.kind != "source"]
    links = [(before, node.id) for node in look.nodes if node.kind != "source" for before in node.after if before not in sources]
    for alert in look.pipeline.alerts:
        at = next((n for n, one in enumerate(cards) if one["id"] == alert.node), len(cards) - 1)
        cards.insert(at + 1, bell(look, alert))
        links.append((alert.node, alert.id))
    groups = [_group(look, id, nodes) for id, nodes in arrivals(look).items()]
    ghost = {"id": "add", "shape": "ghost", "title": ADD["label"], "state": "idle", "drag": False, "action": ADD}
    return named(layout.live(groups, cards, links, ghost), {node.id: way(node) for node in look.nodes if node.kind == "source"})


def asked(look: Look) -> Doc:
    """Antes do desenho: os sites que a pessoa citou, já com o logo, e o agente lendo o pedido."""
    by = look.link.agent if look.link.agent in facts.CODES else "claude"
    going = facts.making(look)
    cards = [{"id": READER, "shape": "card", "mark": logo(by), "title": facts.CODES[by], "text": going, "mono": False, "drag": False,
              "state": "needs_you" if look.session and look.session["state"] == "asks" else "building", "body": [], "foot": None}] if going else []
    groups = [_group(look, id, nodes) for id, nodes in arrivals(look).items()]
    return named(layout.live(groups, cards, [], None))


def named(canvas: Doc, what: Mapping[str, str] | None = None) -> Doc:
    """Cada caixa com o nome que o leitor de tela fala."""
    for box in canvas["nodes"]:
        box["name"] = facts.spoken(box, (what or {}).get(box["id"], ""))
    return canvas


def way(node: Node) -> str:
    return "webhook" if node.webhook else "asked for new data"


def arrivals(look: Look) -> dict[str, list[Node]]:
    """Cada jeito de chegar com os apps dele."""
    found: dict[str, list[Node]] = {id: [] for id in GROUPS}
    for node in look.nodes or look.asked:
        if node.kind == "source":
            app = facts.connector(look, node) or next((one for one in look.named if one.app == node.connector), None)
            site, mail = node.runs == "browser" or app and app.kind == "site", app and app.kind == "mail"
            found["webhooks" if node.webhook else "sites" if site else "mail" if mail else "asked"].append(node)
    return {id: nodes for id, nodes in found.items() if nodes}


def _group(look: Look, id: str, nodes: list[Node]) -> layout.Group:
    tiles = [tile(look, node) for node in nodes]
    states = {one["state"] for one in tiles}
    service = {"id": f"service:{id}", "shape": "service", "state": "ok" if "ok" in states else "waiting" if look.live else "idle", "drag": False,
               "rows": [{"mark": mark, "title": title, "text": text, "tone": "neutral"} for mark, title, text in _pieces(look.place, id, nodes)]}
    mark, title = GROUPS[id]
    after = {node.id for node in nodes}
    feeds = next((node.id for node in look.nodes if node.kind != "source" and after & set(node.after)), None)
    return layout.Group(id, mark, title, tiles, service, feeds=feeds, colors={one["id"]: facts.color(one["mark"]) for one in tiles})


def _pieces(place: str, id: str, nodes: list[Node]) -> list[tuple[Doc, str, str]]:
    every = often([node.timing for node in nodes if node.timing])
    if place == "mac":
        every = every.replace(" minutes", " min")        # "looks every 15 minutes" não cabe na caixa
        if not any(node.timing for node in nodes):
            every = "for new data" if id == "asked" else "for new e-mail"
        text = {"webhooks": "receives webhooks", "asked": f"asks {every}", "mail": f"looks {every}", "sites": "opens the site"}[id]
        return [(logo("mac"), "This Mac", text)]
    rows = PIECES[place]["asked" if id == "mail" else id]
    said = [(mark, title, text or every) for mark, title, text in rows]
    if id == "sites" and all(node.runs != "browser" for node in nodes):
        return [PIECES[place]["asked"][0][:2] + (every,), PIECES[place]["asked"][1][:2] + ("reads the site",)]
    return [said[0], (*said[1][:2], "looks for new e-mail")] if id == "mail" else said


def often(timings: Sequence[Timing]) -> str:
    """"every 15 minutes", "every morning", "on 3 schedules": cabe numa linha pequena."""
    different = list(dict.fromkeys(timings))
    if not different:
        return "no schedule yet"
    if len(different) > 1:
        return f"on {len(different)} schedules"
    one = different[0]
    if one.at and one.days is None and "04:00" <= one.at < "12:00":
        return "every morning"
    text = one.words()
    return text[0].lower() + text[1:] if text.startswith(("Every", "Weekdays")) else text


def tile(look: Look, node: Node) -> Doc:
    app = facts.connector(look, node)
    if node in look.asked:                               # ninguém começou por ele ainda, mas já é parte do pedido
        one = next(one for one in look.named if one.app == node.connector)
        return {"id": node.id, "shape": "tile", "mark": facts.mark(look, node), "title": facts.name(node), "label": words.short(one.short or one.title, 10),
                "state": "building", "progress": 0.0, "by": None, "drag": False}
    state = facts.state(look, node)
    building = look.stages[node.id] if state.state == "building" else None
    return {"id": node.id, "shape": "tile", "mark": facts.mark(look, node), "title": facts.name(node),
            "label": words.short(app.short or app.title if app and app.logo not in ANY else node.title, 10), "state": state.state,
            "progress": building.progress if building else None, "by": (building.by or look.link.agent) if building else None, "drag": False}


# ---- o que acontece com o dado


def card(look: Look, node: Node) -> Doc:
    state = facts.state(look, node)
    text, tone = state.text or words.short(node.text, 80) or _does(node), "neutral"
    body = _body(look, node) if state.state == "ok" else []
    if state.state == "ok" and body and node.kind == "destination" and look.seen:
        ago = words.ago(look.seen.into[node.id]["at"], look.now)
        text, tone = f"updated {ago}", "good" if ago == "just now" else "neutral"
    return {"id": node.id, "shape": "card", "mark": facts.mark(look, node), "title": facts.name(node), "text": text, "mono": False, "state": state.state,
            "drag": False, "body": body, "foot": None,
            **({"text_tone": tone} if tone != "neutral" else {})}


def bell(look: Look, alert: Alert) -> Doc:
    """Um aviso olha as linhas de um destino: está ligado quando elas existem."""
    target = next((node for node in look.nodes if node.id == alert.node), None)
    return {"id": alert.id, "shape": "card", "mark": icon("alert"), "title": words.short(alert.id.replace("-", " ").capitalize(), 60),
            "text": "tells you once", "mono": False,
            "state": "ok" if target and facts.arrived(look, target) else "waiting", "drag": False, "body": [], "foot": None}


def _does(node: Node) -> str:
    if node.match:
        return "same person, one row"
    return words.many(len(node.rules) or 1, "check") if node.kind == "check" else ""


def _body(look: Look, node: Node) -> list[Doc]:
    if node.kind == "destination":
        return _count(look, node)
    if node.kind == "check":
        return [{"type": "checks", "lines": [{"text": words.short(checks.title(rule), 60), "state": "ok"} for rule in node.rules[:4]]}] if node.rules else []
    by_id = {one.id: one for one in look.nodes}
    sources = [one for one in look.nodes if one.kind == "source" and one.id in _above(by_id, node)]
    if node.match:
        marks = _some(look, sources)
        return [{"type": "join", "marks": marks, "to": _whose(look, node)}] if len(marks) > 1 else []
    lines = [{"mark": facts.mark(look, one), "before": words.short(str(last["before"]), 24), "after": words.short(str(last["after"]), 24)}
             for one in sources for last in list(facts.seen(look, one.id).get("changes") or ())[-1:]]
    first = not any(by_id[id].kind != "source" for id in node.after if id in by_id)
    return [{"type": "changes", "lines": lines[:2]}] if lines and first else []


def _some(look: Look, sources: list[Node], most: int = 5) -> list[Doc]:
    """Até 5 logos dos que já chegam, com pelo menos um de cada jeito de chegar."""
    ways = [[node for node in nodes if node in sources and facts.state(look, node).state == "ok"] for nodes in arrivals(look).values()]
    turns = [nodes[n] for n in range(most) for nodes in ways if n < len(nodes)][:most]
    return [facts.mark(look, node) for nodes in ways for node in nodes if node in turns]


def _above(by_id: Mapping[str, Node], node: Node) -> set[str]:
    found, waiting = set(), list(node.after)
    while waiting:
        id = waiting.pop()
        if id not in found and id in by_id:
            found.add(id)
            waiting += by_id[id].after
    return found


def _whose(look: Look, node: Node) -> str:
    """De quem é a última linha que saiu dali: "Ana", "Order 5821". Sem linha para olhar, só o que o passo faz."""
    row = next(iter((look.seen.peeks.get(node.id) or {}).get("rows") or ()), None) if look.seen else None
    if row:
        if person := next((row[key] for key in ("name", "first_name", "customer") if str(row.get(key) or "").strip()), None):
            return words.short(str(person).split()[0], 16)
        for key in ((node.match or {}).get("by") or [one for one in row if one.endswith("_id")]):
            if row.get(key):
                what = key.removesuffix("_id").replace("_", " ").capitalize()
                return words.short(f"{what} {row[key]}" if key.endswith("_id") else str(row[key]), 16)
    return "one row"


def _count(look: Look, node: Node) -> list[Doc]:
    rows = look.seen.into.get(node.id, {}).get("rows") if look.seen else None
    table = str(node.config.get("table") or "")
    if rows is None or not table:
        return []
    return [{"type": "count", "value": words.count(rows), "label": words.short(re.split(r"[.]", table)[-1].replace("_", " "), 30)}]


# ---- a faixa e o que se diz por cima


def strip(look: Look) -> Doc:
    seen = look.seen
    last = seen.feed[0] if seen and seen.feed else None
    source = next((node for node in look.nodes if last and node.id == last["source"]), None)
    if not look.deployment and not last:
        text = "Nothing runs until you approve the plan" if look.nodes else "Nothing runs yet"
        return {"kind": "live", "on": False, "mark": None, "title": None, "text": text, "count": "", "action": None}
    on = bool(look.deployment and seen and not seen.problem and not seen.stopped and not facts.stopped(look))
    return {"kind": "live", "on": on, "mark": facts.mark(look, source) if source else None, "title": facts.name(source) if source else None,
            "text": words.short(last["text"], 200) if last else "Nothing has arrived yet", "count": words.events(seen.today.get("events", 0) if seen else 0),
            "action": act("ui.hold_view", "Freeze this line", "plain", icon="pause") if last else None}


def badge(look: Look) -> Doc:
    done, total = facts.connected(look)
    if done < total:
        return {"text": f"{done} of {total} connected", "tone": "ai"}
    if not look.live or any(facts.state(look, node).state == "failed" for node in look.nodes):
        return {"text": f"{done} of {total} connected", "tone": "good" if look.live else "ai"}
    return {"text": "Live", "tone": "good"}

