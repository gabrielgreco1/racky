"""O conserto com o Mac fechado, do lado de quem decide (`docs/pipelines/spec/08-conserto-na-nuvem.md`). O relógio chama a cada olhada.

O pensador (`racky/repair/think.py`) escreve um código e o juiz (`racky/repair/verdict.py`) o prova. Os dois rodam em outro lugar, sem alcançar nada daqui, e
só deixam arquivos em `repair/`. Aqui se escolhe o que consertar, se passa cada tentativa pelas travas antes de alguém rodar, se soma o dinheiro e, no fim,
se confere de novo o que foi provado antes de pôr no ar. Nada do que eles escrevem é ordem: é arquivo a conferir.

O motor roda o código do pipeline, e por isso não escreve em `code/`, nem o veredito de ninguém: a recusa dele fica em `repair/in/`, e só o juiz diz sim. Quem
guarda o pacote provado é o pensador (`"do": "publish"`), que não roda código nenhum. Daqui sai só a troca de `meta/code`, depois de olhar tudo de novo.

`fix/<incidente>` = {"incident", "node", "state", "at", "round", "base", "new", "says", "usd", "why", "jobs", "repair", "day"}. `repair` é o nome dos
arquivos deste conserto, e `day` o dia em que o gasto conta. `usd` é o teto que o pensador recebeu enquanto ele não disse quanto gastou: um job que some conta
inteiro. Cada passo troca a ficha pela versão que leu, e pode ser feito de novo: dois relógios, ou um que morre no meio, dão no mesmo que um.
"""

from __future__ import annotations

import contextlib
import itertools
import json
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from racky.engine import asks, swap
from racky.engine.hands import Trouble
from racky.engine.kit import DAY, KEEP
from racky.places import package
from racky.places.repair import JUDGE, THINK, cap
from racky.ports import ABSENT, Conflict, Doc, PlaceError, Unavailable, newest_first_key, safe_key
from racky.repair import box, case, evidence, locks

if TYPE_CHECKING:
    from racky import model
    from racky.engine.core import Engine

AWAY = 600             # segundos sem o app gravar `meta/app` para dizer que o Mac está fechado
A_DAY, IN_A_ROW = 3, 5        # consertos por dia, e eventos seguidos com a mesma falta
TOO_LONG = 30 * 60     # segundos até desistir de quem não respondeu
QUIET = 180            # segundos sem o pensador anotado até chamar outro: quem o chamou morreu no meio
LEAST = 0.20           # dólares: com menos nem a primeira resposta cabe
SENDS = 2              # vezes que se pede para guardar o mesmo pacote
ASK = 60               # segundos para perguntar de novo ao app
ROUNDS = 6
COUNTED = 400 * DAY    # quanto o contador de um dia fica guardado
GOING = ("thinking", "judging")
NOT_CODE = ("sign_in", "retry", "engine", "crash", "dead")    # nenhum código resolve
LATE, DIED = "Claude did not answer in time.", "The repair stopped in the middle."
MOVED = "The code changed while this was being fixed."
ONLY_YOU = "only you can change the code in this account"

Fix = dict[str, Any]


