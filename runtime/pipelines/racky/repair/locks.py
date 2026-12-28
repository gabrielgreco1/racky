"""As travas de um conserto: o que ele não pode fazer, dito numa frase que ajuda quem conserta a acertar.

Só contas sobre arquivos (`{caminho no pacote: bytes}`) e linhas: nada aqui roda código, abre arquivo ou usa a rede. Quem roda o código no sandbox é
`harness`; na nuvem, o juiz chama estas mesmas. Cada resposta é um `Found`:
  bad    não passa
  waits  passa, mas só com a pessoa lendo: nunca entra sozinho com `auto_fix`
O que o código pode usar é uma lista curta do que não faz mal (`uses.py`). Na nuvem, o que está fora dela não passa e nem roda.
"""

from __future__ import annotations

import ast
import collections
import contextlib
import datetime as dt
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from racky import values
from racky.repair import uses
from racky.repair.uses import LIBRARY, OURS, READY, shown as name

Files = Mapping[str, bytes]
Rows = Sequence[Mapping[str, Any]]

DESIGN = "pipeline/pipeline.json"
CUT = 0.10            # parte das linhas que pode faltar
MOST = 0.5            # uma coluna que mudou em mais linhas do que isto mudou de sentido
SEEN = 3              # linhas iguais para poder dizer "a maioria"
SHOWN = 3             # exemplos em cada frase

# O que um conserto pode mudar em cada arquivo de desenho. O resto é decisão da pessoa.
_NODE = {"title", "text", "why", "timeout", "tries"}
_SOURCE = _NODE | {"config", "add"}
_CONNECTOR = {"gives", "hosts", "docs", "about", "built", "title", "short", "logo"}
_KEPT_COLUMN = ("type", "needed", "default")
_READS = {"read_text", "read_bytes", "__file__", "get_data", "open"}
_ASKS = {"post": "sends something with ctx.http.post", "put": "sends something with ctx.http.put", "patch": "sends something with ctx.http.patch",
         "delete": "sends something with ctx.http.delete", "request": "asks with ctx.http.request", "dial": "opens a connection with ctx.dial",
         "values": "reads the sign-in with ctx.values", "now": "uses the clock", "today": "uses the clock", "utcnow": "uses the clock"}
_PLACE = re.compile(r"://|www\.|^/[\w{]|^[\w.{}-]+/[\w./{}?=&-]+$")
_KIND = re.compile(r"(application|text)/(json|xml|html|csv|plain|x-www-form-urlencoded)")   # `Accept` de um pedido, não um endereço
_HIDES = {"getattr", "setattr", "vars", "globals", "locals", "delattr", "dir"}
_INSIDE = re.compile(r"\{[^{}]*[.\[]_")          # "{0._headers}".format(ctx)
_REQUEST = {"params", "headers", "json", "data"}  # o que vai num pedido não é linha
# O que nenhum conserto precisa e um truque sim: sair do sandbox, falar com a rede sem a lista de endereços, ou montar código que ninguém leu
_OUT = {*("os sys subprocess socket ssl ctypes multiprocessing threading asyncio concurrent signal pty gc inspect importlib builtins pkgutil runpy marshal pickle "
          "shelve shutil tempfile glob fcntl mmap resource ftplib smtplib imaplib poplib telnetlib nntplib socketserver xmlrpc webbrowser code codeop pdb "
          "cffi requests httpx aiohttp urllib3").split(), "urllib.request", "http.client", "http.server"}
_MINE = {"racky.clean", "racky.values", "racky.http.HTTPError", "racky.http.RETRY", "racky.http.retry_after", "racky.connect.sheets", "racky.connect.pg",
         "racky.connect.mcp", "racky.library"}     # do Racky, o que um conector usa. O resto abre a rede ou a chave por fora de `ctx`
_SHARED = {"racky", "clean", "values", "sheets", "pg", "mcp", "learn"}
_RUNS = {"eval", "exec", "compile", "__import__", "breakpoint", "input", "__builtins__", "__loader__", "__spec__"}
_DEEP = {"__globals__", "__builtins__", "__subclasses__", "__code__", "__closure__", "__mro__", "__bases__", "__base__", "__getattribute__", "__loader__", "__spec__",
         "__import__", "__reduce__", "__self__", "__func__", "f_globals", "f_locals", "f_back", "gi_frame", "tb_frame", "modules"}
_SPELLS = {"b64decode", "b32decode", "b85decode", "a85decode", "fromhex", "unhexlify", "chr", "rot13"}   # escreve um texto que não se lê no código
_USUAL = {"utf8", "utf8sig", "ascii", "latin1", "iso88591", "iso885915", "cp1252", "windows1252", "utf16"}
_SAID = {"title", "text", "why", "short", "logo", "about", "docs"}


@dataclass(slots=True)
class Found:
    bad: list[str] = field(default_factory=list)
    waits: list[str] = field(default_factory=list)

    def __iadd__(self, other: Found) -> Found:
        self.bad += [one for one in other.bad if one not in self.bad]
        self.waits += [one for one in other.waits if one not in self.waits]
        return self


