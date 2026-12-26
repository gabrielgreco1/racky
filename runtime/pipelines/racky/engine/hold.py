"""O que não deu certo e está esperando conserto: nada se perde, e o resto do pipeline continua.

Um `incident` por nó e jeito de errar (arquivo e linha, ou a regra, ou a coluna que faltou), não um por evento. O que ficou esperando está em
`held:<incidente>/<chave>`, com o endereço do que foi guardado cru:
  {"source", "file", "only", ...}    um evento, ou linhas de uma página
  {"to", "line", ...}                uma linha que o destino recusou
  {"run", ...}                       uma corrida que parou com o que chegou por aviso: `release` a faz continuar, e a ficha sai quando ela termina
  {"message"}                        a mensagem inteira: o que chegou com o pipeline pausado (`held:paused`), ou um cadastro de webhook
`release` põe tudo de volta na fila. A ficha só some quando a tarefa de volta termina, então soltar duas vezes não faz nada duas vezes. `discard` joga
fora: para isso ele termina a mesma tarefa que `release` mandaria fazer, então o que já foi solto ou chega ao destino ou é jogado fora, nunca os dois.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping
from typing import Any

from racky import model, values
from racky.engine import trace
from racky.engine.books import Tally
from racky.engine.desk import MINE, Desk, Task
from racky.engine.hands import Hands, Trouble
from racky.engine.kit import DAY, USED, Kit, day, digest, midnight
from racky.ports import ABSENT, Conflict, Doc, Message, safe_key

PAUSED = "paused"
LIMIT = "Daily limit reached"  # `why` em `meta/paused`, quando foi o teto do dia
_VARIES = re.compile(r"\d+|\"[^\"]*\"|'[^']*'|https?://\S+")


def about(node: model.Node, trouble: Trouble) -> tuple[str, dict[str, Any]]:
    """O incidente deste erro: o id é o mesmo para o mesmo erro, seja qual for o evento."""
    more = trouble.more
    title = more.get("title") or {"sign_in": f"{node.title} needs you to sign in", "retry": f"{node.title} is not answering"}.get(
        trouble.kind, f"{node.title} stopped on an error")
    if trouble.kind == "sign_in":
        id = sign_in_incident(node.connection or node.id)
    else:
        mark = more.get("mark") or (f"{more.get('file')}:{more['line']}" if "line" in more else _VARIES.sub("", trouble.text))
        id = digest(node.id, trouble.kind, mark, size=12)
    return id, {"node": node.id, "kind": trouble.kind, "title": title, "text": trouble.text[:1000],
                **{name: more[name] for name in ("file", "line", "code", "trace") if name in more}}


def example(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A linha que deu errado, em tamanho de mostrar: vai dentro de documentos que têm limite."""
    if not data:
        return None
    shown, left = {}, 4000
    for name, value in values.plain(data).items():
        if name not in values.MARKS and left > 0:
            shown[name] = value if len(str(value)) <= 300 else f"{str(value)[:300]}..."
            left -= len(name) + min(len(str(value)), 300)
    return shown


def release(kit: Kit, incident: str) -> int:
    """Devolve à fila tudo que está segurado neste incidente. Devolve quantos eventos e linhas."""
    part, after, total = f"held:{incident}", "", 0
    while True:
        docs = kit.state.list(part, after=after, limit=100)
        if not docs:
            return total
        _whole(Desk(kit), docs)
        kit.queue.send([_message(incident, doc) for doc in docs])
        kit.each(lambda doc: kit.state.delete(part, doc.key), [doc for doc in docs if "message" in doc.data])  # ela inteira já está na fila
        after = docs[-1].key
        total += sum(doc.data["rows"] for doc in docs)


def discard(kit: Kit, desk: Desk, incident: str, deadline: float) -> int:
    """Joga fora tudo que está segurado neste incidente, que fecha quando nada mais sobra. Devolve quantos eventos e linhas."""
    part, after, total = f"held:{incident}", "", 0
    while docs := kit.state.list(part, after=after, limit=100):
        _whole(desk, docs)
        after, batch, tally = docs[-1].key, desk.open(deadline), Tally(kit.day())
        gone = [task for doc in docs if desk.claim(task := thrown(doc), batch) == MINE]  # a que não é nossa está sendo mandada de novo agora
        with desk.care(batch, gone):
            for task in gone:
                rows, feed = many(task), task.message.body.get("feed")
                task.drop.append({"part": part, "key": task.message.body["key"]})
                line = kit.state.get("feed", feed) if feed else None
                task.feed = {"key": line.key, "doc": {**line.data, "state": "ignored"}} if line else None
                tally.freed(incident, rows)
                if "message" not in task.message.body:  # um cadastro de webhook não é linha de ninguém
                    tally.count("held", -rows)
                total += rows
            if gone and not desk.close(batch, gone, tally.data):
                raise ValueError("This took too long. Try again.")
    return total


def _whole(desk: Desk, docs: list[Doc]) -> None:
    for batch in sorted({doc.data["batch"] for doc in docs if "batch" in doc.data}):
        desk.ended(batch)


def many(task: Task) -> int:
    """Quantos ainda esperavam nesta ficha. O que `newer` tirou dela depois que a mensagem saiu está em `left`."""
    return len(task.left) if task.left is not None else task.message.body["rows"]


