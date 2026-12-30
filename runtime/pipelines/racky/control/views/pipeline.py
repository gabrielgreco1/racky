"""PipelineDoc: o cabeçalho, a faixa, o aviso, e qual desenho entra embaixo (`live`, `steps` ou `where`)."""

from __future__ import annotations

from racky.control import words
from racky.control.look import NO_ANSWER, SIGN_IN, Look
from racky.control.views import facts, home, live, steps, where
from racky.control.views.facts import Doc, act

VIEWS = [{"id": "steps", "label": words.STEPS_VIEW}, {"id": "where", "label": words.WHERE_VIEW}]


def document(look: Look, view: str) -> Doc:
    kind = live if look.pipeline.mode == "live" else steps
    there = view == "where"
    drawing = where.canvas if there else live.asked if facts.making(look) or look.asked else kind.canvas
    return {"name": look.name, "client": facts.client(look), "mode": look.pipeline.mode, "place": look.draft.place if there else look.place,
            "badge": _badge(look), "views": VIEWS, "view": view,
            "places": where.places(look) if there else None, "actions": [] if there else _actions(look), "menu": facts.menu(look),
            "strip": where.strip(look) if there else kind.strip(look),
            "notice": None if there else _notice(look), "canvas": drawing(look), "select": _select(look, view)}


def _badge(look: Look) -> Doc:
    """O que mais importa numa palavra: parado, pedindo a pessoa, sendo consertado, ou como vai."""
    if why := facts.stopped(look):
        return {"text": why, "tone": "warn" if why == facts.LIMIT else "neutral"}
    if not look.nodes:
        making = facts.making(look)
        return {"text": "Being built", "tone": "info" if home.needs(look) else "ai"} if making else {"text": "Empty", "tone": "neutral"}
    if look.plan and look.plan.state != "open":
        going, where_ = look.plan.state == "creating", "this Mac" if look.plan.plan.place == "mac" else words.PLACES[look.plan.plan.place]
        if look.plan.plan.does == "remove":
            return {"text": f"Removing from {where_}", "tone": "neutral"} if going else {"text": "Removal stopped", "tone": "bad"}
        return {"text": f"Creating {facts.on(look.plan.plan.place)}", "tone": "ai"} if going else {"text": "Creation stopped", "tone": "bad"}
    if facts.off(look):
        return {"text": "Not running", "tone": "bad"}
    if look.pipeline.mode == "live":
        return live.badge(look)
    if facts.running(look):
        return {"text": "Running", "tone": "neutral"}
    if look.repair:
        return {"text": f"{words.AGENTS.get(look.repair.agent, 'Claude').split(',')[0]} is fixing it", "tone": "ai"}
    if look.mending[0]:
        return {"text": facts.IN_CLOUD, "tone": "ai"}
    if home.needs(look):
        return {"text": "Waiting for you", "tone": "info"}
    return steps.badge(look)


def _actions(look: Look) -> list[Doc]:
    why = facts.stopped(look)
    if why == facts.LIMIT:
        return [act("allow.today", "Allow more today", "primary"), act("ui.select", "Settings", args={"node": "pipeline", "tab": "settings"})]
    if why:
        return [act("unpause", "Resume", "primary", icon="play")]
    if look.pipeline.mode == "live":
        return [act("ui.replay_build", "Watch it being built", icon="replay")] if any(line["kind"] == "stage" for line in look.lines) else []
    if going := facts.running(look):
        return [act("stop", "Stop", icon="cross", args={"run": going["id"]})]
    return [act("run", "Run now", icon="play")] if look.live else []


def _notice(look: Look) -> Doc | None:
    """Uma linha só, a que mais explica o que se vê."""
    seen = look.seen
    if seen is None or look.deployment is None:
        return None
    zone, warn = look.pipeline.zone, lambda text, action=None: {"tone": "warn", "text": text, "action": action}
    at = words.clock(seen.at, zone) if words.day(seen.at, look.now, zone) == "today" else words.moment(seen.at, look.now, zone)
    if seen.stopped:
        return warn(words.short(seen.stopped, 300))
    if seen.problem == NO_ANSWER:
        return warn(f"No answer from {words.PLACES[look.place]} since {at}. The pipeline keeps running there.")
    if seen.problem == SIGN_IN:
        return warn(f"Last seen {at}. Sign in to refresh.", act("sign_in", "Sign in", args={"provider": look.place}))
    events = f"{words.many(seen.waiting, 'event')} {'is' if seen.waiting == 1 else 'are'} waiting."
    why = facts.stopped(look)
    if why == facts.LIMIT:
        many = seen.waiting != 1
        return warn(f"{events} {'They run' if many else 'It runs'} at midnight, or now if you allow more." if seen.waiting
                    else "What arrives now waits until midnight, or runs now if you allow more.")
    if why:
        return {"tone": "neutral", "text": f"{events} Nothing is lost.", "action": None} if seen.waiting else None
    for id, one in seen.open.items():
        title, node, waiting = words.short(str(one.get("title") or ""), 160), one.get("node"), one.get("waiting", 0)
        if one.get("kind") == "shape":
            see = (home.see(waiting), f"held:{id}") if waiting else ("See", f"fix:{id}")
            return warn(f"{home.changed(look, one)}. {home.without(look, one)}".rstrip(), act("ui.select", see[0], args={"node": node, "tab": see[1]}))
        if one.get("kind") in facts.HELD and waiting:
            return warn(f"{home.waiting_(look, one)}. {title}.", act("ui.select", home.see(waiting), args={"node": node, "tab": f"held:{id}"}))
        if one.get("kind") not in (*facts.HELD, "sign_in") and look.pipeline.mode == "live":
            rest = f" {words.many(waiting, 'row')} {'is' if waiting == 1 else 'are'} waiting and nothing was lost." if waiting else " Nothing was lost."
            return warn(f"{title}.{rest}", act("ui.select", "See", args={"node": node, "tab": "logs"}))
    silent = next((doc["text"] for node in look.nodes if facts.arrived(look, node) and (doc := facts.seen(look, node.id)).get("state") == "waiting"), None)
    return {"tone": "neutral", "text": f"{silent}. Racky keeps trying, and nothing is lost.", "action": None} if silent and look.pipeline.mode == "live" else None


def _select(look: Look, view: str) -> Doc | None:
    """O que abrir primeiro: o que precisa da pessoa, senão o que tem mais a mostrar."""
    if not look.nodes:
        return None
    known = {node.id for node in look.nodes}
    if view == "where":
        return {"node": where.first(look), "tab": "plan"}
    for need in home.needs(look):
        args = need["action"].get("args") or {}
        tab = str(args.get("tab") or "").partition(":")[0]
        if need["action"]["id"] == "ui.select" and args.get("view") != "where" and args.get("node") in known and tab in ("fix", "held", "logs"):
            return {"node": args["node"], "tab": args["tab"]}
    by_state = {facts.state(look, node).state: node.id for node in reversed(look.nodes)}
    if look.pipeline.mode == "live":
        source = next((node for node in look.nodes if node.kind == "source"), None)
        return {"node": source.id, "tab": "arrives"} if source else {"node": look.nodes[0].id, "tab": "data"}
    for state in ("fixing", "running", "failed"):
        if state in by_state:
            return {"node": by_state[state], "tab": "logs"}
    return {"node": next((node.id for node in look.nodes if node.kind == "destination"), look.nodes[0].id), "tab": "data"}
