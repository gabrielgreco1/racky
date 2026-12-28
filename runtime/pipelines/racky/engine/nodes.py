"""O trabalho de um nó numa corrida: ler o que os nós de antes deixaram, fazer a parte dele e guardar o que saiu.

O que sai fica em `runs/<corrida>/<nó>/<vez>-0001.jsonl`, em pedaços de até 5 MB: a primeira linha é {"types"}, as outras são as linhas com as marcas
delas. A `vez` muda a cada tentativa, então o que uma tentativa morta deixou nunca se mistura com o que vale.
"""

from __future__ import annotations

import collections
import itertools
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from racky import checks, model, values
from racky.engine import hold, trace
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.hands import Trouble, hurried
from racky.engine.intake import Intake, Row, Unit, passes
from racky.engine.kit import GRACE, KEEP, PIECE, Kit, day, digest, stamp
from racky.engine.landing import joined, moment
from racky.engine.match import Match, people
from racky.engine.target import ROWS, Target
from racky.engine.walk import nobody, orphans, record_of, tables_only
from racky.ports import ABSENT, Message

if TYPE_CHECKING:
    from racky.engine.core import Engine

SIDE = 8      # arquivos crus abertos de cada vez
CHUNK = 1000  # linhas por chamada de um passo que trata uma por uma
BUSY = 30     # segundos até olhar de novo quando outra corrida está gravando no mesmo destino

Some = dict[str, Any]  # linhas: {"types": {coluna: tipo}, "rows": [...]}, já em JSON puro


class Later(Exception):
    """Não acabou, e nada deu errado: este nó continua daqui a `seconds`."""

    def __init__(self, seconds: float):
        super().__init__()
        self.seconds = seconds


@dataclass(slots=True)
class Shift:
    """Um nó de uma corrida enquanto está na mão de alguém."""

    key: str                # em `run/`
    run: dict[str, Any]
    node: model.Node
    begun: float
    deadline: float
    tally: Tally
    day: str
    notes: dict[str, Any] = field(default_factory=dict)  # o que anotar no nó, dê certo ou errado

    @property
    def number(self) -> int:
        return self.run["id"]

    @property
    def mine(self) -> dict[str, Any]:
        return self.run["nodes"][self.node.id]

    @property
    def job(self) -> dict[str, Any]:
        """O que vai em todo pedido ao código de fora."""
        return {"run": self.number, "attempt": self.mine["tries"] + 1, "day": self.day}


