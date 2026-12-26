"""Os avisos (`alerts`): "o pedido 1042 está atrasado", uma vez por linha, sem nunca varrer a tabela.

Quem grava uma linha num destino pergunta na hora: este aviso já vale para ela, ou QUANDO vai valer se nada mudar? A resposta fica em duas fichas:
- `alert/<aviso>/<chave>` = {"v", "row", "since", "told"?}: a linha como está agora, desde quando o aviso vale para ela, e a hora em que ele foi dito. Ela
  some quando a condição deixa de valer, e é isso que deixa avisar de novo. {"v", "row", "wrong"}: a coluna não tem uma data.
- `due:<aviso>/<hora>-<chave>` = {"k"}: a mesma coisa na ordem do tempo. O relógio só lê o que venceu; a que não combina com a de cima é velha, e sai.
E uma do aviso inteiro, `alert/<aviso>` = {"of", "after"?, "turn"?, "many"?}: até onde foi a leitura das linhas que já estavam gravadas quando ele nasceu
(uma vez só, e em `row:`, não na tabela da pessoa), e que volta foi dita num aviso só.

Quem diz é uma volta por vez (`lock/alert:<aviso>`), no máximo uma a cada `every`. Morreu no meio: a mesma volta é refeita com os mesmos nomes, e o que já
foi dito não é dito de novo.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from racky import checks, model, values
from racky.engine import hold
from racky.engine.books import Tally
from racky.engine.hands import Trouble
from racky.engine.kit import KEEP, digest
from racky.engine.rows import row_key
from racky.engine.turns import Turn
from racky.engine.worker import fill
from racky.ports import ABSENT, Conflict, Doc, newest_first_key, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

MANY = 5        # mais que isto de uma vez é um aviso só, com a conta
SHOWN = 3       # linhas que ele cita
PAGE = 500      # fichas lidas de cada vez
PAGES = 20      # páginas da primeira leitura por batida do relógio
BIG = 200_000   # letras de uma linha que ainda cabe inteira numa ficha
_LAST = 9_999_999_999_999


class Alerts:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    # Ao gravar -----------------------------------------------------------------------------------------------------------------------
    def wrote(self, node: model.Node, lines: list[dict[str, Any]], types: Mapping[str, str], *, whole: bool = False) -> None:
        """Estas linhas ({"k", "v", "row", "deleted"?}) acabam de ser gravadas em `node`. `whole`: elas são a tabela inteira, e a de antes saiu."""
        mine = [alert for alert in self._engine.pipeline.alerts if alert.node == node.id]
        if mine and whole:  # o `k` de quem troca a tabela muda a cada corrida, e a mesma linha seria avisada todo dia
            lines = [{**line, "k": row_key(line["row"].get(column) for column in node.key) if node.key else digest(values.dumps(line["row"]), size=32)}
                     for line in lines]
        for alert in mine:
            self._judge(alert, lines, types, whole)

    def _judge(self, alert: model.Alert, lines: list[dict[str, Any]], types: Mapping[str, str], whole: bool = False) -> None:
        known = self._known(alert, None if whole or len(lines) > PAGE else [line["k"] for line in lines])
        rows, tally, news = values.decode({"types": types, "rows": [line["row"] for line in lines]}), Tally(self._kit.day()), []
        for line, row in zip(lines, rows):
            old, new = known.get(line["k"]), None
            if not line.get("deleted"):
                new = self._answer(alert, line, row, tally)
            if old and "wrong" in old.data and not (new and "wrong" in new):
                tally.solved(old.data["wrong"])
            if old or new:
                news.append((line["k"], line["v"], old, new))
        if whole:
            news += [(k, doc.data["v"], doc, None) for k, doc in known.items() if k not in {line["k"] for line in lines}]
        self._kit.each(lambda one: self._set(alert, *one), news)
        if tally.data["incidents"]:
            self._engine.desk.note(tally.data)

    def _answer(self, alert: model.Alert, line: Mapping[str, Any], row: Mapping[str, Any], tally: Tally) -> dict[str, Any] | None:
        """A ficha desta linha, ou None quando só uma mudança nela pode fazer o aviso valer."""
        kept = line["row"]
        if len(values.dumps(kept)) > BIG:
            kept = {rule["field"]: kept.get(rule["field"]) for rule in alert.when}
        try:
            since = checks.due(alert.when, row, self._engine.pipeline.zone)
        except ValueError as error:  # um aviso que nunca dispara calado é pior que um erro, e um erro dele não para mais nada
            node, now = self._engine.pipeline.node(alert.node), self._kit.now()
            incident, about = hold.about(node, Trouble("check", f"{error}.", mark=f"alert:{alert.id}", title=f'The alert "{alert.id}" needs a date'))
            tally.incident(incident, now, about, example={"to": node.id, "why": str(error)[:500], "at": now, "row": hold.example(kept)})
            return {"v": line["v"], "row": kept, "wrong": incident}
        return None if since is None else {"v": line["v"], "row": kept, "since": since}

    def _known(self, alert: model.Alert, keys: Collection[str] | None) -> dict[str, Doc]:
        """As fichas que já existem: destas linhas, ou todas (são só as das linhas que valem ou vão valer)."""
        if keys is not None:
            found = self._kit.each(lambda k: self._kit.state.get("alert", _name(alert, k)), keys)
            return {k: doc for k, doc in zip(keys, found) if doc}
        return {doc.data["k"]: doc for doc in self._pages("alert", f"{alert.id}/", f"{alert.id}/~")}

    def _pages(self, part: str, after: str, until: str) -> Iterable[Doc]:
        while docs := self._kit.state.list(part, after=after, until=until, limit=PAGE):
            yield from docs
            after = docs[-1].key

    def _set(self, alert: model.Alert, k: str, v: int, doc: Doc | None, new: dict[str, Any] | None) -> None:
        """Troca a ficha desta linha, e a do tempo junto. Uma versão mais velha da linha não muda nada."""
        state, name, due = self._kit.state, _name(alert, k), f"due:{alert.id}"
        while True:
            old = doc.data if doc else {}
            if old and old["v"] > v:
                return
            told = old.get("told") if new and new.get("since", math.inf) <= self._kit.now() else None  # deixou de valer: pode avisar de novo
            try:
                if new:
                    state.put("alert", name, {**new, "k": k, **({"told": told} if told else {})}, expect=doc.version if doc else ABSENT)
                elif doc:
                    state.delete("alert", name, expect=doc.version)
                break
            except Conflict:
                doc = state.get("alert", name)
        before, after = _ticket(k, old), _ticket(k, new or {})
        if before and before != after:
            state.delete(due, before)
        if after and not told and (before != after or old["v"] == v):  # a mesma versão: quem a gravou pode ter morrido antes desta ficha
            state.put(due, after, {"k": k})

    # O relógio -----------------------------------------------------------------------------------------------------------------------
    def mind(self, health: dict[str, Any]) -> float | None:
        """Diz o que venceu. Devolve quando vence o próximo. `health` lembra dos avisos que existiam: de um que saiu do pipeline não fica nada."""
        alerts, soon = self._engine.pipeline.alerts, []
        for gone in sorted({*health.get("alerts", ())} - {alert.id for alert in alerts}):
            for part, after, until in (("alert", f"{gone}/", f"{gone}/~"), (f"due:{gone}", "", "~")):
                self._kit.each(lambda doc: self._kit.state.delete(part, doc.key), list(self._pages(part, after, until)))
            self._kit.state.delete("alert", gone)
            self._kit.state.delete("lock", f"alert:{gone}")
        if alerts or "alerts" in health:
            health["alerts"] = [alert.id for alert in alerts]
        for alert in alerts:
            if self._engine.guard(lambda: soon.append(self._mind(alert))):
                soon.append(0.0)  # um que falhou não cala os outros, e tenta de novo no próximo minuto
        return min((at for at in soon if at is not None), default=None)

    def _mind(self, alert: model.Alert) -> float | None:
        if not self._read(alert):
            return 0.0
        state, turns, now, name = self._kit.state, self._engine.turns, self._kit.now(), f"alert:{alert.id}"

        def find(kept: dict[str, Any]) -> list[float]:
            return [now] if now >= kept.get("last", -math.inf) + alert.every and state.list(f"due:{alert.id}", until=_until(now), limit=1) else []
        if turn := turns.begin(name, find, now + 300):
            with turns.care(turn):
                self._tell(alert, turn)
            turns.end(turn, last=turn.items[0])
        first, kept = state.list(f"due:{alert.id}", limit=1), state.get("lock", name)
        return max(int(first[0].key[:13]) / 1000, (kept.data.get("last", 0) + alert.every) if kept else 0) if first else None

    def _read(self, alert: model.Alert) -> bool:
        """Um aviso novo, ou que mudou de regra, olha uma vez as linhas que já estavam gravadas. Falso: ainda falta, e o resto fica para a próxima batida."""
        state, of = self._kit.state, digest(values.dumps([alert.node, alert.when]))
        doc = state.get("alert", alert.id)
        notes = doc.data if doc else {}
        if notes.get("of") == of and "after" not in notes:
            return True
        after, types = notes["after"] if notes.get("of") == of else "", self._engine.landing.columns(alert.node)
        for _ in range(PAGES):
            docs = state.list(f"row:{alert.node}", after=after, limit=PAGE)
            self._judge(alert, [{"k": doc.key, "v": doc.data.get("v", 0), "row": doc.data["row"], **({"deleted": True} if doc.data.get("deleted") else {})}
                                for doc in docs], types)
            whole, after = len(docs) < PAGE, docs[-1].key if docs else ""
            self._note(alert, of=of, after=None if whole else after)
            if whole:
                return True
        return False

    def _note(self, alert: model.Alert, **notes: Any) -> None:
        self._kit.change("alert", alert.id, lambda old: {name: value for name, value in {**old, **notes}.items() if value is not None})

    def _tell(self, alert: model.Alert, turn: Turn) -> None:
        """Uma volta: tudo que venceu até a hora em que ela começou."""
        kit, at, node = self._kit, turn.items[0], self._engine.pipeline.node(alert.node)
        types, tally = self._engine.landing.columns(node.id), Tally(kit.day())
        ready: list[str] = []
        cited: list[tuple[str, str, float]] = []  # (chave, texto, desde quando), das primeiras
        for tickets in _some(self._pages(f"due:{alert.id}", "", _until(at))):
            known = self._known(alert, [ticket.data["k"] for ticket in tickets])
            for ticket in tickets:
                k, doc = ticket.data["k"], known.get(ticket.data["k"])
                if doc is None or doc.data.get("told") or _ticket(k, doc.data) != ticket.key:
                    kit.state.delete(f"due:{alert.id}", ticket.key)
                    continue
                [row] = values.decode({"types": types, "rows": [doc.data["row"]]})
                new = self._answer(alert, {"v": doc.data["v"], "row": doc.data["row"]}, row, tally)  # a regra ou o fuso podem ter mudado
                if _ticket(k, new or {}) != ticket.key:
                    self._set(alert, k, doc.data["v"], doc, new)
                    continue
                ready.append(k)
                if len(cited) < MANY:
                    cited.append((k, fill(alert.text, row)[:300], doc.data["since"]))
        notes = kit.state.get("alert", alert.id)
        many = notes.data["many"] if notes and notes.data.get("turn") == turn.number else len(ready)
        together = many > MANY or many > len(ready) or many > 1 and "last" not in turn.kept  # a primeira vez: o que já valia sai de uma vez
        if together and ready:
            self._note(alert, turn=turn.number, many=many)
            said = "; ".join([text.rstrip(".") for _, text, _ in cited[:SHOWN]] + ([f"and {many - SHOWN} more"] if many > SHOWN else []))
            cited = [("", f"{many} rows in {node.title}: {said}", min(since for _, _, since in cited))]
        for to in alert.to if ready else ():
            self._send(alert, to, turn.number, at, cited, many if together else 1, tally)
        if tally.data["staged"] or tally.data["incidents"]:
            self._engine.desk.note(tally.data, once=f"alert:{alert.id}:{turn.number:09d}")
        kit.each(lambda k: self._told(alert, k, at), ready)

    def _send(self, alert: model.Alert, to: str, number: int, at: float, cited: list[tuple[str, str, float]], many: int, tally: Tally) -> None:
        """Põe em `notice`, ou na porta de um destino que fala com gente. O nome sai da volta: refazê-la não diz de novo."""
        names = [digest(f"{alert.id}:{k}", str(number), size=32) for k, _, _ in cited]
        if to != model.NOTICE:
            lines = [{"k": name, "v": int(at * 1000), "row": {"text": text}, "alert": alert.id, "day": self._kit.day(at)}
                     for name, (_, text, _) in zip(names, cited)]
            self._engine.landing.stage(to, f"{int(at * 1000):013d}-{alert.id}-{number}", lines)
            return tally.staged(to)
        for name, (_, text, since) in zip(names, cited):
            with contextlib.suppress(Conflict):
                self._kit.state.put("notice", newest_first_key(at, name), {
                    "alert": alert.id, "node": alert.node, "text": text, "count": many, "at": at, "since": since or None}, expect=ABSENT, ttl=KEEP)

    def _told(self, alert: model.Alert, k: str, at: float) -> None:
        ticket: list[str] = []

        def edit(old: dict[str, Any]) -> dict[str, Any] | None:
            ticket[:] = [_ticket(k, old)] if old.get("since", math.inf) <= at else []
            return {**old, "told": at} if ticket else None  # mudou bem agora: a versão nova responde por si
        self._kit.change("alert", _name(alert, k), edit)
        for key in ticket:
            self._kit.state.delete(f"due:{alert.id}", key)


def _name(alert: model.Alert, k: str) -> str:
    return safe_key(f"{alert.id}/{k}")


def _ticket(k: str, doc: Mapping[str, Any]) -> str:
    """O nome da ficha do tempo desta linha; vazio quando ela não tem hora."""
    return safe_key(f"{min(max(int(doc['since'] * 1000), 0), _LAST):013d}-{k}") if "since" in doc else ""


def _until(at: float) -> str:
    return f"{int(at * 1000) + 1:013d}"


def _some(docs: Iterable[Doc]) -> Iterable[list[Doc]]:
    some: list[Doc] = []
    for doc in docs:
        some.append(doc)
        if len(some) == PAGE:
            yield some
            some = []
    if some:
        yield some
