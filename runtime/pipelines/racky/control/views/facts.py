"""O que é verdade de cada parte de um pipeline agora, e as peças pequenas que todo documento usa: botão, logo, estado de uma caixa, barras.

Um lugar só decide se uma caixa está verde: `state`. Verde quer dizer que dado de verdade passou por ali; criado, aprovado ou testado não basta.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from racky import model
from racky.connect import standard
from racky.control import named, words
from racky.control.look import Look
from racky.engine.hold import LIMIT
from racky.model import Node

Doc = dict[str, Any]

CODES = {"claude": "Claude Code", "codex": "Codex"}
# De que cor corre o traço de cada app na tela ao vivo: a da marca, clara o bastante para o fundo escuro
COLORS = {"shopify": "#95BF47", "stripe": "#8b84ff", "whatsapp": "#25D366", "hubspot": "#FF7A59", "google_calendar": "#5b9bff", "google_sheets": "#34A853",
          "postgres": "#7f9cf5", "mixpanel": "#9c82ff", "linkedin": "#4a93e8", "salesforce": "#3fb2ef", "airtable": "#fcb400", "trello": "#5b9bff",
          "asana": "#f06a6a", "mongodb": "#4fb35f", "twilio": "#f2596f", "mailchimp": "#ffe01b", "zendesk": "#78a300", "typeform": "#c9b6ff",
          "clickup": "#fd71af", "snowflake": "#29b5e8", "bigquery": "#5b9bff", "gmail": "#ea6a5e", "slack": "#e2a8e6"}
OWN, PLAIN = "#5b93f0", "#ecedef"
STAGES = {"docs": "Reading the docs", "sign-in": "Waiting for the sign-in", "code": "Writing the code", "sample test": "Testing with examples",
          "real test": "Tested with real data",
          "ready": "Ready", "stopped": "Stopped"}
TESTED = ("sample test", "real test")
HELD = ("needed", "check", "shape")   # o motor segue com as outras linhas; o resto para o nó
SIGN = "Needs you to sign in"
IN_CLOUD, NEWS = "Being fixed in the cloud", 7 * 86400     # e por quantos segundos um conserto que entrou no ar sozinho fica na aba Fix
LOW, HIGH = 6, 22                     # altura de uma barra


# ---- botões e logos


def act(id: str, label: str, style: str = "outline", **more: Any) -> Doc:
    return {"id": id, "label": label, "style": style, **more}


def logo(name: str) -> Doc:
    return {"logo": name}


def icon(name: str) -> Doc:
    return {"icon": name}


def mark(look: Look, node: Node) -> Doc:
    """O logo do app deste nó; um passo é Python, uma conferência é um escudo. Conector sem logo ainda usa o do site que a pessoa citou, e um sem
    nenhum mostra as iniciais."""
    app = connector(look, node)
    if app is None and node.kind != "source":
        return icon("shield") if node.kind == "check" else logo("python")
    if app and app.logo in ("logo.svg", "logo.png"):
        return logo(f"@{look.name}/{app.app}")
    if app and app.logo in standard.brands():
        return logo(app.logo)
    if one := named.like(look.named, app.app if app else node.connector or node.id.replace("-", "_"), app.hosts if app else ()):
        return named.mark(look.name, one, standard.brands())
    return {"letters": words.initials(app.title if app else node.title)}


def connector(look: Look, node: Node) -> model.Connector | None:
    for pipeline in (look.live, look.draft):
        if pipeline and node.connector in pipeline.connectors:
            return pipeline.connectors[node.connector]
    return None


def making(look: Look) -> str:
    """O que o agente faz antes de haver desenho; vazio quando não há agente nenhum nisto."""
    state = look.session["state"] if look.session and not look.nodes else ""
    return {"starting": f"Opening {CODES.get(look.link.agent, 'Claude Code')}", "working": "Reading your request", "asks": "Waiting for you"}.get(state, "")


def color(mark: Mapping[str, str]) -> str:
    name = mark.get("logo", "")
    return OWN if name.startswith("@") else COLORS.get(name, PLAIN)


def name(node: Node) -> str:
    return words.short(node.title, 60)


def agent(look: Look) -> str:
    """Claude ou Codex."""
    return words.AGENTS.get(look.link.agent, "Claude")


def on(place: str) -> str:
    return "on this Mac" if place == "mac" else f"in {words.PLACES[place]}"


def client(look: Look) -> Doc | None:
    title = words.short(look.pipeline.client or "", 60)
    good = re.fullmatch(r"#[0-9a-fA-F]{6}", look.link.color)
    return {"name": title, "letter": title[:1].upper(), "color": look.link.color if good else "#5b5fd6"} if title else None


def menu(look: Look) -> list[Doc]:
    """O nome do pipeline é um botão; o clique direito na lateral abre o mesmo. Só o que dá para fazer agora."""
    paused, going = stopped(look) not in ("", LIMIT), running(look)
    found = []
    if look.deployment:
        found.append(act("unpause", "Resume", "plain", icon="play") if paused else
                     act("pause", "Pause", "plain", icon="pause", ask=f"Pause {look.name}? Nothing is lost. What arrives waits until you resume."))
    if going:
        found.append(act("stop", "Stop this run", "plain", icon="cross", args={"run": going["id"]},
                         ask=f"Stop run {going['id']}? The steps that finished are kept."))
    place = f" from {'this Mac' if look.place == 'mac' else words.PLACES[look.place]}"
    return [*found, act("ui.select", "Versions", "plain", icon="replay", args={"view": "steps", "node": "pipeline", "tab": "versions"}),
            act("ui.select", "Settings", "plain", icon="gear", args={"view": "steps", "node": "pipeline", "tab": "settings"}),
            act("ui.open_web", "Open in browser", "plain", icon="arrow"),
            *([act("remove", f"Remove{place}", "danger", icon="cross")] if look.deployment else [] if look.others else
              [act("remove", "Remove", "danger", icon="cross", ask=f"Take {look.name} off the list? It runs nowhere. Its folder stays on this Mac.")]),
            *(act("remove", f"Remove from {'this Mac' if one.place == 'mac' else words.PLACES[one.place]}", "danger", icon="cross",
                  args={"place": one.place}) for one in look.others)]


# ---- o pipeline


def stopped(look: Look) -> str:
    """Por que está parado: "Paused", "Daily limit reached", ou nada."""
    paused = look.seen.paused if look.seen else None
    if not paused or paused.get("until") and paused["until"] <= look.now:
        return ""
    return LIMIT if paused.get("why") == LIMIT else "Paused"


def off(look: Look) -> bool:
    """Devia andar neste Mac e não consegue. O motivo é o aviso da tela dele."""
    return bool(look.deployment and look.seen and look.seen.stopped)


def running(look: Look) -> Mapping[str, Any] | None:
    """A corrida que está andando."""
    return next((run for run in look.seen.runs[:1] if run["state"] == "running"), None) if look.seen else None


def seen(look: Look, id: str) -> Mapping[str, Any]:
    return look.seen.nodes.get(id, {}) if look.seen else {}


def runs(look: Look, node: Node) -> bool:
    """Está no ar, e não só no rascunho."""
    return look.live is not None and any(one.id == node.id for one in look.live.nodes)


def trouble(look: Look, id: str) -> tuple[str, Mapping[str, Any]] | None:
    """O que segura este nó agora, com o id do incidente."""
    return next(((key, one) for key, one in look.seen.open.items() if one.get("node") == id), None) if look.seen else None


def lost(look: Look, id: str) -> list[Mapping[str, Any]]:
    """Os campos que o app deste nó parou de mandar. Nada para por isso: as linhas são gravadas sem eles."""
    return [one for one in look.seen.open.values() if one.get("node") == id and one.get("kind") == "shape"] if look.seen else []


def fix(look: Look, id: str) -> Any:
    """Código novo para este nó, esperando o sim."""
    return next((change for change in look.ready if change.node == id), None)


def running_code(look: Look) -> str:
    """O resumo do código que está valendo."""
    newest = max(look.versions, key=lambda one: one.number, default=None)
    return str((look.seen.code.get("sha256") if look.seen else "") or (newest.sha256 if newest else ""))


def alone(look: Look, id: str) -> Any:
    """O conserto deste nó que entrou no ar sem ninguém ver, enquanto é ele que roda e ainda é novidade."""
    now = running_code(look)
    return next((change for change in look.changes if (change.state, change.node, change.sha256) == ("applied", id, now) and change.at > look.now - NEWS), None)


def undo(look: Look, change: Any) -> Doc | None:
    """O botão que desfaz um conserto: volta à versão de antes dele. None quando já não é ele que roda, ou quando ela não está no histórico."""
    before = max((one for one in look.versions if one.sha256 == change.base), key=lambda one: one.number, default=None)
    return back(before.number) if before and look.deployment and change.sha256 == running_code(look) else None


def back(version: int) -> Doc:
    return act("rollback", "Go back", "outline", args={"version": version}, ask=f"Go back to version {version}? It goes live right away.")


# ---- uma caixa


@dataclass(frozen=True, slots=True)
class State:
    state: str
    text: str = ""
    tone: str = "neutral"


def state(look: Look, node: Node) -> State:
    """O que espera a pessoa vem primeiro, depois o que um agente faz agora, depois o que a caixa fez."""
    if ready := fix(look, node.id):
        return State("needs_you", {"fix": "Fix ready for you", "settings": "Settings to approve"}.get(ready.kind, "Change ready for you"), "info")
    if look.mending[0] == node.id:
        return State("fixing", (words.short(look.repair.text, 60) or f"{agent(look)} is fixing it") if look.repair else IN_CLOUD, "ai")
    if any(one.show and node.id in one.nodes for one in look.missing):
        return State("needs_you", SIGN, "info")
    stage = look.stages.get(node.id)
    if not runs(look, node) or stage and stage.name != "ready" and not arrived(look, node) and not _agreed(look, stage):
        return _built(look, node)
    if look.pipeline.mode == "live":
        return _live(look, node)
    run = look.seen.runs[0] if look.seen and look.seen.runs else None
    return _run(look, node, run["nodes"].get(node.id) if run else None)


def _agreed(look: Look, stage: Any) -> bool:
    """Testado antes do sim: já está no ar, e só falta chegar o primeiro dado. Ninguém está construindo nada."""
    return stage.name in TESTED and look.deployment is not None and 0 < stage.at < look.deployment.at


def _built(look: Look, node: Node) -> State:
    stage = look.stages.get(node.id)
    if stage is None and node.kind == "source" and (app := connector(look, node)) and app.ours and not any(node.id in one.nodes for one in look.missing):
        return State("waiting", "Ready")                 # veio com o Racky e o login já está feito: não há o que construir
    if stage is None or stage.name == "ready":
        return State("idle")
    if stage.name == "stopped":
        return State("paused", words.short(stage.text, 60) or "Stopped", "warn")
    if stage.name in TESTED and look.plan and look.plan.state == "open":   # um passo só tem o teste com exemplos
        return State("waiting", "Tested, waits for you")
    if stage.done:
        return State("waiting", "Ready")
    return State("building", STAGES.get(stage.name, "Being built"), "ai")


def _live(look: Look, node: Node) -> State:
    doc, wrong = seen(look, node.id), trouble(look, node.id)
    if doc.get("state") == "needs_sign_in" or wrong and wrong[1].get("kind") == "sign_in":
        return State("needs_you", SIGN, "info")
    if wrong and wrong[1].get("kind") not in HELD:
        return State("failed", "waiting for the server" if wrong[1].get("kind") == "retry" else "stopped on an error", "bad")
    if doc.get("state") == "problem":
        return State("failed", "stopped on an error", "bad")
    if doc.get("state") == "waiting" and not arrived(look, node):
        return State("waiting", "Waiting for the first event" if node.kind == "source" else "waiting for the server")
    return State("ok") if arrived(look, node) else State("waiting")


def arrived(look: Look, node: Node) -> bool:
    """Dado de verdade já passou por aqui."""
    if node.kind == "destination":
        return bool(look.seen and look.seen.into.get(node.id, {}).get("at"))
    doc = seen(look, node.id)
    return bool(doc.get("real") if node.kind == "source" else doc.get("rows") or doc.get("real"))


def _run(look: Look, node: Node, mine: Mapping[str, Any] | None) -> State:
    """Como este nó está na última corrida."""
    if mine is None:
        return State("waiting")
    if mine["state"] == "done":
        note = words.short(str(mine.get("note") or ""), 60)
        return State("ok", note, "warn") if note else State("ok")
    if mine["state"] == "failed":
        bad = [one for one in mine.get("checks") or () if one["state"] == "bad"]
        why = str((mine.get("error") or {}).get("text") or "Stopped on an error")
        return State("failed", f"{len(bad)} of {len(mine['checks'])} did not pass" if bad else words.short(why, 60), "bad")
    if mine["state"] in ("running", "skipped"):
        return State("running") if mine["state"] == "running" else State("idle", "Skipped")
    if (mine.get("error") or {}).get("kind") == "sign_in":
        return State("needs_you", SIGN, "info")
    most = max(node.tries, 8) if node.kind == "destination" else node.tries
    return State("waiting", f"Try {mine['tries'] + 1} of {most} soon" if mine.get("tries") else "Waiting")


def connected(look: Look) -> tuple[int, int]:
    """Quantos apps estão ligados, de quantos. No ar, os que já trouxeram dado; antes disso nada chega, e conta quem a pessoa já ligou."""
    sources = [node for node in look.nodes if node.kind == "source"]
    return sum(joined(look, node) if look.live else _signed(look, node) for node in sources), len(sources)


def _signed(look: Look, node: Node) -> bool:
    """O que não pede login (um site aberto) está ligado quando fica pronto."""
    stage = look.stages.get(node.id)
    return not any(node.id in one.nodes for one in look.missing) if node.connection else stage is not None and (stage.done or stage.name == "ready")


def joined(look: Look, node: Node) -> bool:
    """Um que parou agora continua ligado: o ponto da linha é que diz que algo quebrou."""
    return runs(look, node) and arrived(look, node) and state(look, node).text != SIGN


def spoken(box: Mapping[str, Any], what: str = "") -> str:
    """O nome falado de uma caixa, para o leitor de tela: "Shopify, webhook, connected"."""
    says = {"ok": "connected" if box["shape"] == "tile" else "", "needs_you": "needs you", "failed": "stopped", "fixing": "being fixed",
            "building": "being built", "new": "not created yet", "idle": "not started",
            "paused": "stopped", "running": "running", "waiting": "waiting"}[box["state"]]
    if box["shape"] == "service":
        parts = [part for row in box["rows"] for part in (row["title"], row["text"])]
    elif box["shape"] in ("ghost", "more"):
        parts = [box["action"]["label"]]
    else:
        foot = (box.get("foot") or {}).get("text", "")
        parts = [box["title"], what or box.get("text") or "", *(f"{one['value']} {one['label']}" for one in box.get("body") or () if one["type"] == "count"),
                 foot, "" if says.lower() in foot.lower() else says]
    return ", ".join(part for part in parts if part)


# ---- corridas


@dataclass(frozen=True, slots=True)
class Ran:
    kind: str                # clean, fixed, waiting, failed, stopped ou running
    tone: str
    by: str = ""             # quem consertou


def ran(look: Look, run: Mapping[str, Any]) -> Ran:
    """Uma corrida consertada é a que terminou com o código que um conserto trouxe enquanto ela esperava."""
    if run["state"] == "running":
        return Ran("running", "neutral")
    if run["state"] == "done":
        for version in look.versions:
            if version.kind == "fix" and run["started"] <= version.at <= (run["ended"] or look.now):
                by = next((change.by for change in look.changes if change.id == version.change), "")
                return Ran("fixed", "ai", "you" if by == "person" else words.AGENTS.get(by, agent(look)).split(",")[0])
        return Ran("clean", "neutral")
    if run["state"] == "stopped":
        return Ran("stopped", "neutral")
    broken = [id for id, node in run["nodes"].items() if node["state"] == "failed"]
    mine = run is look.seen.runs[0] if look.seen and look.seen.runs else False
    waits = run["state"] == "waiting" or mine and (any(fix(look, id) for id in broken) or look.mending[0] in broken)
    return Ran("waiting", "info") if waits else Ran("failed", "bad")


def height(look: Look, run: Mapping[str, Any]) -> int:
    """Quanto a corrida durou. Dobrar o tempo soma sempre o mesmo, então uma de 5 s e uma de 10 minutos cabem no mesmo desenho."""
    seconds = max(1.0, (run["ended"] or look.now) - run["started"])
    return min(HIGH, max(LOW, round(3 + 2 * math.log2(seconds))))


def listed(kinds: Iterable[Ran]) -> str:
    """"28 clean, 1 fixed by Claude, 1 waiting"."""
    found = list(kinds)
    parts = [("clean", [one for one in found if one.kind == "clean"]),
             *((f"fixed by {by}", [one for one in found if one.by == by]) for by in dict.fromkeys(one.by for one in found if one.by)),
             *((kind, [one for one in found if one.kind == kind]) for kind in ("waiting", "failed", "stopped"))]
    return ", ".join(f"{len(some)} {label}" for label, some in parts if some)
