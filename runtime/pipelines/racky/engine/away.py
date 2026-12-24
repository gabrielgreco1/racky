"""O que não cabe numa função: um nó longo, ou com navegador, roda num contêiner, e a mensagem só toma conta dele.

Ela começa o contêiner, anota em `job/<nome>` qual é, e volta a cada minuto para ver se ele ainda vive e se o trabalho acabou. Quem faz o trabalho é
o contêiner (`Engine.job`), com as mesmas fichas de qualquer trabalho: dois ao mesmo tempo, ou um que morreu, não estragam nada.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING

from racky import model
from racky.engine.kit import KEEP
from racky.ports import ABSENT, Conflict, Message

if TYPE_CHECKING:
    from racky.engine.core import Engine

LOOK = 60  # segundos entre uma olhada e outra


class Away:
    def __init__(self, engine: Engine):
        self._kit = engine.kit

    def sent(self, node: model.Node, message: Message, name: str, due: Callable[[bool], float | None]) -> bool:
        """Falso: este nó roda aqui mesmo, ou já estamos no contêiner dele. `due(morreu)` diz a partir de quando o trabalho pode começar, ou None
        quando ele acabou; `morreu` avisa que o contêiner que estava com ele não vive mais."""
        kit, now = self._kit, self._kit.now()
        if node.runs == "function" or kit.jobs is None or not message.id:
            return False
        doc = kit.state.get("job", name)
        alive = doc is not None and kit.jobs.state(doc.data["job"]) in ("starting", "running")  # antes de ver se acabou: ele pode estar acabando
        at = due(doc is not None and not alive)
        if at is None:
            kit.state.delete("job", name)
            kit.queue.ack(message)
            return True
        if not alive and at <= now:
            job = kit.jobs.start(node.id, message.body)
            try:
                kit.state.put("job", name, {"job": job, "at": now}, expect=doc.version if doc else ABSENT, ttl=KEEP)
            except Conflict:  # outra mensagem igual a esta já começou um, e é ela que toma conta
                kit.jobs.stop(job)
                kit.queue.ack(message)
                return True
        # Sempre uma mensagem nova: a fila conta as vezes que a mesma volta, e um trabalho de horas acabaria na fila morta.
        kit.queue.send([message.body], delay=LOOK if alive else max(LOOK, math.ceil(at - now)))
        kit.queue.ack(message)
        return True