def thrown(doc: Doc) -> Task:
    """A tarefa que `release` mandaria fazer com esta ficha. Um cadastro de webhook e uma corrida não têm tarefa, e a ficha volta com o mesmo
    nome."""
    data = doc.data
    part, id = ("slot", f"discard:{doc.key}@{data['at']}") if "message" in data or "run" in data else (f"seen:{data.get('to') or data['source']}", data["id"])
    return Task(Message("", {**data, "key": doc.key}), part, safe_key(id), again=True)


# Pausa -------------------------------------------------------------------------------------------------------------------------------
def pause(kit: Kit, why: str, until: float | None = None) -> None:
    with kit.telling():
        kit.state.put("meta", "paused", {"why": why, "at": kit.now(), "until": until})


def reached(kit: Kit, limit: int, zone: str) -> None:
    """O teto do dia. Tudo volta sozinho à meia-noite daquele fuso. Quem já estava parado por outro motivo continua por ele."""
    now, doc = kit.now(), kit.state.get("meta", "paused")
    if doc is None or over(doc.data, now):
        with contextlib.suppress(Conflict):
            kit.state.put("meta", "paused", {"why": LIMIT, "at": now, "until": midnight(now, zone), "day": day(now, zone), "limit": limit},
                          expect=doc.version if doc else ABSENT)


def unpause(kit: Kit) -> int:
    """Liga de novo e devolve à fila o que esperava. Se quem parou foi o teto, a pessoa está deixando passar mais um teto inteiro neste dia."""
    with kit.telling():
        doc = kit.state.get("meta", "paused")
        if doc and doc.data["why"] == LIMIT and doc.data["until"] > kit.now():
            kit.state.add("count", f"{USED}{doc.data['day']}", {"more": doc.data["limit"]}, ttl=3 * DAY)
        kit.state.delete("meta", "moved")  # deixa de ser a cópia de outro lugar: daqui para a frente tem dado seu (`move.py`)
        kit.state.delete("meta", "paused")
        return release(kit, PAUSED)


def paused(kit: Kit) -> bool:
    doc = kit.state.get("meta", "paused")
    return doc is not None and not over(doc.data, kit.now())


def over(paused: Mapping[str, Any], now: float) -> bool:
    """Era só até uma hora, e ela passou."""
    return bool(paused.get("until")) and paused["until"] <= now


def park(kit: Kit, message: Message) -> None:
    """Guarda o que chegou com o pipeline parado: a fila esquece depois de alguns dias, isto não."""
    body = message.body
    if body["t"] != "flush":  # as linhas dela já estão em `stage/`, e o relógio cuida
        body = trace.event(kit, body) if "body" in body else body
        name = [str(body.get(part) or "") for part in ("t", "source", "run", "node", "id", "n", "file")]  # duas perguntas à mesma fonte viram uma
        kit.state.put(f"held:{PAUSED}", digest(*name, size=32), {"message": body, "rows": 1, "at": kit.now()})
    kit.queue.ack(message)


def _message(incident: str, doc: Doc) -> dict[str, Any]:
    data = doc.data
    if "message" in data:
        return data["message"]
    if "run" in data:
        return {"t": "resume", "run": data["run"], "incident": incident, "rows": data["rows"]}
    held = {"id": data["id"], "held": [incident, doc.key], "rows": data["rows"]}
    if "to" in data:
        return {"t": "stage", "to": data["to"], "line": data["line"], **held}
    return {"t": "rows", **{name: data[name] for name in ("source", "file", "only", "counted", "feed")}, **held}


# Login -------------------------------------------------------------------------------------------------------------------------------
def sign_in_incident(connection: str) -> str:
    """Um por conexão: três nós com a mesma conta do Google pedem UM login."""
    return digest("sign_in", connection, size=12)


def needs_sign_in(kit: Kit, node: model.Node) -> None:
    """Anota em `sign-in/<conexão>` que ela parou de valer. Quem pergunta para de insistir; o que chega fica guardado."""
    connection = node.connection
    if connection:
        kit.change("sign-in", connection, lambda old: None if old else {"print": _print(kit, connection), "node": node.id, "at": kit.now()})


def waiting_sign_in(kit: Kit, node: model.Node) -> bool:
    return node.connection is not None and kit.state.get("sign-in", node.connection) is not None


def signed_in(kit: Kit, hands: Hands) -> tuple[list[str], bool]:
    """As conexões em que a pessoa entrou de novo desde que pararam: o documento no cofre mudou. O que esperava por elas volta sozinho. E se ainda
    falta entrar em alguma."""
    waiting = kit.state.list("sign-in")
    back = [doc.key for doc in waiting if doc.data["print"] != _print(kit, doc.key)]
    for connection in back:
        hands.forget_access()
        release(kit, sign_in_incident(connection))
        kit.state.delete("sign-in", connection)
    return back, len(back) < len(waiting)


def _print(kit: Kit, connection: str) -> str:
    """Um resumo do documento da conexão: muda quando a pessoa entra de novo, e não diz nada do que está nele."""
    return digest(values.dumps(kit.secrets.get(connection)), size=24)