# O que foi escrito ---------------------------------------------------------------------------------------------------------------------------
def code(old: Files, new: Files, node: str, *, strict: bool = True) -> Found:
    """O pacote do conserto contra o que roda. `node`: o que quebrou. `strict`: o que está fora de `uses.py` não passa. É a nuvem, onde a prova não tem um
    sandbox do sistema em volta. Com `strict=False`, no Mac, ele é provado e espera a pessoa."""
    found, changed = Found(), changes(old, new)
    if not changed:
        return Found(["Nothing changed in code/ yet."])
    for file in changed:
        found += _file(file, old.get(file), new.get(file))
    if not found.bad:
        found += _written(old, new, strict)
        mine = belongs(old, node)
        others = [name(file) for file in changed if not mine or not file.startswith(mine)]
        if others:
            found.waits.append(f"it changes {_some(others)}, which is not the part that broke")
        elif len(changed) > 1:
            found.waits.append("it changes more than one file")
    return found


def changes(old: Files, new: Files) -> list[str]:
    """Os arquivos que ficaram diferentes, do pipeline e dos conectores do Racky que ele usa."""
    return sorted(file for file in old.keys() | new.keys() if file.startswith((OURS, LIBRARY)) and not file.startswith(READY)
                  and old.get(file) != new.get(file))


def belongs(files: Files, node: str) -> str:
    """O arquivo do passo, ou a pasta do conector, deste nó. "" quando ele não tem código."""
    try:
        one = next((one for one in json.loads(files[DESIGN])["nodes"] if one.get("id") == node), {})
    except (KeyError, ValueError, TypeError, AttributeError):
        return ""
    if one.get("code"):
        return f"{OURS}{one['code']}"
    if not one.get("connector"):
        return ""
    own = f"{OURS}connectors/{one['connector']}/"
    return own if any(file.startswith(own) for file in files) else f"{LIBRARY}{one['connector']}/"


def _file(file: str, old: bytes | None, new: bytes | None) -> Found:
    shown, path = name(file), PurePosixPath(name(file))
    sample = path.parts[0] == "connectors" and "samples" in path.parts
    if file == DESIGN:
        return Found(["pipeline.json is gone. Put it back."]) if new is None else _design(_json(old), _json(new))
    if path.parts[0] == "samples":
        return Found([f"{shown} changed. It is what tests the code, so a repair leaves it as it is."])
    if path.name == "requirements.txt":
        return Found([f"{shown} changed. New packages need a plan that the person approves, so a repair works with the ones already there."])
    if sample and uses.importable(file):
        return Found([f"{shown} is a program. Samples are only data."])
    if new is None:
        return Found() if sample else Found([f"{shown} is gone. A repair changes code, it does not take files out. Put it back."])
    if path.name == "connector.json" and old is not None:
        return _connector(shown, _json(old), _json(new))
    if sample or path.name in ("connector.json", "logo.svg", "logo.png"):
        return Found()
    if path.suffix != ".py" or path.parts[0] not in ("steps", "connectors"):
        return Found([f"{shown} does not belong in a repair. Change only the code that broke."])
    if values.disguised(new):
        return Found([f"{shown} is not written in UTF-8, so the person would not read what runs. Write it in UTF-8."])
    try:
        compile(new, "<repair>", "exec", dont_inherit=True)       # só lê: há erro que `ast.parse` não vê, como um `return` solto
    except (SyntaxError, ValueError, RecursionError) as error:
        return Found([f"{shown}, line {getattr(error, 'lineno', None) or 1}: this is not valid Python ({getattr(error, 'msg', error)})."])
    return Found()


def _design(old: Any, new: Any) -> Found:
    """O desenho é da pessoa: um conserto muda como uma fonte é lida, e mais nada."""
    if not isinstance(new, dict) or not isinstance(new.get("nodes"), list) or not all(isinstance(one, dict) for one in new["nodes"]):
        return Found(["pipeline.json is not valid JSON any more. Undo that change."])
    found = Found()
    for part in sorted(old.keys() | new.keys() - {"nodes", "layout", "about"}):
        if part not in ("nodes", "layout", "about") and old.get(part) != new.get(part):
            found.bad.append(f'pipeline.json: "{part}" changed. That is a decision of the person. Put it back and change only the code that broke.')
    if [one.get("id") for one in old["nodes"]] != [one.get("id") for one in new["nodes"]]:
        found.bad.append("pipeline.json: the parts of the pipeline are not the same. A repair does not add, take out or move a part, or a check.")
        return found
    for before, after in zip(old["nodes"], new["nodes"]):
        id, free = before["id"], _SOURCE if before.get("kind") == "source" else _NODE
        for part in sorted(before.keys() | after.keys()):
            if part in free or before.get(part) == after.get(part):
                continue
            if part == "rules" and _still(before.get(part) or [], after.get(part) or []):
                found.waits.append(f"it adds a check to {id}")
                continue
            what = {"rules": "a check was taken out or changed", "key": '"key" changed', "when": '"when" changed'}.get(part, f'"{part}" changed')
            found.bad.append(f"pipeline.json: {what} in {id}. A repair makes the data right again, so everything around it stays the same. Put it back.")
        for table in (before.get("add") or {}).keys() | (after.get("add") or {}).keys():
            found += _columns(f"pipeline.json: {id}", table, (before.get("add") or {}).get(table) or {}, (after.get("add") or {}).get(table) or {})
        if before.get("config") != after.get("config"):
            found.waits.append(f"it changes the settings of {id}")
        found += _said(id, before, after)
    return found


