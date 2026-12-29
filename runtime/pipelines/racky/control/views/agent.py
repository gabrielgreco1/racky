"""AgentDoc: o que o agente está fazendo, o que já contou, e o que só a pessoa pode resolver para ele seguir."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from racky.control import look as looks
from racky.control import words
from racky.control.look import SIGN_IN, Look
from racky.control.views import facts, home
from racky.control.views.facts import Doc, act, logo

MOST = 100           # mensagens; o resto está na conversa inteira
PLANS = {"claude": "On your Claude plan", "codex": "On your ChatGPT plan"}


def document(look: Look) -> Doc:
    asked = list(looks.questions(look.lines))
    waiting = any(answer is None for _, answer in asked)
    building, needs = _building(look), _needs(look)
    id = look.link.agent if look.link.agent in facts.CODES else "claude"
    plan = look.plan is not None
    return {"agent": {"id": id, "title": facts.CODES[id], "text": PLANS[id], "session": look.link.session or None}, "state": _state(look, building, waiting),
            "building": building, "messages": messages(look)[-MOST:], "needs": needs,
            "questions": [_question(look, line, answer) for line, answer in asked] if waiting else [],
            "auto_fix": _auto_fix(look) if look.deployment and not building and not plan else None,
            "suggestion": None if waiting or _asks(look) else _suggestion(look),
            "ask": {"placeholder": "Ask for a change", "off": None}}


def _asks(look: Look) -> bool:
    return look.session is not None and look.session["state"] == "asks"


def _state(look: Look, building: list[Doc], waiting: bool) -> Doc:
    session = look.session["state"] if look.session else ""
    if session == "asks":
        return {"text": "Waiting for you", "tone": "info"}
    if home.gone(look) or session == "failed":
        return {"text": "Stopped", "tone": "warn"}
    if waiting:
        return {"text": "Waiting for your answers", "tone": "info"}
    if session == "starting":
        return {"text": f"Opening {facts.CODES.get(look.link.agent, 'Claude Code')}", "tone": "ai"}
    if text := facts.making(look):
        return {"text": text, "tone": "ai"}
    if node := next((one for one in look.nodes if one.id == look.mending[0]), None):
        return {"text": f"Fixing {words.short(facts.name(node), 30)}", "tone": "ai"}
    if left := [one["node"] for one in building if one["progress"] < 1]:
        apps = sum(1 for node in look.nodes if node.id in left and node.kind == "source")
        return {"text": f"Building {words.many(apps, 'app') if apps == len(left) else words.many(len(left), 'part')}", "tone": "ai"}
    if session == "working":
        return {"text": _after(look), "tone": "ai"}
    if home.needs(look):
        return {"text": "Waiting for you", "tone": "info"}
    return {"text": "Watching" if look.deployment else "Idle", "tone": "neutral"}


def _after(look: Look) -> str:
    """Todas as partes prontas, e ainda nada no ar: o que falta é o teste do conjunto, e depois o plano."""
    built = [stage for stage in look.stages.values() if stage.name in facts.TESTED]
    if look.deployment or look.plan or not built or not all(stage.done for stage in look.stages.values()):
        return "Working"
    test = next((line for line in reversed(look.lines) if line["kind"] == "test"), None)
    return "Preparing the plan" if test and test["ok"] and test["at"] >= max(stage.at for stage in built) else "Putting it together"


def _building(look: Look) -> list[Doc]:
    """Quem terminou fica na lista, com a barra cheia, até o último terminar. Aí a lista sai."""
    found, left = [], False
    for node in look.nodes:
        stage, state = look.stages.get(node.id), facts.state(look, node).state
        if stage and stage.done and stage.name in facts.TESTED and state == "waiting" and not (look.plan and look.plan.state == "open"):
            found.append({"node": node.id, "mark": facts.mark(look, node), "title": facts.name(node), "stage": "ready", "progress": 1.0,
                          "by": stage.by or look.link.agent})
        elif stage and (state == "building" or stage.name == "stopped" and state == "paused"):
            left = True
            found.append({"node": node.id, "mark": facts.mark(look, node), "title": facts.name(node), "stage": words.short(stage.text, 80)
                          if stage.name == "stopped" and stage.text else stage.name,
                          "progress": stage.progress, "by": stage.by or look.link.agent})
    return found if left else []


# ---- a conversa


def messages(look: Look) -> list[Doc]:
    """A conversa de verdade e o que o serviço e os agentes registraram, na ordem em que aconteceram."""
    if look.link.asked and not any(one["who"] == "user" for one in look.talk):      # o pedido aparece já, e não quando a sessão começa a contar
        first = [(0.0, _message("asked", "user", text=words.said(look.link.asked, 4000)))]
    else:
        first = []
    said = [(one["at"], _message(one["id"], "user" if one["who"] == "user" else "say", text=words.said(one["text"], 4000))) for one in look.talk]
    steps = [(line["at"], step(look, line)) for line in look.lines if line["kind"] in ("note", "fact")]
    found: list[Doc] = []
    for _, one in sorted([*first, *said, *steps], key=lambda pair: pair[0]):
        if found and one["kind"] == "step" and {**found[-1], "id": ""} == {**one, "id": ""}:
            found.pop()                                     # o mesmo recado de novo, sem nada no meio: um só, o mais novo
        found.append(one)
    return found


def _message(id: str, kind: str, *, title: str | None = None, text: str | None = None, tone: str = "neutral", mark: Doc | None = None) -> Doc:
    return {"id": id, "kind": kind, "title": title, "text": text, "tone": tone, "mark": mark}


def step(look: Look, line: Mapping[str, Any]) -> Doc:
    """Um passo que outro agente deu, ou que foi olhar uma nuvem, traz o logo dele."""
    by = line.get("by") or look.link.agent
    other = by != look.link.agent and by in (*facts.CODES, *words.PLACES)
    return _message(line["id"], "step", title=words.short(words.plain(line["title"]), 120), text=words.said(words.plain(line.get("text") or ""), 1000) or None, tone=line.get("tone")
                    or "ai", mark=logo(by) if other else None)


def _question(look: Look, line: Mapping[str, Any], answer: str | None) -> Doc:
    return {"id": line["id"], "mark": _of(look, line), "text": words.said(words.plain(line["text"]), 500),
            "options": [words.short(one, 120) for one in line.get("options") or ()],
            "answer": None if answer is None else words.said(answer, 500)}


def _of(look: Look, line: Mapping[str, Any]) -> Doc | None:
    """O logo do app de que a linha fala."""
    node = next((one for one in look.nodes if line.get("node") and line["node"] in (one.id, one.connector)), None)
    return facts.mark(look, node) if node and node.connector else None


def _suggestion(look: Look) -> Doc | None:
    idea = next((line for line in reversed(look.lines) if line["kind"] == "idea"), None)
    return {"mark": _of(look, idea), "text": words.short(idea["title"], 120)} if idea else None


# ---- o que só a pessoa resolve


def _needs(look: Look) -> list[Doc]:
    who, found = facts.agent(look), []
    if allow := home.trust(look):
        found.append({"id": "trust", "mark": logo("codex" if home.asking(look) == "Codex" else "claude"),
                      "text": f"{home.asking(look)} asks if it can work in the folder Racky made for this pipeline",
                      "action": allow | {"style": "primary"}})
    elif _asks(look) and look.session:
        found.append({"id": f"asks:{look.session['session']}", "mark": logo("codex" if home.asking(look) == "Codex" else "claude"),
                      "text": words.short(home.held(look), 200) or f"{home.asking(look)} is asking something",
                      "action": act("ui.open", "Open" if home.held(look) else "Answer", "primary", args={"topic": f"chat/{look.session['session']}"})})
    if home.gone(look):
        found.append({"id": "stopped", "mark": logo(look.link.agent), "text": words.short(home.over(look, who), 300), "action": home.CONTINUE | {"style": "primary"}})
    if look.seen and look.seen.problem == SIGN_IN:
        found.append({"id": f"sign-in:{look.place}", "mark": logo(look.place), "text": f"{words.PLACES[look.place]} needs you",
                      "action": act("sign_in", "Sign in", "primary", args={"provider": look.place})})
    nodes = {node.id: node for node in look.nodes}
    return found + [{"id": f"sign-in:{one.nodes[0]}", "mark": facts.mark(look, nodes[one.nodes[0]]), "text": words.short(one.text, 80), "action": action}
                    for one, action in home.signs(look) if one.nodes[0] in nodes]


def _auto_fix(look: Look) -> Doc:
    return {"on": bool(look.seen and look.seen.auto_fix and look.seen.auto_fix.get("on")), "title": "Apply fixes without asking",
            "text": "Only when every check passes",
            "ask": f"{facts.agent(look)}'s code will go live before you see it."}
