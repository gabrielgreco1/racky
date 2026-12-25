"""BuildDoc: a construção de verdade, comprimida para 10 a 20 segundos. Só entra o que está em `build.jsonl` e o que já trouxe dado."""

from __future__ import annotations

import statistics

from racky.control import words
from racky.control.look import Look
from racky.control.views import agent, facts
from racky.control.views.facts import Doc

PROGRESS = {"docs": 0.15, "made": 0.65, "sample test": 0.75, "real test": 0.85}
END = 1.5            # segundos parado no fim, para a pessoa ver o resultado
LONG = 4             # uma espera vale no máximo tantas vezes a do meio: a noite em que ninguém mexeu não ocupa o filme


def document(look: Look) -> Doc:
    nodes = [node for node in look.nodes if node.kind == "source"]
    frames: dict[float, Doc] = {}

    def add(at: float, states: Doc | None = None, message: Doc | None = None) -> None:
        frame = frames.setdefault(at, {"badge": None, "message": None, "nodes": {}})
        frame["nodes"] |= states or {}
        frame["message"] = message or frame["message"]

    for line in look.lines:
        found = [node for node in nodes if line.get("node") in (node.id, node.connector)] if line["kind"] == "stage" else []
        if found and line["stage"] in PROGRESS:
            by = line.get("by") if line.get("by") in facts.CODES else look.link.agent
            add(line["at"], {node.id: {"state": "building", "progress": PROGRESS[line["stage"]], "by": by} for node in found})
        elif found and line["stage"] == "failed":
            add(line["at"], {node.id: _still("failed") for node in found})
        elif line["kind"] in ("note", "fact"):
            add(line["at"], message=agent.step(look, line))
    ready = {node.id: look.stages[node.id].at for node in nodes if node.id in look.stages and look.stages[node.id].name == "ready"}
    for id, at in ready.items():
        add(at, {id: _still("ok")})
    began = min([look.link.created or look.now, *frames, *(one["at"] for one in look.talk[:1])])
    asked = words.said(look.link.asked, 4000)
    add(began, {node.id: _still("idle") for node in nodes} | frames.get(began, {}).get("nodes", {}),
        {"id": "asked", "kind": "user", "title": None, "text": asked, "tone": "neutral", "mark": None} if asked else None)
    last = max(frames)
    add(last, {node.id: _still("needs_you") for node in nodes if facts.state(look, node).state == "needs_you"})
    for at, frame in frames.items():
        if at == began or any(one["state"] == "ok" for one in frame["nodes"].values()):
            frame["badge"] = {"text": f"{sum(when <= at for when in ready.values())} of {len(nodes)} connected", "tone": "ai"}
    seconds = min(20, max(10, round(len(frames) * 0.5)))
    return {"seconds": seconds, "frames": [{"t": t, **frames[at]} for at, t in _times(sorted(frames), seconds - END).items()]}


def _still(state: str) -> Doc:
    return {"state": state, "progress": None, "by": None}


def _times(moments: list[float], seconds: float) -> dict[float, float]:
    """Cada instante de verdade no segundo do filme em que ele aparece."""
    gaps = [after - before for before, after in zip(moments, moments[1:])]
    most = LONG * statistics.median(gaps) if gaps else 0
    spent, found = 0.0, {moments[0]: 0.0}
    for moment, gap in zip(moments[1:], gaps):
        spent += min(gap, most)
        found[moment] = spent
    return {moment: round(at / spent * seconds, 1) if spent else 0.0 for moment, at in found.items()}