def _said(what: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> Found:
    """O que a pessoa lê na tela não muda sem ela ler."""
    return Found([], [f"it changes what the screens say about {what}"] if any(old.get(part) != new.get(part) for part in _SAID) else [])


def _still(old: list[Any], new: list[Any]) -> bool:
    """Todas as regras de antes continuam iguais. Uma a mais só aperta, e segura linhas: a pessoa lê."""
    return all(one in new for one in old)


def _connector(shown: str, old: Any, new: Any) -> Found:
    if not isinstance(new, dict):
        return Found([f"{shown} is not valid JSON any more. Undo that change."])
    found = Found()
    for part in sorted(old.keys() | new.keys()):
        if part not in _CONNECTOR and old.get(part) != new.get(part):
            found.bad.append(f'{shown}: "{part}" changed. A repair keeps it as it is. Put it back.')
    given, giving = old.get("gives") or {}, new.get("gives") or {}
    if not isinstance(giving, dict) or not all(isinstance(one, dict) and isinstance(one.get("fields") or {}, dict) for one in giving.values()):
        return Found([f'{shown}: "gives" is not valid any more. Undo that change.'])
    for table in sorted(given.keys() | giving.keys()):
        if table not in giving:
            found.bad.append(f"{shown}: the table {table} is gone. The rest of the pipeline reads it. Put it back.")
            continue
        before, after = given.get(table, {}), giving[table]
        for part in sorted((before.keys() | after.keys()) - {"fields", "title", "about"}):
            if table in given and before.get(part) != after.get(part):
                found.bad.append(f'{shown}: "{part}" of {table} changed. It says which row is which, so it stays the same. Put it back.')
        found += _columns(shown, table, before.get("fields") or {}, after.get("fields") or {})
    more = sorted(set(new.get("hosts") or ()) - set(old.get("hosts") or ()))
    if more:
        found.waits.append(f"it talks to a new address: {_some(more)}")
    found += _said(shown.removesuffix("/connector.json"), old, new)
    return found


def _columns(shown: str, table: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> Found:
    """As colunas que o resto do pipeline lê continuam lá, do mesmo tipo e com as mesmas exigências. De onde cada uma vem pode mudar."""
    found = Found()
    for column, before in old.items():
        after = new.get(column)
        if not isinstance(after, dict):
            found.bad.append(f"{shown}: the column {column} of {table} is gone. The rest of the pipeline reads it. Put it back, and change where it comes "
                             f"from.")
            continue
        for part in _KEPT_COLUMN:
            if before.get(part) != after.get(part):
                found.bad.append(f'{shown}: "{part}" of {table}.{column} changed. Change only how it is read, like "from".')
    for column in new.keys() - old.keys():
        if isinstance(new[column], dict) and (new[column].get("needed") or new[column].get("default") is not None):
            found.bad.append(f'{shown}: the new column {table}.{column} cannot have "needed" or "default" in a repair: it would hold rows, or fill them, '
                             f'without the person knowing.')
    return found


def _written(old: Files, new: Files, strict: bool) -> Found:
    """O Python do conserto inteiro contra o de antes, somado: mudar uma linha de arquivo não a esconde."""
    before = _Code(old)
    after = _Code(new, before.names)
    found = Found()
    for text, where in after.more(before, "swallows"):
        found.bad.append(f"{where}: this catches the error and goes on without the data ({text}). Read what changed instead, or let it stop.")
    for text, where in after.more(before, "leaves"):
        found.bad.append(f"{where}: {text} is not allowed in a repair: it starts other programs, goes around Racky or hides what runs. "
                         "Use only ctx, racky.clean and what the code already uses.")
    for text, where in after.more(before, "never"):
        found.bad.append(f"{where}: this never stops anything ({text}). A check that is never true is a check taken out. Put it back.")
    for text, where in after.more(before, "reads"):
        found.bad.append(f"{where}: {text} reads a file. A repair gets its data from the app, never from a copy.")
    if gone := before.more(after, "raises"):
        if len(gone) > len(after.more(before, "raises")):
            found.bad.append(f"{gone[0][1]}: this line stopped on wrong data, and the repair took it out ({gone[0][0]}). Put it back.")
        else:
            found.waits.append("it changes a line that stops on wrong data")
    if after.more(before, "guards"):
        for text, where in before.more(after, "guards"):
            found.waits.append(f"it changes when it stops on wrong data: before, {text}")
    for text, where in after.more(before, "idle"):
        found.waits.append(f"it leaves a line that never runs any more: {text}")
    for text, where in after.more(before, "fills"):
        found.waits.append(f"it fills in {text} when the app sends nothing")
    for text, where in after.more(before, "skips"):
        found.waits.append(f"it leaves something out when {text}")
    for text, where in after.more(before, "asks"):
        found.waits.append(f"it {text}")
    for text, where in after.more(before, "places"):
        found.waits.append(f"it asks at another address: {text[:100]}")
    known = {where for group in ("leaves", "reads") for _, where in after.more(before, group)}
    for text, where in uses.outside(old, new, all=strict):
        if strict:
            found.bad.append(f"{where}: {text} is not something a repair can use here, even if the code already had it. Use ctx, racky.clean, plain values and what "
                             "the code already does.")
        elif where not in known:
            found.waits.append(f"it uses something that Racky does not know: {text}")
    return found


class _Code:
    """O que há em todo o Python de um pacote: em cada grupo, um texto e onde ele está. Os textos não levam a linha: mudar de lugar não é novidade."""

    def __init__(self, files: Files, known: set[str] | None = None):
        """`known`: as funções que já existiam. Uma nova que ninguém chama não vale como o lugar para onde um erro foi levado."""
        self._found: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
        trees = dict(_trees(files))
        self.names = {node.name for tree in trees.values() for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        said = {word for tree in trees.values() for node in ast.walk(tree) for word in _mentions(node)}
        for file, tree in trees.items():
            idle = {id(one) for node in ast.walk(tree) if known is not None and isinstance(node, ast.FunctionDef) and node.name not in known | said
                    for one in ast.walk(node)}
            called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call) and not node.args}   # `row.values()` não é `ctx.values`
            asked = _requests(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "values" and id(node) in called or id(node) in asked:
                    continue
                for group, text in _notable(node):
                    if id(node) in idle and group in ("raises", "guards"):
                        continue
                    self._found[group].append((text, f"{name(file)}, line {getattr(node, 'lineno', 1)}"))

    def more(self, other: _Code, group: str) -> list[tuple[str, str]]:
        """O que este tem a mais."""
        left, extra = collections.Counter(text for text, _ in other._found[group]), []
        for text, where in self._found[group]:
            if left[text]:
                left[text] -= 1
            else:
                extra.append((text, where))
        return extra


def _trees(files: Files) -> Iterator[tuple[str, ast.AST]]:
    """O Python que é do pipeline ou de um conector do Racky, sem os pacotes de fora."""
    for file in sorted(files):
        if file.endswith(".py") and file.startswith((OURS, LIBRARY)) and not file.startswith(READY):
            with contextlib.suppress(SyntaxError, ValueError, RecursionError):
                yield file, ast.parse(files[file])


def _mentions(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        yield from (one.name for one in node.names)


def _requests(tree: ast.AST) -> set[int]:
    """Os dicionários e as atribuições que montam um pedido."""
    given = [one.value for node in ast.walk(tree) if isinstance(node, ast.Call) for one in node.keywords if one.arg in _REQUEST]
    names = {one.id for one in given if isinstance(one, ast.Name)}
    found = {id(one) for one in given if isinstance(one, ast.Dict)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(inner := one.value if isinstance(one, ast.Subscript) else one, ast.Name) and inner.id in names
                                                for one in node.targets):
            found |= {id(node), id(node.value)} if isinstance(node.value, ast.Dict) else {id(node)}
    return found


def _notable(node: ast.AST) -> Iterator[tuple[str, str]]:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        root = "." * node.level + (node.module or "") if isinstance(node, ast.ImportFrom) else ""
        names = [f"{root}.{one.name}".strip(".") if root else one.name for one in node.names]
        yield from (("leaves", one) for one in names if _leaves(one))
    elif isinstance(node, ast.ExceptHandler) and _swallows(node):
        yield "swallows", ast.unparse(node).partition("\n")[0]
    elif isinstance(node, ast.Raise):
        yield "raises", ast.unparse(node)[:160]
    elif isinstance(node, ast.Assert):
        yield "raises", ast.unparse(node)[:160]
    elif isinstance(node, ast.Attribute):
        if node.attr in _DEEP or _through(node):
            yield "leaves", ast.unparse(node)[-80:]
        elif node.attr in _READS:
            yield "reads", ast.unparse(node)[:80]
        elif node.attr in _SPELLS:
            yield "asks", f"writes a text that cannot be read in the code, with {node.attr}"
        elif node.attr == "suppress":
            yield "swallows", ast.unparse(node)[:80]
        elif node.attr.startswith("__"):
            yield "asks", f"reaches inside Python with {node.attr}"
        elif node.attr.startswith("_") and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
            yield "asks", f"reaches inside Racky with {node.attr}"      # `ctx._headers` tem a chave da pessoa
        elif node.attr in _ASKS or isinstance(node.value, ast.Name) and node.value.id == "time":
            yield "asks", _ASKS.get(node.attr, "uses the clock")
    elif isinstance(node, ast.Name):
        if node.id in _RUNS:
            yield "leaves", node.id
        elif node.id in _SPELLS:
            yield "asks", f"writes a text that cannot be read in the code, with {node.id}"
        elif node.id in _READS:
            yield "reads", node.id
        elif node.id == "suppress":
            yield "swallows", node.id
        elif node.id in _HIDES or node.id.startswith("__") and node.id != "__name__":
            yield "asks", f"reaches inside Python with {node.id}"
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _PLACE.search(node.value) and not _KIND.fullmatch(node.value):
            yield "places", node.value
        if _INSIDE.search(node.value):
            yield "asks", f"reaches inside Racky with {node.value[:80]}"
    elif isinstance(node, ast.If):
        if any(isinstance(one, ast.Continue) or isinstance(one, ast.Return) and _nothing(one.value) for one in (*node.body, *node.orelse)):
            yield "skips", ast.unparse(node.test)[:80]
        if any(isinstance(one, ast.Raise) for one in node.body):
            yield ("never", ast.unparse(node.test)[:80]) if _false(node.test) else ("guards", _shape(node.test))
        yield from (("fills", ast.unparse(one.value)[:60]) for one in (*node.body, *node.orelse)
                    if isinstance(one, ast.Assign) and isinstance(one.targets[0], ast.Name) and _filler(one.value))
    elif isinstance(node, ast.comprehension):
        yield from (("skips", ast.unparse(one)[:80]) for one in node.ifs)
    elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Subscript) and _filler(node.value):
        yield "fills", ast.unparse(node.value)[:60]
    elif isinstance(node, ast.Dict) and not all(isinstance(one, ast.Constant) for one in node.values):    # só com constantes é uma lista de palavras
        yield from (("fills", ast.unparse(value)[:60]) for key, value in zip(node.keys, node.values) if _filler(value)
                    and not (isinstance(key, ast.Constant) and str(key.value).startswith("_")))
    elif isinstance(node, (ast.Return, ast.For)):      # `return rows[:5]`, `for row in rows[1:]`
        given_ = node.value if isinstance(node, ast.Return) else node.iter
        if isinstance(given_, ast.Subscript) and isinstance(given_.slice, ast.Slice):
            yield "skips", f"it is not in {ast.unparse(given_)[:80]}"
        if isinstance(node, ast.For) and not isinstance(node.iter, ast.Call):   # sair de `range` é como se para na última página
            yield from (("skips", f"it stops early: {ast.unparse(one.test)[:80]}") for one in node.body
                        if isinstance(one, ast.If) and any(isinstance(last, ast.Break) for last in one.body))
    for block in (getattr(node, name_, None) for name_ in ("body", "orelse", "finalbody")):
        ends = next((at for at, one in enumerate(block) if isinstance(one, (ast.Return, ast.Raise, ast.Continue, ast.Break))), None) if isinstance(block, list) else None
        if ends is not None and ends + 1 < len(block):
            yield "idle", ast.unparse(block[ends + 1]).partition("\n")[0][:80]
    if isinstance(node, ast.Call):
        name_ = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
        given = [*(node.args[1:2] if name_ in ("get", "pop", "setdefault", "next") else ()), *(one.value for one in node.keywords if one.arg == "default")]
        yield from (("fills", ast.unparse(one)[:60]) for one in given if _filler(one))
        if name_ in ("decode", "encode") and (codec := next(iter([*node.args[:1], *(one.value for one in node.keywords if one.arg == "encoding")]), None)):
            if isinstance(codec, ast.Constant) and isinstance(codec.value, str) and re.sub(r"[-_ ]", "", codec.value.lower()) not in _USUAL:
                yield "asks", f"writes a text that cannot be read in the code, with {name_}({ast.unparse(codec)[:40]})"
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and _filler(node.values[-1]):
        yield "fills", ast.unparse(node.values[-1])[:60]
    if isinstance(node, ast.IfExp):
        sides = [side for side in (node.body, node.orelse) if _filler(side)]
        if len(sides) == 1:   # com dois valores prontos o código escolhe, não preenche
            yield "fills", ast.unparse(sides[0])[:60]


def _filler(node: ast.AST) -> bool:
    """Um valor pronto, que apareceria na tabela como se o app o tivesse mandado."""
    if isinstance(node, ast.UnaryOp):
        return _filler(node.operand)
    if isinstance(node, ast.Call):                         # Decimal("10")
        return isinstance(node.func, ast.Name) and len(node.args) == 1 and _filler(node.args[0])
    return isinstance(node, ast.Constant) and node.value is not False and node.value not in (None, "")


def _leaves(name_: str) -> bool:
    if name_.partition(".")[0] == "racky":
        return not any(name_ == one or name_.startswith(f"{one}.") for one in _MINE)
    return any(name_ == one or name_.startswith(f"{one}.") for one in _OUT)


def _through(node: ast.Attribute) -> bool:
    """`clean.os`, `racky.http`: um módulo que o Racky abriu para ele mesmo, alcançado por dentro de um que o código pode usar."""
    return isinstance(node.value, ast.Name) and node.value.id in _SHARED and (node.attr in _OUT or node.attr in ("http", "urllib", "select", "engine", "places", "control"))


def _shape(test: ast.expr) -> str:
    """A condição sem as palavras que ela procura: o site trocou uma, e o conserto honesto troca junto. Uma conta ou um `and` a mais continua novidade."""
    copy = ast.parse(ast.unparse(test), mode="eval")
    for one in ast.walk(copy):
        if isinstance(one, ast.Constant) and isinstance(one.value, str) and one.value:
            one.value = "…"
    return ast.unparse(copy)[:80]


def _false(test: ast.AST) -> bool:
    """Uma condição que nunca é verdade, por estar escrita assim."""
    if isinstance(test, ast.BoolOp):
        return (any if isinstance(test.op, ast.And) else all)(_false(one) for one in test.values)
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return isinstance(test.operand, ast.Constant) and bool(test.operand.value)
    return isinstance(test, ast.Constant) and not test.value


def _nothing(node: ast.AST | None) -> bool:
    return node is None or isinstance(node, ast.Constant) and node.value is None or isinstance(node, (ast.List, ast.Tuple)) and not node.elts


def _swallows(handler: ast.ExceptHandler) -> bool:
    """Pega o erro e segue sem o dado: não lança de novo e não tenta ler de outro jeito."""
    inside = [node for statement in handler.body for node in ast.walk(statement)]
    if any(isinstance(node, ast.Raise) for node in inside):
        return False
    if any(isinstance(node, (ast.Continue, ast.Break, ast.Pass)) or isinstance(node, ast.Return) and _nothing(node.value) for node in inside):
        return True
    kinds = {node.id for node in ast.walk(handler.type) if isinstance(node, ast.Name)} if handler.type else {"Exception"}
    if kinds & {"Exception", "BaseException"}:
        return True
    said = {id(node) for statement in handler.body if isinstance(statement, ast.Expr) for node in _told(statement.value)}
    return not any(isinstance(node, (ast.Call, ast.Subscript)) and id(node) not in said for node in inside)


def _told(node: ast.AST) -> Iterator[ast.AST]:
    """O que só conta ou anota: chamar por chamar não traz o dado de outro jeito."""
    if isinstance(node, ast.Call):
        name_ = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
        yield from ast.walk(node) if name_ in ("log", "print") else (node,)


# O que saiu ----------------------------------------------------------------------------------------------------------------------------------
def memory(old: Files, new: Files, rows: Rows, key: Sequence[str]) -> Found:
    """As linhas da última vez escritas dentro do código: a tabela fica certa hoje e parada para sempre."""
    words = collections.Counter(_constants(new)) - collections.Counter(_constants(old))
    whole = "\n".join(words)
    keys = {str(values.plain(row.get(column))) for row in rows for column in key if row.get(column) is not None}
    known = sorted(one for one in keys if one in words or len(one) >= 5 and one in whole)
    if known and len(known) >= min(3, len(keys)):
        return Found([f"The code has rows of the last run written in it, like {_some(known)}. Read them from the app each time."])
    return Found()


def _constants(files: Files) -> Iterator[str]:
    for _, tree in _trees(files):
        yield from (str(node.value) for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float)))