class Nodes:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def work(self, shift: Shift) -> None:
        """Faz o nó inteiro, ou lança `Trouble` ou `Later`. O que se quer guardar dele fica em `shift.notes`."""
        out = Output(self._kit, f"runs/{shift.number}/{shift.node.id}/{shift.mine['turn']}")
        {"source": self._source, "step": self._step, "check": self._check, "destination": self._destination}[shift.node.kind](shift, out)
        out.close()
        shift.notes = {"files": out.files, "rows": out.rows, **shift.notes}

    # Fonte ---------------------------------------------------------------------------------------------------------------------------
    def _source(self, shift: Shift, out: Output) -> None:
        node = shift.node
        shift.notes["raw"] = self._raw(shift)
        files = [(file, entry.get("only")) for entry in shift.notes["raw"] for file in raw_files(entry)]
        intake, bad, kept = Intake(self._engine, node, shift.tally, shift.deadline, hold=False, day=shift.day), [], []
        asked = any("prefix" in entry for entry in shift.notes["raw"])
        last: dict[str, int] = {}   # registro → o lugar da última linha dele no que esta leitura trouxe
        moved: set[int] = set()     # as de antes: a lista mudou enquanto era lida, e o mesmo registro veio em duas páginas
        gone: dict[int, Row] = {}   # lugar → o que o app apagou, numa fonte que guarda as linhas
        for at in range(0, len(files), SIDE):
            tasks = [Task(Message("", {"t": "rows", "source": node.id, "file": file, "only": only}), "", "") for file, only in files[at: at + SIDE]]
            for units, rows in intake.open(tasks):
                bad += [(unit.trouble, unit.data) for unit in units if unit.trouble]
                kept += rows if node.keep else ()
                good = []
                for row in rows:
                    if row.late:  # criado e apagado na mesma página, ou o contrário: numa corrida só o último conta
                        continue
                    if asked and row.record in last:
                        moved.add(last.pop(row.record))
                    if node.keep and row.data.get("_deleted"):
                        gone[out.rows + len(good)] = row
                    if passes(node, row.data):
                        last |= {row.record: out.rows + len(good)} if asked and row.record else {}
                        good.append({**row.data, "_trace": [row.units[0].trace]})
                out.add(values.encode(good))
        if kept:  # de uma vez: cada gravação refaz o arquivo inteiro
            intake.keep(kept)
            shift.notes["photo"] = self._engine.keep.photo()
            bad += [(row.units[0].trouble, row.data) for row in kept if row.units[0].trouble]
        out.drop(moved | {place for place, row in gone.items() if row.late})  # o app já disse outra coisa depois de apagar: não há o que apagar
        if fetched := shift.notes.get("keep"):  # o que abriu a corrida não diz o que o app manda hoje
            whole = fetched["cursor"] is None or self._anew(node)
            title = self._engine.pipeline.connectors[node.connector or ""].title
            intake.reading.into(shift.tally.data, node.id, title, shift.run["started"], past=not whole and self._cursor(node) is None, whole=whole)
        self._leave_out(shift, bad, out.rows)
        if intake.changes:
            shift.notes["changes"] = intake.changes

    def _raw(self, shift: Shift) -> list[dict[str, Any]]:
        """O que esta fonte trouxe: o que abriu a corrida, ou o que ela responde agora."""
        node, given = shift.node, shift.run["inputs"]
        if given is not None and (node.id in given or node.triggers):
            return given.get(node.id, [])
        if self._engine.pipeline.connectors[node.connector or ""].asks is None:
            return []  # só sabe avisar, e desta vez não avisou nada
        return self._fetch(shift)

    def _fetch(self, shift: Shift) -> list[dict[str, Any]]:
        """Pergunta ao app, página por página. `cursor/<nó>@<corrida>` tem as páginas que valem e de onde a próxima tentativa continua. As que vieram
        depois da última vez que o cursor andou só valem se a leitura chegar ao fim: quem continuar vai recebê-las de novo."""
        node, state, part = shift.node, self._kit.state, f"{shift.node.id}@{shift.number}"
        doc = state.get("cursor", part)
        kept, version = (doc.data, doc.version) if doc else ({"raw": [], "cursor": self._cursor(node), "whole": False}, ABSENT)
        if not kept["whole"]:
            prefix = f"raw/{node.id}/{day(shift.run['started'])}/run-{shift.number}.{shift.mine['turn']}."
            names, pages = (_page(prefix, number) for number in itertools.count(1)), 0
            done, first, before = kept["raw"], kept["cursor"], self._kit.now()
            for page in self._engine.hands.pages(node, shift.deadline, cursor=first, **shift.job):
                files = trace.page(self._kit, node, names, before, page)
                pages += len(files)
                if page["cursor"] != kept["cursor"]:
                    kept = {"raw": [*done, {"prefix": prefix, "pages": pages}], "cursor": page["cursor"], "whole": False}
                    version = state.put("cursor", part, kept, expect=version, ttl=KEEP)
                before = max(self._kit.now(), before + trace.APART * len(files))
            late = hurried(shift.begun, shift.deadline, before)
            if not late or kept["cursor"] == first:  # sem cursor, perguntar de novo só traria o mesmo começo
                kept = {"raw": [*done, {"prefix": prefix, "pages": pages}], "cursor": kept["cursor"], "whole": True}
                state.put("cursor", part, kept, expect=version, ttl=KEEP)
            if late:
                raise Later(0)  # o resto das páginas, ou a limpeza delas, com o tempo inteiro
        shift.notes["keep"] = {"cursor": kept["cursor"], "kept": node.keep}
        return [entry for entry in kept["raw"] if entry["pages"]]

    def _cursor(self, node: model.Node) -> Any:
        """De onde perguntar. Quem ganhou `keep` depois de já ter lido recomeça uma vez, para a tabela guardada ter também as linhas antigas."""
        doc = None if self._anew(node) else self._kit.state.get("cursor", node.id)
        return doc.data.get("cursor") if doc and not (node.keep and not doc.data.get("kept") and not self._appends(node)) else None

    def _appends(self, node: model.Node) -> bool:
        """Um destino que só acrescenta ficaria com as linhas antigas duas vezes."""
        pipeline = self._engine.pipeline
        return any(one.how == "append" and node.id in pipeline.upstream(one.id) for one in pipeline.of("destination"))

    def _anew(self, node: model.Node) -> bool:
        """Um destino que troca a tabela inteira precisa de tudo de novo a cada corrida."""
        pipeline = self._engine.pipeline
        return any(one.how == "replace" and node.id in pipeline.upstream(one.id) for one in pipeline.of("destination"))

    # Passo e conferência -------------------------------------------------------------------------------------------------------------
    def _step(self, shift: Shift, out: Output) -> None:
        if shift.node.match:
            return self._match(shift, out)
        for rows in self._code(shift) if shift.node.code else self._before(shift):
            out.add(rows)

    def _check(self, shift: Shift, out: Output) -> None:
        """Tudo é conferido antes de qualquer linha seguir: uma corrida ruim para aqui, e o destino fica como estava."""
        node = shift.node
        batches = list(self._code(shift) if node.code else self._before(shift))
        if node.rules:
            rows = [row for batch in batches for row in values.decode(batch) if not row.get("_deleted")]
            doc = self._kit.state.get("cursor", node.id)
            said = checks.whole(node.rules, rows, doc.data.get("last") if doc else None, shift.run["at"])
            shift.notes["checks"] = [{name: one[name] for name in ("title", "state", "text")} for one in said]
            bad = [one for one in said if one["state"] == "bad"]
            if bad:
                titles = [one["title"] for one in bad]
                raise Trouble("check", "; ".join(f"{one['title']}: {one['text']}" for one in bad), mark=values.dumps(titles),
                              title=f"{node.title}: not {titles[0]}", row=next((one["rows"][0] for one in bad if one["rows"]), None))
            shift.notes["keep"] = {"last": checks.measure(node.rules, rows)}
        if node.code or node.when:
            for batch in batches:
                out.add(batch)
        else:  # saiu o mesmo que entrou
            shift.notes |= {"files": _files(shift), "rows": sum(len(batch["rows"]) for batch in batches)}

    def _code(self, shift: Shift) -> Iterator[Some]:
        """O que a função devolve, aos pedaços quando ela trata uma linha por vez. O que foi apagado só tem a chave: passa ao lado."""
        node, alive, again = shift.node, [], list[dict[str, Any]]()
        whole = self._engine.hands.takes(node) != "row"
        for batch in self._before(shift):
            rows = [row for row in batch["rows"] if not row.get("_deleted")]
            if len(rows) < len(batch["rows"]):
                gone = [row for row in batch["rows"] if row.get("_deleted")]
                yield {**batch, "rows": gone}
                left = [{**row, "_trace": one.get("_trace") or []} for one, row in orphans(self._engine, node, gone, lambda row: row)]  # como em `Walk._left`
                if left:
                    again += left
                    batch = _together([{**batch, "rows": rows}, values.encode(left)])
                    rows = batch["rows"]
            alive.append({**batch, "rows": rows})
            if not whole:
                yield from (self._call(shift, {**batch, "rows": rows[at: at + CHUNK]}) for at in range(0, len(rows), CHUNK))
                alive.clear()
        if whole:
            inputs = {before: _together([*self._before(shift, before), values.encode(row for row in again if row["_source"] == before)])
                      for before in node.after} if len(node.after) > 1 else None
            yield self._call(shift, _together(alive), inputs=inputs)

    def _call(self, shift: Shift, batch: Some, **more: Any) -> Some:
        node = shift.node
        if self._kit.now() > shift.deadline:
            raise Trouble("stop", f'This did not finish in {node.timeout} seconds. Give it a longer "timeout", or "runs": "job".', mark="timeout")
        with self._engine.keep.shot() as (photo, kept):
            made = self._engine.hands.call(node, node.kind, shift.deadline, batch=batch, keep=kept, once=tables_only(self._engine.pipeline, node), **shift.job, **more) or {"types": {}, "rows": []}
        shift.notes["photo"] = photo
        if photo and any(self._engine.pipeline.node(id).keep for id in self._engine.pipeline.upstream(node.id)):  # como em `Walk._together`
            made = {**made, "rows": [{"_source": node.id, "_at": stamp(photo / 1000), **row} if row.get("_source", node.id) == node.id else row for row in made["rows"]]}
        return made

    def _match(self, shift: Shift, out: Output) -> None:
        """Dá a cada linha o id da pessoa. Quando duas pessoas viram uma, o que isso muda em cada destino já fica na porta dele."""
        node, landing = shift.node, self._engine.landing
        assert node.match
        into, lost = node.match["into"], []
        match = Match(self._kit, node.id, list(node.match["by"]), [landing.table(one) for one in people(self._engine.pipeline, node)])
        for batch in self._before(shift):
            found = list(zip(batch["rows"], self._kit.each(lambda row: match.person(row, record_of(self._engine.pipeline, row), moment(row, shift.run["at"])), batch["rows"])))
            lost += [(nobody(node), row) for row, person in found if person is None]
            out.add({"types": {**batch["types"], into: "text"}, "rows": [{**row, into: person} for row, person in found if person]})
        for to, lines in match.lines.items():
            landing.stage(to, f"run-{shift.number}-{node.id}-{shift.mine['turn']}", lines)
        match.close()
        self._leave_out(shift, lost, out.rows)

    def _makers(self, shift: Shift) -> Callable[[Row], dict[str, float | None]]:
        """Como `Walk.makers`: aqui a linha montada do zero tem a hora da corrida, ou a da foto quando o passo pode ter olhado as linhas guardadas."""
        pipeline, nodes = self._engine.pipeline, shift.run["nodes"]
        steps = [id for id in pipeline.upstream(shift.node.id) if pipeline.node(id).code]

        def made(row: Row) -> dict[str, float | None]:
            photo = nodes.get(row.data.get("_source") or "", {}).get("photo") or max((one.get("photo") or 0 for one in nodes.values()), default=0)
            return {id: photo / 1000 for id in steps} if photo else {shift.node.after[0]: shift.run["at"]}
        return made

    # Destino -------------------------------------------------------------------------------------------------------------------------
    def _destination(self, shift: Shift, out: Output) -> None:
        """Grava. Uma corrida por vez em cada destino, e a versão é a hora dos dados: refazer uma corrida antiga não passa por cima da nova."""
        node, run, landing = shift.node, shift.run, self._engine.landing
        batches = list(self._before(shift))
        types: dict[str, str] = {}
        for batch in batches:
            types = joined(types, {name: kind for name, kind in batch["types"].items() if name[0] != "_"})
        landing.learn(node.id, types)
        turn = self._engine.turns.begin(f"write:{node.id}", lambda _: [shift.number], shift.deadline + GRACE)
        if turn is None:
            raise Later(BUSY)
        with self._engine.turns.care(turn):
            target, at, kept = Target(self._engine, node, shift.deadline, shift.job), run["at"], turn.kept
            if node.how == "replace" and kept.get("at", 0) > at:
                shift.notes["note"] = "A newer run already filled this table."
            else:
                self._write(shift, target, [row for batch in batches for row in batch["rows"]], kept)
            size = target.size({"size": kept.get("size")})  # uma vez por corrida cabe sempre
            shift.tally.data["wrote"] = {"to": node.id, "rows": shift.notes.get("written", 0), "total": size["size"], "at": self._kit.now()}
        self._engine.turns.end(turn, ready=target.ready or kept.get("ready"), at=max(at, kept.get("at", 0)), **size)
        if self._engine.pipeline.next(node.id) and node.when:
            for batch in batches:
                out.add(batch)
        else:
            shift.notes |= {"files": _files(shift), "rows": sum(len(batch["rows"]) for batch in batches)}

    def _write(self, shift: Shift, target: Target, rows: list[dict[str, Any]], kept: Mapping[str, Any]) -> None:
        node, run, files = shift.node, shift.run, self._kit.files
        v, left, bad = int(run["at"] * 1000) + run["id"] - run["origin"], [], []
        if node.how == "merge":
            pipeline = self._engine.pipeline
            by_person = any(one.match and node in people(pipeline, one) for one in pipeline.nodes)
            # Um aviso atrasado abre uma corrida mais nova que a do certo: aí quem decide é a hora de cada linha, contra a que a tabela já ouviu
            known = by_person or any(one.webhook and one.id in pipeline.upstream(node.id) for one in pipeline.of("source"))
            moments = [moment(row, run["at"]) for row in rows] if known else range(len(rows))  # na mesma corrida, a última linha é a que vale
            seen = max((run["nodes"][id].get("photo") or 0 for id in pipeline.upstream(node.id) if pipeline.node(id).code), default=0)  # como em `Walk.seen`
            units = [Unit(_REDO, None, at, next(iter(row.get("_trace") or ()), "")) for at, row in zip(moments, rows)]
            lines = self._engine.landing.merge(node, [Row(row, [unit], record_of(self._engine.pipeline, row)) for row, unit in zip(rows, units)], node.after[0],
                                               v=None if known else v, seen=lambda row: seen, makers=self._makers(shift))
            bad = [(unit.trouble, unit.data) for unit in units if unit.trouble]
            if by_person:  # junto vai o que as pessoas que viraram uma só deixaram na porta, desta corrida ou de uma que parou antes daqui
                left = [file.key for file in files.list(f"stage/{node.id}/")]
                lines = _newest([*(line for data in self._kit.each(files.get, left) for line in values.from_lines(data or b"")), *lines])
        else:
            passed = {trace.key(entry["file"]) for entries in (run["inputs"] or {}).values() for entry in entries if entry.get("again")}
            lines = _each_once(node.id, run["origin"], [row for row in rows if not _passed(row, passed)], v)
        if lines or node.how == "replace" and target.columns:
            target.prepare(kept)
            for at in range(0 if left else shift.mine.get("sent", 0), max(1, len(lines)), ROWS):
                target.write(lines[at: at + ROWS])
                shift.notes["sent"] = at + ROWS
                if at + ROWS < len(lines) and hurried(shift.begun, shift.deadline, self._kit.now()):
                    raise Later(0)
        self._engine.alerts.wrote(node, lines, target.columns, whole=node.how == "replace")
        files.delete(left)
        shift.notes["written"] = len(lines) - target.known - target.doubts
        told = [f"{_messages(target.known)} not sent again." if target.known else "",
                f"{_messages(target.doubts)} may not have been sent." if target.doubts else ""]
        if any(told):
            shift.notes["note"] = " ".join(filter(None, told))
        self._leave_out(shift, bad, len(lines))

    # Ajuda ---------------------------------------------------------------------------------------------------------------------------
    def _before(self, shift: Shift, *only: str) -> Iterator[Some]:
        """O que os nós de antes deixaram, um arquivo por vez, só com as linhas que cumprem o `when` deste."""
        for file in _files(shift, *only):
            data = self._kit.files.get(file)
            if data is None:
                raise Trouble("stop", "The saved rows of this run are gone. Start a new run.")
            head, *rows = values.from_lines(data)
            if shift.node.when:
                rows = [row for row, real in zip(rows, values.decode({**head, "rows": rows})) if passes(shift.node, real)]
            if rows:
                yield {**head, "rows": rows}

    def _leave_out(self, shift: Shift, bad: list[tuple[Trouble, dict[str, Any] | None]], good: int) -> None:
        """Uma linha sem o que não pode faltar fica de fora, com o motivo na tela, e as outras seguem. Se nenhuma serve, ou se o erro não é da
        linha, quem para é o nó."""
        if not bad:
            return
        worst = next((trouble for trouble, _ in bad if trouble.kind != "needed"), None if good else bad[0][0])
        if worst:
            raise worst
        now, (incident, about) = self._kit.now(), hold.about(shift.node, bad[0][0])
        for trouble, data in bad:
            shift.tally.incident(incident, now, {**about, "run": shift.number}, example={"run": shift.number, "why": trouble.text, "at": now,
                                                                                         "row": hold.example(data)})
        shift.notes |= {"incident": incident, "note": f"{len(bad)} row{'' if len(bad) == 1 else 's'} left out. {bad[0][0].text}"}