class Heal:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def mind(self, health: dict[str, Any], *, paused: bool = False) -> float | None:
        """Anda com o conserto que está em andamento, ou começa um. Devolve quando olhar de novo. `paused`: só termina o que já começou."""
        most = cap(self._engine.pipeline)
        if self._kit.place.name == "mac" or self._kit.jobs is None or not (most or health.get("fixing")):
            return None
        for doc in self._going():
            while doc and doc.data["state"] in GOING and (new := self._along(doc, paused)) is not None:
                doc = new
        health.pop("fixing", None)
        if self._going():
            health["fixing"] = True
            return 0
        if not most or paused:
            return None
        soon = self._begin(most)
        if self._going():
            health["fixing"] = True
            return 0
        return soon

    def _all(self, part: str) -> Iterator[Doc]:
        after = ""
        while docs := self._kit.state.list(part, after=after):
            yield from docs
            after = docs[-1].key

    def _going(self) -> list[Doc]:
        return [doc for doc in self._all("fix") if doc.data["state"] in GOING]

    def _change(self, doc: Doc, **new: Any) -> Doc | None:
        """A ficha com isto mudado. None quando outro relógio a mudou antes."""
        data = {**doc.data, **new}
        try:
            changed = Doc(doc.key, data, self._kit.state.put("fix", doc.key, data, expect=doc.version, ttl=KEEP))
        except Conflict:
            return None
        self._spend(data["day"])
        return changed

    def _end(self, doc: Doc, state: str, says: str, **new: Any) -> None:
        self._change(doc, state=state, says=box.said(says), **new)
        self._engine.hands.log(doc.data["node"], f"Claude's repair of {doc.data['node']}: {state.replace('_', ' ')}. {box.said(says)}")

    # O dinheiro --------------------------------------------------------------------------------------------------------------------------
    def _spent(self, day: str) -> float:
        return sum(doc.data["usd"] for doc in self._all("fix") if doc.data["day"] == day)

    def _spend(self, day: str) -> None:
        """A soma de todos, e não mais um: contar duas vezes dá o mesmo."""
        spent = round(self._spent(day), 6)
        self._kit.change("count", f"day:{day}", lambda old: None if old.get("repair_usd", 0) == spent else {**old, "repair_usd": spent}, ttl=COUNTED)

    # Começar -----------------------------------------------------------------------------------------------------------------------------
    def _begin(self, most: float) -> float | None:
        now, today, state = self._kit.now(), self._kit.day(), self._kit.state
        code, app = state.get("meta", "code"), state.get("meta", "app")
        fixes = {doc.key: doc for doc in self._all("fix")}
        mine = [doc.data for doc in fixes.values() if doc.data["day"] == today]
        left = most - self._spent(today)
        if code is None or sum(bool(one["jobs"]) for one in mine) >= A_DAY or left < LEAST:
            return None
        ready = {doc.data["node"] for doc in fixes.values() if doc.data["state"] == "ready" and doc.data["base"] == code.data["sha256"]}   # já espera a pessoa
        for doc in self._all("incident"):
            one, old = doc.data, fixes.get(safe_key(doc.key))
            if one["state"] != "open" or one["node"] in ready or old and old.data["day"] == today or one["last"] <= code.data["at"] or not self._solvable(doc.key, one):
                continue
            if app and now < app.data["at"] + AWAY:
                return app.data["at"] + AWAY
            fix = {"incident": doc.key, "node": one["node"], "state": "thinking", "at": now, "round": 0, "base": code.data["sha256"], "new": "", "says": "",
                   "usd": left, "why": "", "jobs": {}, "repair": f"{safe_key(doc.key)}-{today.replace('-', '')}", "day": today}
            with contextlib.suppress(Conflict):      # outro relógio começou este
                version = state.put("fix", safe_key(doc.key), fix, expect=old.version if old else ABSENT, ttl=KEEP)
                self._start(Doc(safe_key(doc.key), fix, version), one, most)
            return None
        return None

    def _solvable(self, id: str, one: Mapping[str, Any]) -> bool:
        """Um código novo resolveria isto, há como prová-lo daqui, e já se repetiu o bastante para não ser só uma linha ruim. É o `solvable` de
        `racky/control/fix.py`, lido do lugar."""
        pipeline, kind = self._engine.pipeline, one.get("kind")
        node = next((each for each in pipeline.nodes if each.id == one["node"]), None)
        if node is None or kind in NOT_CODE or not case.provable(pipeline, node):
            return False
        if kind == "shape":
            return not one.get("back")
        if kind == "bug" and one.get("file") and not str(one["file"]).startswith("racky/"):
            return True
        ended = [run.data for run in self._kit.state.list("run", limit=20) if run.data["state"] in ("done", "failed")][:2]
        if len(ended) == 2 and all(run["state"] == "failed" and any((each.get("error") or {}).get("incident") == id for each in run["nodes"].values()) for run in ended):
            return True
        sources = {node.id} if node.kind == "source" else {each for each in pipeline.upstream(node.id) if pipeline.node(each).kind == "source"}
        feed = [line.data for line in self._kit.state.list("feed", limit=100) if line.data.get("source") in sources]
        row = list(itertools.takewhile(lambda line: line.get("state") == "held", feed))
        return one.get("count", 0) >= IN_A_ROW and (len(row) >= IN_A_ROW or bool(row) and not row[0].get("rows"))

    def _start(self, doc: Doc, one: Mapping[str, Any], most: float) -> None:
        """Junta o que se sabe e chama o pensador. O que falta para provar é dito antes de gastar."""
        fix, id = doc.data, doc.data["repair"]
        try:
            old = self._running()
            if old is None or package.digest(old) != fix["base"]:
                return self._end(doc, "gave_up", MOVED, usd=0.0)
            if why := self._gather(old, id, one, fix["incident"], most):
                return self._end(doc, "gave_up", why, usd=0.0)
            job = self._kit.jobs.start(THINK, {"repair": id, "round": 1, "usd": round(fix["usd"], 6)})
        except (PlaceError, ValueError, KeyError) as error:
            self._engine.hands.log(fix["node"], f"The repair could not begin: {error}", "warn")
            return self._end(doc, "gave_up", "The repair could not begin. Try again with the Mac open.", usd=fix["usd"] if self._kit.files.get(box.key("began", id)) else 0.0)
        self._change(doc, jobs={"think": job})
        self._engine.hands.log(fix["node"], f"Claude started to repair {fix['node']}")

    def _gather(self, old: Mapping[str, bytes], id: str, one: Mapping[str, Any], incident: str, most: float) -> str:
        """Grava `repair/in/<id>.zip`, ou diz por que não adianta."""
        pipeline, place, now = self._engine.pipeline, self._kit.place, self._kit.now()
        about = case.Case(dict(one), evidence.past(place, pipeline, incident, now), at=now, usd=most)
        node = pipeline.node(one["node"])
        for source in pipeline.of("source"):
            about.good[source.id], about.now[source.id] = case.answers(place, source.id, one)
        for source in case.asked(pipeline, one):
            if (kept := self._kit.state.get("cursor", source.id)) and kept.data.get("cursor") is not None:
                about.cursors[source.id] = kept.data["cursor"]
            if not about.now[source.id]:
                fine = self._ask(source, id, about.cursors.get(source.id))
                about.now[source.id] = case.fresh(place, source.id, id)
                if source is node and fine and one.get("kind") != "shape" and not about.past.held.get(source.id):
                    return "It works again by itself, so nothing was changed."
        waiting = any(any(sides.values()) for sides in (about.past.held, about.past.stopped, about.past.lost))
        if not waiting and not any(about.now.values()):
            return f"Racky has nothing from {node.title} to try a repair with. Try again with the Mac open."
        others = [doc.data for doc in self._all("incident") if doc.key != incident and doc.data["state"] == "open" and doc.data["node"] == one["node"]
                  and doc.data.get("kind") == "shape"]
        self._kit.files.put(box.key("in", id), package.pack(case.pack(old, pipeline, about, others)), type="application/zip")
        return ""

    def _ask(self, source: model.Node, id: str, cursor: Any) -> bool:
        """Pergunta de novo ao app com o código que roda, só para guardar o que ele responde. Diz se deu certo e veio alguma linha. De onde a busca parou
        pode não haver nada de novo: aí pergunta do começo, enquanto couber no tempo."""
        until = self._kit.now() + ASK
        for start in (cursor, None) if cursor is not None else (None,):
            came = False
            try:
                for page in self._engine.hands.pages(source, until, run=case.run(id), cursor=start):
                    came = came or any(batch["rows"] for batch in page["tables"].values())
            except Trouble:
                return False
            if came:
                return True
        return False

    def _running(self) -> dict[str, bytes] | None:
        code = self._kit.state.get("meta", "code")
        data = self._kit.files.get(f"code/{code.data['version']}.zip") if code else None
        return box.opened(data) if data else None

    # Andar -------------------------------------------------------------------------------------------------------------------------------
    def _along(self, doc: Doc, paused: bool) -> Doc | None:
        """Um passo. Devolve a ficha nova, ou None quando agora é só esperar (ou acabou)."""
        fix, files = doc.data, self._kit.files
        id, number, usd = fix["repair"], fix["round"], fix["usd"]
        if self._live() == fix["new"] != "":       # quem publicou morreu antes de anotar
            return self._applied(doc)
        if self._kit.now() >= fix["at"] + TOO_LONG and "publish" not in fix["jobs"]:
            done = self._read(box.key("done", id))
            return self._end(doc, "gave_up", LATE, usd=_cost(done, usd))
        if fix["state"] == "judging":
            return self._judged(doc, paused)
        if number < ROUNDS and (tried := files.get(box.key("tried", id, number + 1))):
            return self._tried(doc, tried, number + 1)
        if not fix["jobs"] and self._kit.now() >= fix["at"] + QUIET and files.get(box.key("began", id)) is None:
            if one := self._kit.state.get("incident", fix["incident"]):
                self._start(doc, one.data, cap(self._engine.pipeline))       # se o primeiro ainda aparecer, `began` deixa só um dos dois
            return None
        gone = self._gone(fix["jobs"].get("think"))
        done = self._read(box.key("done", id))
        if done or gone:
            if number < ROUNDS and files.get(box.key("tried", id, number + 1)):      # gravou no meio desta olhada
                return doc
            says = str(done.get("says") or DIED) if done and done.get("state") == "gave_up" else DIED
            return self._end(doc, "gave_up", says, usd=_cost(done, usd))
        return None

    def _tried(self, doc: Doc, tried: bytes, number: int) -> Doc | None:
        """Uma tentativa nova: primeiro as travas que não rodam nada, e só depois o juiz."""
        fix = doc.data
        old = self._running()
        if old is None or package.digest(old) != fix["base"]:
            return self._end(doc, "gave_up", MOVED)
        try:
            new = box.merged(old, box.tried(tried)[0])
            found = locks.code(old, new, fix["node"])
            bad = found.bad
        except box.Bad as error:
            new, bad = {}, [str(error)]
        if bad:
            self._refuse(fix, number, bad)
            return self._change(doc, round=number, new="")
        going = self._change(doc, round=number, new=package.digest(new), state="judging", jobs={"think": fix["jobs"].get("think")})
        return self._call(going) if going else None

    def _call(self, doc: Doc) -> Doc | None:
        """Chama o juiz. Dois não fazem mal: só o primeiro veredito vale."""
        fix = doc.data
        try:
            job = self._kit.jobs.start(JUDGE, {"repair": fix["repair"], "round": fix["round"], "usd": 0.0})
        except PlaceError as error:
            self._engine.hands.log(fix["node"], f"The test of the repair could not start: {error}", "warn")
            return None                  # a próxima olhada tenta de novo
        self._change(doc, jobs={**fix["jobs"], "judge": job, "asked": self._kit.now()})
        return None

    def _judged(self, doc: Doc, paused: bool) -> Doc | None:
        fix, jobs = doc.data, doc.data["jobs"]
        verdict = self._said(fix)
        if verdict is None:
            if "judge" not in jobs:
                return self._call(doc)
            if not self._gone(jobs["judge"]):
                return None
            self._refuse(fix, fix["round"], ["The test stopped in the middle. The code may use too much memory, or never stop."])
            verdict = self._said(fix) or {}
        if verdict.get("ok") is not True:
            return self._change(doc, state="thinking", new="")
        done = self._read(box.key("done", fix["repair"]))
        if done is None and not self._gone(jobs.get("think")):       # ele grava quanto gastou assim que lê o veredito
            return None
        return self._passed(doc, verdict, _cost(done, fix["usd"]), paused)

    def _refuse(self, fix: Fix, number: int, bad: list[str]) -> None:
        text = "\n".join([f"Not good yet, {box.many(len(bad), 'thing')} to fix:", *(f"- {box.visible(one)}" for one in bad)])
        verdict = {"ok": False, "says": box.short(bad[0], 300), "report": text, "waits": "", "over": False, "base": fix["base"], "new": ""}
        self._kit.files.put(box.key("no", fix["repair"], number), json.dumps(verdict, ensure_ascii=False).encode("utf-8", "replace"), if_absent=True,
                            type="application/json")

    def _said(self, fix: Fix) -> dict[str, Any] | None:
        """O veredito do juiz, ou a recusa daqui. Um sim escrito em `repair/in/` não é de ninguém que possa dizer sim."""
        if (verdict := self._read(box.key("verdict", fix["repair"], fix["round"]))) is not None:
            return verdict
        refused = self._read(box.key("no", fix["repair"], fix["round"]))
        return refused if refused is not None and refused.get("ok") is False else None

    def _gone(self, job: str | None) -> bool:
        return job is not None and self._kit.jobs.state(job) in ("done", "failed", "gone")

    def _read(self, key: str) -> dict[str, Any] | None:
        """Um arquivo do pensador ou do juiz: só um objeto, e o resto é como se fosse vazio."""
        data = self._kit.files.get(key)
        if data is None:
            return None
        try:
            found = json.loads(data)
        except (ValueError, RecursionError):
            return {}
        return found if isinstance(found, dict) else {}

    def _live(self) -> str:
        code = self._kit.state.get("meta", "code")
        return str(code.data["sha256"]) if code else ""

    # Valer -------------------------------------------------------------------------------------------------------------------------------
    def _passed(self, doc: Doc, verdict: Mapping[str, Any], usd: float, paused: bool) -> Doc | None:
        """O que foi provado é o que está aqui, e entra no lugar do que está rodando? As contas são feitas de novo: do juiz só se aceita o sim."""
        fix, old = doc.data, self._running()
        tried = self._kit.files.get(box.key("tried", fix["repair"], fix["round"]))
        if old is None or package.digest(old) != fix["base"]:
            return self._end(doc, "gave_up", MOVED, usd=usd)
        try:
            changed, says = box.tried(tried or b"")
        except box.Bad:
            return self._end(doc, "gave_up", DIED, usd=usd)
        new = box.merged(old, changed)
        found = locks.code(old, new, fix["node"])
        if found.bad or {verdict.get("base"), fix["base"]} != {package.digest(old)} or {verdict.get("new"), fix["new"]} != {package.digest(new)}:
            return self._end(doc, "gave_up", "What was tested is not what would go live, so nothing was changed.", usd=usd)
        if why := self._waits(fix, found, str(verdict.get("waits") or ""), paused):
            return self._end(doc, "ready", says, usd=usd, why=why)
        kept = self._read(box.key("published", fix["repair"], fix["round"]))
        if kept is None:
            return self._keep(doc, says, usd)
        if kept.get("ok") is not True or kept.get("version") != fix["new"][:12]:
            self._engine.hands.log(fix["node"], f"The repair could not go live by itself: {box.said(str(kept.get('why')))}", "warn")
            return self._end(doc, "ready", says, usd=usd, why=ONLY_YOU)
        try:
            swap.switch(self._kit.place, fix["new"], by="Claude", why=says, now=self._kit.now(), instead_of=fix["base"])
        except Conflict:
            return self._end(doc, "gave_up", MOVED, usd=usd)
        return self._applied(doc, usd)

    def _keep(self, doc: Doc, says: str, usd: float) -> None:
        """Pede ao pensador que guarde em `code/` o que foi provado, e espera o que ele diz. Quem não responde é chamado mais uma vez; depois, o conserto
        provado espera a pessoa."""
        fix, jobs, now = doc.data, doc.data["jobs"], self._kit.now()
        if "publish" in jobs and not (self._gone(jobs["publish"]) or now >= jobs["sent"] + QUIET):
            return
        why = "It did not answer."
        if jobs.get("sends", 0) < SENDS:
            try:
                job = self._kit.jobs.start(THINK, {"repair": fix["repair"], "round": fix["round"], "usd": 0.0, "do": "publish", "base": fix["base"][:12]})
            except Unavailable:              # a próxima olhada tenta de novo
                raise
            except PlaceError as error:
                why = str(error)
            else:
                self._change(doc, jobs={**jobs, "publish": job, "sent": now, "sends": jobs.get("sends", 0) + 1})
                return
        self._engine.hands.log(fix["node"], f"The repair could not go live by itself: {why}", "warn")
        self._end(doc, "ready", says, usd=usd, why=ONLY_YOU)

    def _waits(self, fix: Fix, found: locks.Found, proof: str, paused: bool) -> str:
        """Por que este não entra sozinho: as condições do passo 6 do `06-servico.md`. "" quando entra."""
        state = self._kit.state
        on, one = state.get("meta", "auto_fix"), state.get("incident", fix["incident"])
        applied = sum(doc.data["state"] == "applied" and doc.data["day"] == self._kit.day() for doc in self._all("fix"))
        reasons = [*found.waits, *([box.short(proof, 1000)] if proof else []), *(why for why, true in (
            ("fixing without asking is off", not (on and on.data.get("on") is True)),
            (asks.WENT_BACK, asks.waits(on.data if on else None, fix["node"], one.data.get("kind") if one else asks.ANY)), ("the pipeline is paused", paused),
            ("it stopped happening by itself", one is None or one.data["state"] != "open"),
            (f"{A_DAY} fixes already went live today", applied >= A_DAY)) if true)]
        return "; ".join(dict.fromkeys(reasons))

    def _applied(self, doc: Doc, usd: float | None = None) -> None:
        """O código já vale: o que esperava anda, e a pessoa fica sabendo. Refazer dá no mesmo."""
        fix, engine, id = doc.data, self._engine, doc.data["incident"]
        changed, says = box.tried(self._kit.files.get(box.key("tried", fix["repair"], fix["round"])) or b"")
        engine.swap.look(now=True)
        engine.release(id)
        engine.again(id, {name.split("/")[2] for name in changed if name.startswith(f"{box.OURS}connectors/")})
        one = self._kit.state.get("incident", id)
        run = one.data.get("run") if one else None
        if run and (engine.runs.going(run) or engine.runs.read(run)["state"] == "failed"):    # pode ter parado só num galho
            engine.resume(run)
        with contextlib.suppress(Conflict):
            self._kit.state.put("notice", newest_first_key(fix["at"], fix["repair"]), {
                "alert": "fix", "node": fix["node"], "text": "Fixed while your Mac was closed", "says": says, "fix": id, "count": 1, "at": self._kit.now(), "since": None},
                expect=ABSENT, ttl=KEEP)
        if usd is None:
            usd = _cost(self._read(box.key("done", fix["repair"])), fix["usd"])
        self._end(doc, "applied", says, usd=usd, why="")


def _cost(done: Mapping[str, Any] | None, most: float) -> float:
    """O que o pensador diz que gastou, se faz sentido; senão, tudo que ele podia."""
    usd = done.get("usd") if done else None
    return min(float(usd), most) if isinstance(usd, (int, float)) and not isinstance(usd, bool) and usd >= 0 else most