def _new_words(new: Files, old: Files) -> set[str]:
    """O que o conserto escreveu no código e não estava lá."""
    return {*(collections.Counter(_constants(new)) - collections.Counter(_constants(old)))}


def reading(good: Rows, now: Rows, key: Sequence[str], *, earlier: Rows = (), heard: str | None = None, whole: bool = True) -> Found:
    """O que uma fonte traz com o código novo contra o que trazia na última vez boa.

    `earlier`: a vez boa antes daquela, para saber o que costuma mudar sozinho. `heard`: tudo que o app respondeu agora, quando se sabe tudo.
    `whole`: a leitura chegou ao fim.
    """
    found = Found()
    if not now:
        return Found([f"No row came. {f'The last good run had {len(good)}. ' if good else ''}Find where the rows are in the answer of now."])
    was, here, before = _by(good, key), _by(now, key), _by(earlier, key)
    named = [row for row in now if all(_has(row, column) for column in key)]   # sem um pedaço da chave a linha não repete nenhuma: ela não tem nome
    if (own := len(_by(named, key))) < len(named) * (1 - CUT):
        found.bad.append(f"{len(named) - own} of {len(now)} rows repeat the same {', '.join(key)}. Each row needs its own.")
    lost, common = [one for one in was if one not in here], [one for one in was if one in here]
    usual = sum(one not in was for one in before) / len(before) if before else 0
    if was and len(lost) > max(CUT, usual) * len(was):
        said = f"{len(lost)} of the {len(was)} rows of the last good run did not come, like {_some(map(' '.join, lost))}"
        if whole and heard is not None and not any(_heard(one, heard) for one in lost):
            found.waits.append(f"{said}. The app does not list them any more")
        elif whole or not common:
            found.bad.append(f"{said}. A repair keeps at least 90% of them.")
        else:
            found.waits.append(f"only the first {len(now)} rows were read, so {len(lost)} rows of the last good run were not compared")
    elif whole and heard is not None and (still := [one for one in lost if _heard(one, heard)]):
        found.waits.append(f"{len(still)} of the {len(was)} rows of the last good run did not come, like {_some(map(' '.join, still))}, "
                           "and the app still has them")
    if not was:
        found.waits.append("there is no last good run to compare with")
    pairs = [(was[one], here[one]) for one in common]
    usually = [(before[one], was[one]) for one in was if one in before]
    for column in _names(good):
        found += _column(column, key, good, now, pairs, usually)
    return found