class Output:
    """O que sai de um nó, em pedaços."""

    def __init__(self, kit: Kit, prefix: str):
        self._kit, self._prefix = kit, prefix
        self.files: list[str] = []
        self.rows = 0
        self._types: dict[str, str] = {}
        self._lines: list[bytes] = []
        self._size = 0

    def add(self, batch: Some) -> None:
        types = batch["types"]
        if any(self._types.get(name, kind) != kind for name, kind in types.items()):
            self.close()  # a mesma coluna com outro tipo vai para outro pedaço: nenhum valor muda de cara
        self._types |= types
        for row in batch["rows"]:
            text = values.dumps(row).encode("utf-8", "replace")
            if self._size + len(text) > PIECE:
                self.close()
                self._types = dict(types)
            self._lines.append(text)
            self._size += len(text) + 1
        self.rows += len(batch["rows"])

    def drop(self, places: set[int]) -> None:
        """Tira estas linhas, contadas desde a primeira."""
        if not places:
            return
        self.close()
        first = 0
        for file in self.files:
            head, *rows = (self._kit.files.get(file) or b"").splitlines()
            left = [row for place, row in enumerate(rows, first) if place not in places]
            if len(left) < len(rows):
                self._kit.files.put(file, b"\n".join([head, *left]) + b"\n", type="application/x-ndjson")
            first += len(rows)
        self.rows -= len(places)

    def close(self) -> None:
        if self._lines:
            self.files.append(f"{self._prefix}-{len(self.files) + 1:04d}.jsonl")
            head = values.dumps({"types": self._types}).encode()
            self._kit.files.put(self.files[-1], b"\n".join([head, *self._lines]) + b"\n", type="application/x-ndjson")
        self._types, self._lines, self._size = {}, [], 0


