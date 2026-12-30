"""O pensador (`@think`): a única parte que chama o modelo. Lê o dossiê, conversa, grava tentativas e espera o veredito de cada uma. Nunca roda nada.

Também é ela quem guarda em `code/` o que o juiz aprovou (`"do": "publish"`): o motor roda o código do pipeline, e por isso não escreve ali. Esse pedido não
chama o modelo nem roda o conserto: relê o que foi escrito, o que foi provado e o que está no ar, e refaz as contas.

O que o modelo devolve é dado. Ele só tem estas ferramentas, e nenhuma sai de `pipeline/` e `evidence/`: o pior que um texto de fora consegue, mandando
nele, é uma tentativa recusada. Cada arquivo é gravado uma vez só (`if_absent`); o mesmo pedido entregue duas vezes acha `began` e sai sem gastar.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.places import package
from racky.ports import Files, PlaceError
from racky.repair import box, case, locks
from racky.repair.claude import Client, Endpoint, Stopped

ROUNDS, LONG = 6, 20 * 60     # voltas e segundos
MARGIN = 30                   # segundos guardados para gravar o fim
LOOK = 5.0                    # segundos entre uma olhada e outra no veredito
PAGE, FOUND = 30_000, 100     # letras de uma leitura e linhas de uma busca
ASKS = 80                     # respostas do modelo
QUIET = 2                     # vezes seguidas em que ele pode parar sem pedir nada

Doc = dict[str, Any]


def _tool(name: str, text: str, needed: Mapping[str, str], **more: str) -> Doc:
    kinds = {"line": {"type": "integer"}}
    fields = {field: {**kinds.get(field, {"type": "string"}), "description": about} for field, about in {**needed, **more}.items()}
    return {"name": name, "description": text, "input_schema": {"type": "object", "properties": fields, "required": list(needed), "additionalProperties": False}}


_PATH = "Like pipeline/steps/clean.py"
TOOLS = [
    _tool("list", "The files here, with their sizes.", {}, folder="Only the ones in this folder"),
    _tool("read", f"A file, up to {PAGE:,} characters at a time.", {"path": _PATH}, line="Start at this line. The first is 1"),
    _tool("search", "The lines that have this text, in every file. Plain text, not a pattern. Upper and lower case are the same.", {"text": "What to find"},
          folder="Only in this folder"),
    _tool("replace", "Puts one text in the place of another in a file of pipeline/. The old text must be there exactly once.",
          {"path": _PATH, "old": "The text that is there, exactly", "new": "The text to put there"}),
    _tool("write", "Writes a whole file in pipeline/. For a small change, use replace.", {"path": _PATH, "content": "The whole file"}),
    _tool("test", "Tests the change with real data, on the old code and on the new. Takes one to three minutes. When it passes, the repair is done.",
          {"says": "One or two sentences for the person: what changed out there and what you did"}),
    _tool("give_up", "Ends the repair without a change, when code cannot solve it.", {"why": "One or two sentences for the person: why, and what they can do"}),
]


def run(files: Files, endpoint: Endpoint, job: Doc, *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
    """`job` = {"repair", "round", "usd", "seconds"?}: `seconds` é quanto falta para a nuvem parar este papel."""
    id = str(job["repair"])
    if job.get("do") == "publish":
        return _publish(files, id, int(job["round"]), str(job.get("base")))
    if not files.put(box.key("began", id), b"{}", if_absent=True):
        return
    until = clock() + min(LONG, float(job.get("seconds") or LONG) - MARGIN)
    client = Client(endpoint, float(job["usd"]), until, clock=clock, sleep=sleep)
    thinker: _Thinker | None = None
    state, says = "gave_up", "The repair stopped in the middle."
    try:
        whole = box.opened(files.get(box.key("in", id)) or b"")
        client.limit = f"Stopped at your limit of US$ {f'{case.read(whole[box.PAST]).usd:.2f}'.removesuffix('.00')} a day."
        thinker = _Thinker(files, id, client, whole)
        state, says = thinker.work()
    except Stopped as stopped:
        says = str(stopped)
    except (PlaceError, box.Bad, KeyError, ValueError) as error:
        says = f"The files of this repair could not be used: {type(error).__name__}."
    finally:
        done = {"state": state, "says": box.said(says), "usd": round(client.spent, 6), "tokens": client.tokens, "rounds": thinker.round if thinker else 0}
        files.put(box.key("done", id), json.dumps(done, ensure_ascii=False).encode(), if_absent=True, type="application/json")


def _publish(files: Files, id: str, number: int, base: str) -> None:
    """Guarda `code/<versão>.zip` se é o que o juiz aprovou, sem nada a esperar, sobre a versão `base`. Do pedido só se acredita em qual é a que roda: ela é
    um pacote que uma pessoa ou este mesmo passo guardou, e o motor confere de novo antes de trocar. Feito duas vezes dá no mesmo."""
    version, why = "", ""
    try:
        version = _stored(files, id, number, base)
    except (box.Bad, ValueError, KeyError, TypeError, RecursionError) as error:
        why = str(error) if isinstance(error, box.Bad) else f"The files of this repair could not be used: {type(error).__name__}."
    files.put(box.key("published", id, number), json.dumps({"ok": bool(version), "version": version, "why": box.short(why, 300)}, ensure_ascii=False).encode(), if_absent=True,
              type="application/json")


def _stored(files: Files, id: str, number: int, base: str) -> str:
    running = files.get(f"code/{base}.zip") if re.fullmatch(r"[0-9a-f]{12}", base) else None
    verdict = json.loads(files.get(box.key("verdict", id, number)) or b"null")
    if running is None or not isinstance(verdict, dict):
        raise box.Bad("There is no running code, or no test, to compare this with.")
    old = box.opened(running)
    new = box.merged(old, box.tried(files.get(box.key("tried", id, number)) or b"")[0])
    before, after = package.digest(old), package.digest(new)
    if not before.startswith(base) or verdict.get("ok") is not True or verdict.get("waits") != "" or (verdict.get("base"), verdict.get("new")) != (before, after):
        raise box.Bad("This is not what the test approved.")
    broken = case.read(box.opened(files.get(box.key("in", id)) or b"")[box.PAST]).incident["node"]
    found = locks.code(old, new, str(broken))
    if found.bad or found.waits:
        raise box.Bad([*found.bad, *found.waits][0])
    key = f"code/{after[:12]}.zip"
    if not files.put(key, package.pack(new), if_absent=True, type="application/zip") and package.digest(box.opened(files.get(key) or b"")) != after:
        raise box.Bad("Another code is already kept with the name of this one.")
    return after[:12]


class _Over(Exception):
    """Acabou: (estado, a frase)."""


class _Thinker:
    def __init__(self, files: Files, id: str, client: Client, whole: Mapping[str, bytes]):
        self._files, self._id, self._client = files, id, client
        self._guide = whole[box.GUIDE].decode()
        self._was = box.shown(whole)
        self._now = dict(self._was)
        self.round, self._tried = 0, ""

    def work(self) -> tuple[str, str]:
        error = self._now.get(f"{box.EVIDENCE}error.md", b"").decode("utf-8", "replace")
        messages: list[Doc] = [_said(f"This is `evidence/error.md`:\n\n{error[:PAGE]}\n\nThe files here:\n{self._list('')[:PAGE]}")]
        quiet = 0
        for _ in range(ASKS):
            answer = self._client.ask(self._guide, TOOLS, messages)
            why, asked = answer["stop_reason"], [one for one in answer["content"] if one["type"] == "tool_use"]
            if why == "refusal":
                return "gave_up", "Claude did not want to work on this one."
            if why not in ("tool_use", "end_turn", "max_tokens", "stop_sequence", "pause_turn"):
                return "gave_up", "This repair is too big for Claude to read at once."
            if not answer["content"]:       # nada para guardar na conversa: pedir de novo é pedir a mesma coisa
                quiet += 1
            else:
                messages.append({"role": "assistant", "content": answer["content"]})
                try:
                    results = [self._result(one, whole=why == "tool_use") for one in asked]
                except _Over as over:
                    return over.args
                quiet = 0 if results else quiet + 1
                messages.append({"role": "user", "content": results} if results else _said(
                    "Your answer was cut in the middle. Write less at once." if why == "max_tokens" else
                    "Nothing was tested in this turn. Use test when the change is ready, or give_up when code cannot solve it."))
            if quiet > QUIET:
                return "gave_up", "Claude stopped before the repair was ready."
        return "gave_up", "Claude did not finish in time."

    def _result(self, asked: Doc, *, whole: bool) -> Doc:
        """O que uma ferramenta respondeu. `whole`: a resposta do modelo chegou ao fim; cortada, o pedido pode estar pela metade."""
        try:
            if not whole:
                raise box.Bad("Your answer was cut in the middle, so this was not done. Write less at once.")
            text, wrong = self._do(asked.get("name"), asked.get("input")), False
        except box.Bad as bad:
            text, wrong = str(bad), True
        return {"type": "tool_result", "tool_use_id": asked.get("id"), "content": text or "(empty)", **({"is_error": True} if wrong else {})}

    def _do(self, name: Any, given: Any) -> str:
        tool = next((one for one in TOOLS if one["name"] == name), None)
        if tool is None:
            raise box.Bad(f"The tools here are {', '.join(one['name'] for one in TOOLS)}.")
        known, needed = tool["input_schema"]["properties"], tool["input_schema"]["required"]
        kinds = {"string": str, "integer": int}
        if not isinstance(given, dict) or not set(needed) <= set(given) <= set(known) or \
                not all(isinstance(value, kinds[known[field]["type"]]) and not isinstance(value, bool) for field, value in given.items()):
            raise box.Bad(f"{name} takes {', '.join(known)}, and needs {', '.join(needed) or 'none of them'}.")
        return getattr(self, f"_{name}")(**given)

    # As ferramentas ----------------------------------------------------------------------------------------------------------------------
    def _list(self, folder: str = "") -> str:
        return "\n".join(f"{name}  {len(self._now[name]):,} bytes" for name in self._in(folder)) or "Nothing there."

    def _read(self, path: str, line: int = 1) -> str:
        text = self._text(path)
        lines = text.splitlines(keepends=True)[max(0, line - 1):]
        page = "".join(lines)[:PAGE]
        left = sum(map(len, lines)) - len(page)
        return f"{page}\n[{left:,} more characters. Go on with line {max(1, line) + page.count(chr(10))}.]" if left else page

    def _search(self, text: str, folder: str = "") -> str:
        if not text.strip():
            raise box.Bad("Say what to find.")
        wanted, found = text.casefold(), list[str]()
        for name in self._in(folder):
            for number, line in enumerate(self._now[name].decode("utf-8", "replace").splitlines(), 1):
                if (at := line.casefold().find(wanted)) >= 0:
                    found.append(f"{name}:{number}: {line[max(0, at - 150):at + 250].strip()}")
                if len(found) >= FOUND:
                    return "\n".join([*found, "[There is more. Search for something longer.]"])
        return "\n".join(found) or "Nothing has this text."

    def _replace(self, path: str, old: str, new: str) -> str:
        text = self._text(path)
        if not old or (times := text.count(old)) != 1:
            raise box.Bad("Say which text to replace." if not old else f"That text is there {times} times, and it has to be there once. Give more of it.")
        return self._write(path, text.replace(old, new))

    def _write(self, path: str, content: str) -> str:
        path = box.place(path)
        data = content.encode("utf-8", "replace")
        box.fits({**self._changed(), path: data})
        self._now[path] = data
        return "Done."

    def _give_up(self, why: str) -> str:
        raise _Over("gave_up", why)

    def _test(self, says: str) -> str:
        changed = self._changed()
        if not changed:
            raise box.Bad("Nothing changed in pipeline/ yet.")
        packed = package.pack({**changed, box.SAYS: box.said(says).encode()})
        self.round += 1
        self._files.put(box.key("tried", self._id, self.round), packed, if_absent=True, type="application/zip")
        verdict = self._verdict(self.round)
        if verdict["ok"]:
            raise _Over("tried", says)
        self._tried = box.said(str(verdict.get("says") or "the test did not pass"))
        if verdict.get("over"):          # nenhum outro código passaria: não adianta gastar mais
            raise _Over("gave_up", self._tried)
        if self.round >= ROUNDS:
            raise _Over("gave_up", f"Claude stopped after {ROUNDS} tries. The last problem: {self._tried}")
        return f"{str(verdict.get('report') or self._tried)[:PAGE]}\n\nThis was test {self.round} of {ROUNDS}."

    def _verdict(self, number: int) -> Doc:
        while True:
            for kind in ("verdict", "no"):
                if (data := self._files.get(box.key(kind, self._id, number))) is None:
                    continue
                found = json.loads(data)
                if not isinstance(found, dict) or not isinstance(found.get("ok"), bool):
                    raise box.Bad("The test could not be read. Test again.")
                if kind == "verdict" or not found["ok"]:       # um sim só vem do juiz
                    return found
            if self._client.clock() + LOOK > self._client.until:
                raise Stopped("The repair was not ready in time.")
            self._client.sleep(LOOK)

    # Os arquivos -------------------------------------------------------------------------------------------------------------------------
    def _in(self, folder: str) -> list[str]:
        start = folder.strip("/")
        if start and not f"{start}/".startswith((box.OURS, box.EVIDENCE)):
            raise box.Bad("The folders here are pipeline/ and evidence/.")
        return sorted(name for name in self._now if not start or name.startswith(f"{start}/") or name == start)

    def _text(self, path: str) -> str:
        data = self._now.get(box.place(path))
        if data is None:
            raise box.Bad(f"There is no {path}. Use list to see the files.")
        try:
            return data.decode()
        except UnicodeDecodeError:
            raise box.Bad(f"{path} is not text.") from None

    def _changed(self) -> dict[str, bytes]:
        return {name: data for name, data in self._now.items() if self._was.get(name) != data}


def _said(text: str) -> Doc:
    return {"role": "user", "content": [{"type": "text", "text": text}]}