def _column(column: str, key: Sequence[str], good: Rows, now: Rows, pairs: list[tuple[Any, Any]], usually: list[tuple[Any, Any]]) -> Found:
    old, new = ([row for row, _ in pairs], [row for _, row in pairs]) if pairs else (good, now)
    full, left = sum(_has(row, column) for row in old), sum(_has(row, column) for row in new)
    if full and left < full * len(new) / len(old) * (1 - CUT):
        return Found([f"{column} is empty in {len(new) - left} of {len(new)} rows. It was in {full} of {len(old)} in the last good run."])
    both = [(_plain(a[column]), _plain(b[column])) for a, b in pairs if _has(a, column) and _has(b, column)]
    changed = [(a, b) for a, b in both if a != b]
    if column not in key and changed and len(changed) > MOST * len(both) and not _moves(column, pairs, usually):
        said = (f"{column} is not the same as in the last good run in {len(changed)} of {len(both)} rows, like {_short(changed[0][0])} that is now "
                f"{_short(changed[0][1])}")
        if len(both) < SEEN:
            return Found([], [said])
        return Found([f"{said}. The rest of the pipeline expects the same words and the same units."])
    different, same = {_plain(row[column]) for row in good if _has(row, column)}, {_plain(row[column]) for row in now if _has(row, column)}
    if len(different) >= SEEN and len(same) == 1 and len(now) >= 5:
        return Found([f"{column} is {_short(next(iter(same)))} in every row, and it was different from row to row. Read it from the answer of each one."])
    known = [(a, b) for a, b in usually if _has(a, column) and _has(b, column)]
    usual = sum(_plain(a[column]) != _plain(b[column]) for a, b in known) / len(known) if known else 0
    if column not in key and len(changed) > max(CUT, usual) * len(both) and not _moves(column, pairs, usually):
        return Found([], [f"{column} is not the same as in the last good run in {len(changed)} of {len(both)} rows, like {_short(changed[0][0])} that is now "
                          f"{_short(changed[0][1])}"])
    if full == len(old) and left < len(new):
        return Found([], [f"{column} is empty in {len(new) - left} of {len(new)} rows. It was in every one in the last good run"])
    return Found()


