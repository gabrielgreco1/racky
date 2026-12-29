"""HomeDoc: a lateral, e o que espera a pessoa em cada pipeline."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from racky import values
from racky.control import look as looks_
from racky.control import words
from racky.control.look import Look
from racky.control.parts import Missing
from racky.control.views import facts
from racky.control.views.facts import Doc, act

_WHY = {"rate_limit": "your plan reached its limit", "billing_error": "your plan has a payment problem", "authentication_failed": "it needs you to sign in again",
        "overloaded": "its service is too busy now", "server_error": "its service had a problem"}
CONTINUE = act("ask", "Continue", args={"text": "Continue from where you stopped."})
CALLS = {"sign-in": "It goes on from where it stopped as soon as you sign in.", "held": "The others went on.", "stopped": "Nothing that arrived is lost.",
         "limit": "What arrives waits until midnight.", "off": "It is not running, and starts again by itself when this is solved."}   # o que só a pessoa resolve, e o que dizer disso numa notificação
NEW = act("ui.new", "New pipeline", "primary", icon="plus")
BARS, MARKS = 7, 3


def document(looks: Sequence[Look], status: Doc | None) -> Doc:
    found: dict[str, Doc] = {}
    for need in (one for look in looks for one in needs(look)):
        found.setdefault(need["id"], need)           # o Keychain é um só, para todos
    computers = (status or {}).get("computers") or 0
    return {"status": {"text": f"{words.many(computers, 'cloud computer')} running"} if computers else None,
            "here": [look.name for look in looks if look.deployment and look.place == "mac"],
            "needs": sorted(found.values(), key=lambda one: one["id"] != "vault"), "new": NEW,
            "pipelines": [_row(look) for look in looks],
            "agents": [{"id": one["id"], "mark": one["mark"], "title": words.short(one["title"], 60)} for one in (status or {}).get("rows") or ()],
            "empty": None if looks else {"title": "No pipelines yet", "text": "Tell Claude what data you need and where it should end up.", "action": NEW}}


def _row(look: Look) -> Doc:
    text, marks, bars = _about(look), None, None
    if look.pipeline.mode == "live":
        marks = [facts.mark(look, node) for node in look.nodes if node.kind == "source" and facts.joined(look, node)][:MARKS]
    elif look.seen and look.seen.runs:
        bars = [{"h": facts.height(look, run), "tone": facts.ran(look, run).tone} for run in reversed(look.seen.runs[:BARS])]
    tone = next((one["tone"] for one in needs(look) if one["pipeline"]), "")
    return {"name": look.name, "text": text, "marks": marks or None, "bars": bars, "dot": tone if tone in ("warn", "bad") else None, "menu": facts.menu(look)}


def _about(look: Look) -> str:
    if why := facts.stopped(look):
        return why
    if not look.nodes:
        return "Being built" if facts.making(look) else "Empty"
    if facts.off(look):
        return "Not running"
    if not look.live:
        return "Waiting for you" if look.plan and look.plan.state == "open" else "Being built"
    if look.pipeline.mode == "live":
        return f"{words.many(facts.connected(look)[0], 'app')}, live"
    return look.pipeline.schedule.words() if look.pipeline.schedule else "When you press Run now"


def needs(look: Look) -> list[Doc]:
    """O que espera a pessoa neste pipeline, o mais importante primeiro: uma linha cada, com o botão que resolve."""
    who = facts.agent(look)

    def need(kind: str, text: str, tone: str, action: Doc) -> Doc:
        return {"id": f"{look.name}:{kind}", "pipeline": look.name, "title": look.name, "text": text, "tone": tone, "action": action}

    def go(label: str, node: str, tab: str, style: str = "outline", **more: Any) -> Doc:
        return act("ui.select", label, style, args={"pipeline": look.name, "view": "steps", **more, "node": node, "tab": tab})

    found = [*_locked(look)]
    if facts.off(look):
        found.append(need("off", words.short(look.seen.stopped, 160), "bad", act("ui.select", "See", args={"pipeline": look.name})))
    first = _first(look)
    plan = look.plan
    if plan and plan.state == "failed":
        found.append(need("plan", "Removal stopped" if plan.plan.does == "remove" else "Creation stopped", "bad", go("See", first, "plan", view="where")))
    for change in look.ready:
        found.append(need("fix" if change is look.ready[0] else f"fix:{change.id}", "Fix ready" if change.kind == "fix" else "Change ready", "info",
                          go("Review", change.node or first, "fix")))
    if plan and plan.state == "open":
        found.append(need("plan", {"code": "New code ready", "remove": "Ready to delete"}.get(plan.plan.does, "Plan ready"), "info",
                          go("Review", first, "plan", view="where")))
    if look.session and look.session["state"] == "asks":
        text, label = ("A message for the agent waits", "Open") if held(look) else (f"{asking(look)} is asking something", "Answer")
        answer = act("ui.open", label, args={"topic": f"chat/{look.session['session']}"})
        found.append(need("asks", f"{asking(look)} {TRUST}", "info", allow) if (allow := trust(look)) else need("asks", text, "info", answer))
    if open_ := [line for line, answer in looks_.questions(look.lines) if answer is None]:
        found.append(need("question", words.many(len(open_), "question") + f" from {who}", "info", act("ui.select", "Answer", args={"pipeline": look.name})))
    found += [need(*one) for one in _sign_ins(look)]
    found += [need(kind, text, tone, go(label, node, tab)) for kind, text, tone, label, node, tab in _broken(look)]
    if facts.stopped(look) == facts.LIMIT:
        found.append(need("limit", facts.LIMIT, "warn", act("allow.today", "Allow more today")))
    for notice in look.seen.notices if look.seen else ():
        if "fix" in notice:
            found += _fixed(look, notice, need, first)
            continue
        drawn = notice.get("alert") in [one.id for one in look.pipeline.alerts]       # na caixa do aviso está o texto inteiro
        node, tab = (notice["alert"], "logs") if drawn else (str(notice.get("node") or first), "data")
        found.append(need(f"notice:{notice['key']}", words.short(str(notice.get("text") or notice.get("title") or "").partition("\n")[0], 90), "warn",
                          act("notice.seen", "See", args={"id": notice["key"], "node": node, "tab": tab})))
    if gone(look):
        found.append(need("stopped", words.short(over(look, who).partition(". ")[0], 90), "warn", CONTINUE))
    return found


def _fixed(look: Look, notice: Any, need: Callable[[str, str, str, Doc], Doc], first: str) -> list[Doc]:
    """Um conserto que entrou no ar com o Mac fechado: "See" abre a diferença, e "Go back" o desfaz. Quem já voltou não precisa mais do aviso."""
    change = next((one for one in look.changes if one.state == "applied" and one.incident == notice["fix"]), None)
    since = next((one.number for one in look.versions if change and one.change == change.id), 0)
    if since and any(one.kind == "rollback" and one.number > since for one in look.versions):
        return []
    see = act("notice.seen", "See", args={"id": notice["key"], "node": str(notice.get("node") or first), "tab": "fix"})
    other = facts.undo(look, change) if change else None
    return [need(f"notice:{notice['key']}", words.short(str(notice.get("text") or ""), 90), "info", see) | ({"other": other} if other else {})]


def calls(look: Look) -> dict[str, str]:
    """O que parou num pipeline que já roda e só a pessoa resolve: {o `id` do pedido: a frase da notificação}."""
    found = {}
    for need in needs(look) if look.live else ():
        kind, _, about = need["id"].removeprefix(f"{look.name}:").partition(":")
        if kind in CALLS:
            one = look.seen.open.get(about, {}) if look.seen else {}
            lost = one.get("kind") == "shape"
            said = (need["text"], without(look, one)) if lost else (words.short(str(one.get("title") or ""), 120) if kind == "held" else "", need["text"], CALLS[kind])
            found[need["id"]] = " ".join(f"{words.sentence(text).removesuffix('.')}." for text in said if text)
    return found


def topic(look: Look, id: str) -> str:
    """O que uma notificação sobre este pedido abre: a caixa e a aba do botão dele. Uma caixa que pede login abre na primeira aba, que diz o que falta."""
    args = next((need["action"]["args"] for need in needs(look) if need["id"] in (id, f"{look.name}:{id}")), {})
    return f"panel/{look.name}/{args.get('view', 'steps')}/{args['node']}/{args.get('tab', 'arrives')}" if args.get("node") else f"pipeline/{look.name}/steps"


TRUST = "asks if it can work in this folder"        # como o app o diz (`PipelineSessions.trust`)


def gone(look: Look) -> bool:
    """O agente parou e deixou alguma coisa pela metade."""
    working = look.session is not None and look.session["state"] in ("starting", "working", "asks")
    stalled = look.session is not None and look.session.get("stalled") and look.session["state"] == "idle"
    return bool(stalled) or not working and any(stage.name == "stopped" for stage in look.stages.values())


def over(look: Look, who: str) -> str:
    """Por que ele parou, quando se sabe: o limite do plano tem hora para voltar. O Claude Code dá só um código."""
    why = look.session["text"].strip() if look.session and look.session["state"] == "failed" else ""
    why = why if " " in why else _WHY.get(why, "")
    return f"{who} stopped: {why}" if why else f"{who} stopped before the end"


def asking(look: Look) -> str:
    """Quem pergunta pode ser um trabalhador de outro agente: a frase da sessão começa com o nome dele."""
    said = look.session["text"] if look.session else ""
    return next((name for id, name in words.AGENTS.items() if id in facts.CODES and said.startswith(name)), facts.agent(look))


def trust(look: Look) -> Doc | None:
    """O agente quer saber se pode trabalhar na pasta. Ela é do pipeline, e quem responde é a pessoa, aqui mesmo: no terminal o "não" já vem marcado."""
    asks = look.session if look.session and look.session["state"] == "asks" and look.session["text"].endswith(TRUST) else None
    return act("session.trust", "Allow", "outline", args={"session": asks["session"]}) if asks else None


def held(look: Look) -> str:
    """O agente não pergunta nada: é um recado nosso que espera o terminal ficar livre, e o app diz o que o segura."""
    said = look.session["text"] if look.session and look.session["state"] == "asks" else ""
    return "" if said.endswith("is waiting for you") else said


def _first(look: Look) -> str:
    return look.nodes[0].id if look.nodes else "pipeline"


def _locked(look: Look) -> list[Doc]:
    whys = {one.why for one in look.missing}
    if not whys & {"locked", "denied"}:
        return []
    off = {} if "locked" in whys else {"off": words.KEYCHAIN["denied"]}
    return [{"id": "vault", "pipeline": None, "title": "Keychain", "text": f"Racky needs it to run {look.name}", "tone": "info",
             "action": act("vault.unlock", "Unlock", "primary", **off)}]


def signs(look: Look) -> list[tuple[Missing, Doc]]:
    """Cada login que falta, com o botão dele."""
    return [(one, act("sign_in", "Allow" if one.why == "allow" else "Sign in", "primary", args={"node": one.nodes[0]})) for one in look.missing
            if one.show and one.nodes and one.why not in ("locked", "denied")]


def _sign_ins(look: Look) -> list[tuple[str, str, str, Doc]]:
    found = signs(look)
    if len(found) > 2:         # um cliente com 35 apps não enche a lateral
        return [("sign-in", f"{words.short(found[0][0].title, 40)} and {len(found) - 1} more need you", "info",
                 act("ui.select", "Open", args={"pipeline": look.name, "view": "steps", "node": found[0][0].nodes[0], "tab": "arrives"}))]
    return [(f"sign-in:{one.nodes[0]}", words.short(one.text, 80), "info", action | {"style": "outline"}) for one, action in found]


def _broken(look: Look) -> list[tuple[str, str, str, str, str, str]]:
    """O que parou ou está guardado. Um servidor que não responde volta sozinho: não é pedido para a pessoa."""
    found = []
    mended, working = look.mending
    covered = {change.incident for change in look.ready}
    solving = {change.node for change in look.ready} | {mended}
    for id, one in (look.seen.open if look.seen else {}).items():
        kind, node, waiting = one.get("kind"), str(one.get("node") or ""), one.get("waiting", 0)
        if kind in ("retry", "sign_in") or id == working or id in covered:
            continue
        if kind == "shape":  # uma linha por app: quem conserta um campo conserta os outros
            if node not in solving:
                solving.add(node)
                found.append((f"held:{id}", changed(look, one), "warn", *((see(waiting), node, f"held:{id}") if waiting else ("See", node, f"fix:{id}"))))
        elif kind in facts.HELD and waiting:
            found.append((f"held:{id}", waiting_(look, one), "warn", see(waiting), node, f"held:{id}"))
        elif kind not in facts.HELD:
            found.append((f"stopped:{id}", words.short(str(one.get("title") or "A step stopped"), 100), "bad", "See", node, "logs"))
    return found


def rows(look: Look, incident: Any) -> str:
    """"12 orders"."""
    return words.many(incident.get("waiting", 0), *_unit(look, incident))


def see(many: int) -> str:
    return "See it" if many == 1 else "See them"


def waiting_(look: Look, incident: Any) -> str:
    """"12 orders are waiting"."""
    return f"{rows(look, incident)} {'is' if incident.get('waiting') == 1 else 'are'} waiting"


def changed(look: Look, incident: Any) -> str:
    """"Shopify stopped sending total_price"; com mais de um campo, "3 fields from Shopify changed"."""
    many, node = facts.lost(look, incident["node"]), next((one for one in look.nodes if one.id == incident["node"]), None)
    return words.short(f"{len(many)} fields from {facts.name(node)} changed" if len(many) > 1 and node else str(incident.get("title") or ""), 160)


def without(look: Look, incident: Any) -> str:
    """O que a falta do campo fez: "12 orders were saved without it.", ou a coluna que não muda mais."""
    if incident.get("waiting"):
        it = "them" if len(facts.lost(look, incident["node"])) > 1 else "it"
        return f"{rows(look, incident)} {'was' if incident['waiting'] == 1 else 'were'} saved without {it}."
    return words.short(str(incident.get("text") or ""), 200)


def _unit(look: Look, incident: Any) -> tuple[str, str]:
    """A tabela diz do que se trata quando a fonte só traz uma; com mais de uma, linhas."""
    node = next((one for one in look.nodes if one.id == incident.get("node")), None)
    one = values.one_of(node.tables[0]) if node and node.kind == "source" and len(node.tables) == 1 else ""
    return (one, node.tables[0].replace("_", " ")) if node and one else ("row", "rows")