_REDO = Task(Message("", {}), "", "", again=True)  # numa corrida toda linha é gravada de novo, mudada ou não: a anterior pode ter parado antes


def raw_files(entry: Mapping[str, Any]) -> list[str]:
    """Os arquivos crus de uma entrada: {"file", "only"?}, ou {"prefix", "pages"} do que foi perguntado numa corrida."""
    return [entry["file"]] if "file" in entry else [_page(entry["prefix"], number) for number in range(1, entry["pages"] + 1)]


def _page(prefix: str, number: int) -> str:
    return f"{prefix}{number:05d}.jsonl"


def _files(shift: Shift, *only: str) -> list[str]:
    return [file for before in only or shift.node.after for file in shift.run["nodes"][before]["files"]]


def _together(batches: Iterable[Some]) -> Some:
    return values.encode(row for batch in batches for row in values.decode(batch))


def _passed(row: Mapping[str, Any], files: Collection[str]) -> bool:
    """Se tudo de que esta linha saiu já foi acrescentado por outra corrida. O rastro tem até cinco: com cinco, pode haver mais, e na dúvida ela vai."""
    traces = row.get("_trace") or ()
    return 0 < len(traces) < 5 and all(one in files for one in traces)


def _each_once(node: str, origin: int, rows: Iterable[Mapping[str, Any]], v: int) -> list[dict[str, Any]]:
    """Linhas que só se acrescentam. O id é o conteúdo mais a corrida: refazer dá o mesmo id, e duas linhas iguais continuam duas."""
    seen: collections.Counter[str] = collections.Counter()
    lines = []
    for row in rows:
        if not row.get("_deleted"):
            data = {name: value for name, value in row.items() if name[0] != "_"}
            text = digest(values.dumps(data), size=32)
            seen[text] += 1
            lines.append({"k": digest(node, str(origin), text, str(seen[text]), size=32), "v": v, "row": data})
    return lines


def _newest(lines: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    newest: dict[str, dict[str, Any]] = {}
    for line in lines:
        if line["v"] >= newest.get(line["k"], line)["v"]:
            newest[line["k"]] = line
    return list(newest.values())


def _messages(many: int) -> str:
    return "1 message" if many == 1 else f"{many} messages"