def _moves(column: str, pairs: list[tuple[Any, Any]], usually: list[tuple[Any, Any]]) -> bool:
    """Esta coluna já mudava na maioria das linhas de uma vez para outra (um preço por dia), ou é uma hora que só andou para a frente."""
    known = [(a, b) for a, b in usually if _has(a, column) and _has(b, column)]
    if known and sum(_plain(a[column]) != _plain(b[column]) for a, b in known) > MOST * len(known):
        return True
    times = [(a[column], b[column]) for a, b in pairs if _has(a, column) and _has(b, column)]
    return all(isinstance(a, dt.datetime) and isinstance(b, dt.datetime) and a <= b for a, b in times)


def columns(good: Rows, now: Rows, key: Sequence[str], *, earlier: Rows = ()) -> Found:
    """O mesmo de `reading` quando só se tem um pedaço do que o app diz agora: que linhas faltam não se sabe, mas as que vieram têm de ser como as de antes."""
    if not good or not now:
        return Found([], ["there is no last good run to compare with" if now else "no row of it came in what the app answered now"] if good or now else [])
    was, here, before = _by(good, key), _by(now, key), _by(earlier, key)
    pairs, usually = [(was[one], here[one]) for one in was if one in here], [(before[one], was[one]) for one in was if one in before]
    found = Found()
    for column in _names(good):
        full, came = sum(_has(row, column) for row in good), sum(_has(row, column) for row in now)
        if pairs:
            found += _column(column, key, good, now, pairs, usually)
        elif full == len(good) and came < len(now) * (1 - CUT):
            found.bad.append(f"{column} is empty in {len(now) - came} of {len(now)} rows. It was in every one in the last good run.")
        elif full and not came:            # o pedido mais novo ainda não tem data de envio
            found.waits.append(f"{column} is empty in every row that came now")
        elif new := _other_words(column, good, now):
            found.waits.append(f"{column} has words it did not have before, like {_some(new)}")
    if not pairs:
        found.waits.append("none of the rows of the last good run came again, so they were not compared")
    return found


def _other_words(column: str, good: Rows, now: Rows) -> list[str]:
    """As palavras novas de uma coluna que só tinha algumas, como um estado."""
    was, here = ([row[column] for row in rows if _has(row, column)] for rows in (good, now))
    few = len(was) >= 5 and len({_plain(one) for one in was}) <= len(was) / 3 and all(isinstance(one, str) and one.replace(" ", "").isalpha() for one in was)
    return sorted({_plain(one) for one in here} - {_plain(one) for one in was}) if few else []


def invented(old: Files, new: Files, rows: Rows, good: Rows, answers: str) -> Found:
    """Um valor escrito no código do conserto, que o app não disse e que não estava em linha boa nenhuma."""
    written, text, found = _new_words(new, old), answers.casefold(), Found()
    for column in _names(rows) if written else ():
        values_ = [row[column] for row in rows if _has(row, column) and not isinstance(row[column], bool)]
        known = {_plain(row[column]) for row in good if _has(row, column)}
        made = [one for one in values_ if (word := _plain(one)) in written and word not in known and word.casefold() not in text]
        if not made:
            continue
        said = f"{column} is {_short(_plain(made[0]))} in {len(made)} of {len(rows)} rows, which is written in the code and not in what the app sent"
        many = len(made) > (MOST if isinstance(made[0], str) else CUT) * len(values_)     # traduzir uma palavra que quase não vem ainda é honesto
        found += Found([f"{said}. Read it from the answer."]) if many else Found([], [said])
    return found


def told(rows: Rows, answers: str) -> Found:
    """Linhas em que nada do que está escrito apareceu nas respostas do app. `answers`: as que trouxeram estas linhas."""
    text = answers.casefold()
    made = [row for row in rows if (words := [_plain(value) for name, value in row.items() if name[0] != "_" and _tells(value)])
            and not any(one.casefold() in text for one in words)]
    if made and len(made) > CUT * len(rows):
        return Found([f"{len(made)} of {len(rows)} rows have nothing that the app answered, like {_short(json.dumps(_flat(made[0]), ensure_ascii=False))}. "
                      f"Read every row from the answer."])
    return Found()


def step(old: Rows, new: Rows, what: str) -> Found:
    """As mesmas linhas boas no código velho e no novo: nenhuma muda. Uma coluna a mais não é mudança."""
    known = set(_names(old))
    was = collections.Counter(_text(row, known) for row in old)
    here = collections.Counter(_text(row, known) for row in new)
    gone, more = list((was - here).elements()), list((here - was).elements())
    if not gone and not more:
        return Found()
    if gone and more:
        return Found([f"In {what}, {len(gone)} of {len(old)} rows that were right are different now, like {_short(gone[0], 300)} that is now "
                      f"{_short(more[0], 300)}. "
                      "Rows that were right must stay exactly the same."])
    if more:
        return Found([f"{what} has {len(more)} rows it did not have before from the same data, like {_short(more[0], 300)}."])
    said = f"{len(gone)} of {len(old)} rows that were right are not in {what} any more, like {_short(gone[0], 300)}"
    return Found([f"{said}. A repair does not drop rows."]) if len(gone) > CUT * len(old) else Found([], [said])


def held(waited: Rows, came: Rows, good: Rows, share: float, new: Files, old: Files, what: str) -> Found:
    """O que estava esperando, com o código novo: sai inteiro, e com o que veio do app. `share`: quantas linhas saem de cada uma que entra, nas boas."""
    due = len(waited) * min(1.0, share) * (1 - CUT)
    if waited and len(came) < max(1.0, due):
        return Found([f"{len(waited)} rows were waiting for this, and only {len(came)} came out of {what}. A repair makes the rows right, it does not skip "
                      f"them. "
                      f"The first one: {_short(json.dumps(_flat(waited[0]), ensure_ascii=False), 400)}"])
    found = Found()
    if (missing := int(len(waited) * min(1.0, share)) - len(came)) > 0:
        found.waits.append(f"{missing} of the {len(waited)} rows that were waiting did not come out of {what}")
    written = _new_words(new, old)
    for column in _names([*good, *came]):
        known = {_plain(row[column]) for row in good if _has(row, column)}
        values_ = {_plain(row[column]) for row in came if _has(row, column)}
        full = sum(_has(row, column) for row in good)
        if good and came and full > (1 - CUT) * len(good) and not values_:
            found.bad.append(f"{column} is empty in every row that was waiting, and the rows that were right have it. Read it from where it is now.")
        asked = {_plain(row[column]) for row in waited if _has(row, column)}
        if len(asked) >= SEEN and len(values_) == 1:
            found.bad.append(f"{column} had {len(asked)} different values in what was waiting, and is {_short(next(iter(values_)))} in every row now. "
                             "Read each one.")
        made = [one for one in values_ if one in written and one not in known]
        if known and made:
            found.bad.append(f"{column} is {_short(made[0])}, which is written in the code and is in no good row. Read it from what the app sent.")
    return found


# Contas pequenas -----------------------------------------------------------------------------------------------------------------------------
def _json(data: bytes | None) -> Any:
    try:
        return json.loads(data or b"")
    except (ValueError, RecursionError):
        return None


def _by(rows: Iterable[Mapping[str, Any]], key: Sequence[str]) -> dict[tuple[str, ...], Mapping[str, Any]]:
    """{chave: a última linha com ela}. Sem chave, a linha inteira é a chave."""
    return {tuple(_plain(row.get(column)) for column in key) if key else (_text(row, set(_names([row]))),): row for row in rows}


def _names(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    return list(dict.fromkeys(name for row in rows for name in row if name[0] != "_"))


def _has(row: Mapping[str, Any], column: str) -> bool:
    return row.get(column) not in (None, "", [], {})


def _plain(value: Any) -> str:
    plain = values.plain(value)
    return plain if isinstance(plain, str) else json.dumps(plain, sort_keys=True, ensure_ascii=False)


def _flat(row: Mapping[str, Any]) -> dict[str, Any]:
    return {name: values.plain(value) for name, value in row.items() if name[0] != "_"}


def _text(row: Mapping[str, Any], names: set[str]) -> str:
    return json.dumps({name: _plain(row[name]) for name in sorted(names) if row.get(name) is not None}, ensure_ascii=False)


def _tells(value: Any) -> bool:
    """Um valor que dá para procurar na resposta: um código ou um texto. Uma data ou um valor em dinheiro foi reescrito no caminho."""
    return isinstance(value, str) and len(value) >= 2 or isinstance(value, int) and not isinstance(value, bool) and value > 9


def _heard(key: tuple[str, ...], heard: str) -> bool:
    return any(len(part) >= 2 and part.casefold() in heard.casefold() for part in key)


def _some(names: Iterable[str]) -> str:
    some = list(names)
    return ", ".join(_short(one) for one in some[:SHOWN]) + (f" and {len(some) - SHOWN} more" if len(some) > SHOWN else "")


def _short(text: str, most: int = 80) -> str:
    return text if len(text) <= most else f"{text[:most]}..."
