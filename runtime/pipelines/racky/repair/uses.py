"""O que o código de um conserto pode usar: uma lista curta do que não faz mal nenhum, ou o mesmo caminho que o código que roda já usa. O resto fica de fora.

Uma lista do que é proibido perde para o primeiro nome que ninguém lembrou: `re.enum.bltns.eval` é o `eval` sem dizer `eval`. Aqui é o contrário, e vale
para tudo por onde o Python chega a um objeto: nome solto, atributo, `case X(campo=...)`, `import`, `"{0.campo}".format(...)`. As contas:
  módulo    `re.sub` está em `MODULES`; um módulo dentro de outro nunca está, e um módulo não é um valor que se guarda em outro nome
  atributo  `x.strip` está em `NAMES`, que não leva a nada perigoso seja qual for o `x` que o código alcança (é o que `tests/test_repair_uses.py` confere)
  da casa   o que uma classe do próprio pipeline cria (`self.cells`), se nenhum objeto do Racky ou do Python tem um atributo com esse nome
  herdado   o caminho inteiro desde o `import` ou a variável (`soup.select`), igual ao que já roda na mesma parte
Nome que entrega qualquer objeto (`getattr`, `eval`, `open`, `os`...) não é herdado: a mesma linha com outro argumento já é outra coisa.
Só lê: `ast` e `compile` não rodam nada.
"""

from __future__ import annotations

import ast
import builtins
import collections
import contextlib
import dis
import functools
import importlib
import re
import string
import sys
import types
from collections.abc import Callable, Iterator, Mapping
from importlib.machinery import all_suffixes
from pathlib import PurePosixPath

Files = Mapping[str, bytes]
OURS, LIBRARY, READY = "pipeline/", "racky/library/", "pipeline/packages/"

# As funções que recebem e devolvem valores. Nenhuma abre arquivo, fala com a rede, acha um módulo pelo nome nem roda um texto
MODULES: dict[str, frozenset[str]] = {name: frozenset(words.split()) for name, words in {
    "__future__": "annotations",
    "base64": "b64decode b64encode urlsafe_b64decode urlsafe_b64encode",
    "bisect": "bisect bisect_left bisect_right insort",
    "calendar": "monthrange timegm",
    "collections": "Counter OrderedDict defaultdict deque namedtuple",
    "collections.abc": "Callable Iterable Iterator Mapping Sequence",
    "contextlib": "closing contextmanager suppress",
    "csv": "DictReader QUOTE_NONE reader",
    "datetime": "UTC date datetime time timedelta timezone tzinfo",
    "decimal": "Decimal InvalidOperation ROUND_CEILING ROUND_DOWN ROUND_FLOOR ROUND_HALF_DOWN ROUND_HALF_EVEN ROUND_HALF_UP ROUND_UP",
    "email.utils": "parseaddr parsedate_to_datetime",
    "functools": "partial reduce",
    "gzip": "decompress",
    "hashlib": "blake2b md5 sha1 sha256 sha512",
    "html": "escape unescape",
    "html.parser": "HTMLParser",
    "io": "BytesIO StringIO",
    "itertools": "accumulate chain count dropwhile groupby islice pairwise product repeat takewhile zip_longest",
    "json": "JSONDecodeError dumps loads",
    "math": "ceil floor inf isclose isfinite isinf isnan trunc",
    "os.path": "basename splitext",
    "re": "A ASCII DOTALL I IGNORECASE M MULTILINE S U UNICODE VERBOSE X compile error escape findall finditer fullmatch match search split sub subn",
    "statistics": "mean median",
    "string": "ascii_letters ascii_lowercase ascii_uppercase digits punctuation whitespace",
    "textwrap": "dedent",
    "time": "gmtime mktime monotonic sleep strftime strptime time",
    "typing": "Any Callable Iterable Iterator Mapping NamedTuple Sequence",
    "unicodedata": "category combining normalize",
    "urllib.parse": "parse_qs parse_qsl quote quote_plus unquote unquote_plus urldefrag urlencode urljoin urlparse urlsplit urlunparse urlunsplit",
    "xml.etree.ElementTree": "ParseError fromstring",
    "zlib": "compress decompress error",
    "zoneinfo": "ZoneInfo ZoneInfoNotFoundError",
    "racky.clean": "Unclear Unreadable boolean country currency date document email filled id integer item json latest money name number percent phone pick "
                   "show text time url value",
    "racky.connect.sheets": "MAX_OPEN MAX_PARTS MAX_ROWS Unreadable read",
    "racky.http": "HTTPError RETRY Unreachable retry_after",
    "racky.values": "MARKS decode dumps encode plain rich",
}.items()}
# Os do Python que só são herdados: recebem e devolvem valores, mas não são o de sempre num conserto. `os`, `sys`, `io.open`... nem assim
KNOWN = frozenset("binascii codecs colorsys copy dataclasses difflib email enum fnmatch fractions heapq hmac ipaddress mimetypes numbers quopri random secrets struct uuid "
                   "zipfile".split())
_OURS = ("racky.clean.", "racky.values.", "racky.http.Request.", "racky.connect.sheets.", "racky.connect.mcp.", "racky.connect.pg.", "racky.library.",
         "racky.places.aws.sign.")

# Atributos que não levam a nada perigoso, seja de texto, lista, data, resposta do app ou `ctx`
NAMES = frozenset((
    # texto e bytes
    "capitalize casefold center count decode encode endswith expandtabs find hex index isalnum isalpha isascii isdecimal isdigit islower isnumeric "
    "isprintable isspace istitle isupper join ljust lower lstrip maketrans partition removeprefix removesuffix replace rfind rindex rjust rpartition rsplit "
    "rstrip split splitlines startswith strip swapcase title translate upper zfill fromhex "
    # listas, dicionários e conjuntos
    "add append appendleft clear copy difference discard elements extend fromkeys from_iterable get insert intersection isdisjoint issubset issuperset items keys "
    "most_common pop popitem popleft remove reverse setdefault sort subtract symmetric_difference total union update values "
    # números e datas
    "adjusted as_integer_ratio as_tuple astimezone bit_length combine copy_abs copy_negate copy_sign ctime date day days exponent from_bytes fromisocalendar "
    "fromisoformat fromordinal fromtimestamp hour is_finite is_integer is_nan is_signed is_zero isocalendar isoformat isoweekday max microsecond microseconds min "
    "minute month normalize now quantize scaleb second seconds sign strftime strptime time timestamp timetuple to_bytes to_integral_value today toordinal total_seconds "
    "tzinfo tzname utc utcnow utcoffset utctimetuple week weekday year key "
    # expressões, endereços, HTML, CSV e XML
    "end findall finditer fullmatch group groupdict groups lastgroup lastindex match pattern search span start string sub subn "
    "fragment hostname netloc params path port query scheme "
    "feed get_starttag_text getpos unescape fieldnames line_num digest hexdigest "
    "attrib findtext iter itertext tag tail find_all find_next find_next_sibling find_parent get_text select select_one stripped_strings "
    "getvalue read readline readlines seek "
    # `ctx`, o que o app respondeu e o que ele avisou
    "again at attempt body config cursor deadline delete event head headers http hurry id json log patch post put reason request retry retry_after rows run "
    "sign_in since status stop table tables test text type url zone "
    "_asdict _replace __name__").split())
BUILTINS = frozenset((
    "abs all any ascii bin bool bytearray bytes callable chr classmethod dict divmod enumerate filter float format frozenset hash hex id int isinstance issubclass "
    "iter len list map max min next object oct ord pow print property range repr reversed round set slice sorted staticmethod str sum tuple zip "
    "ArithmeticError AssertionError AttributeError EOFError Exception FloatingPointError IndexError KeyError LookupError NotImplementedError OSError OverflowError "
    "RecursionError RuntimeError StopIteration TimeoutError TypeError UnicodeDecodeError UnicodeEncodeError UnicodeError ValueError ZeroDivisionError "
    "Ellipsis NotImplemented __name__").split())
_METHODS = frozenset("__init__ __iter__ __next__ __len__ __enter__ __exit__ __str__ __repr__ __contains__ __bool__ __slots__".split())   # de uma classe da casa
# As construções da linguagem que um conserto usa. `async`, `type X = ...` e as que o Python ainda vai inventar ficam de fora
_WRITTEN = frozenset((
    "Module Expression FunctionDef Lambda ClassDef arguments arg keyword alias Return Delete Assign AugAssign AnnAssign For While If With withitem Raise Try Assert "
    "Import ImportFrom Global Nonlocal Expr Pass Break Continue ExceptHandler BoolOp NamedExpr BinOp UnaryOp IfExp Dict Set ListComp SetComp DictComp GeneratorExp "
    "comprehension Yield YieldFrom Compare Call FormattedValue JoinedStr Constant Attribute Subscript Starred Name List Tuple Slice Load Store Del And Or Not "
    "Invert UAdd USub Add Sub Mult Div FloorDiv Mod Pow LShift RShift BitOr BitXor BitAnd MatMult Eq NotEq Lt LtE Gt GtE Is IsNot In NotIn "
    "Match match_case MatchValue MatchSingleton MatchSequence MatchMapping MatchClass MatchStar MatchAs MatchOr").split())
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_FIELD = re.compile(r"\w*")
_FRAMES = (types.FrameType, types.TracebackType, types.CodeType, types.GeneratorType, types.CoroutineType, types.AsyncGeneratorType, types.FunctionType,
           types.MethodType, types.BuiltinFunctionType, types.ModuleType, types.CellType, types.MappingProxyType, types.SimpleNamespace, type)


def outside(old: Files, new: Files, *, all: bool = True) -> list[tuple[str, str]]:   # noqa: A002
    """[(o que está fora da regra, "arquivo, linha n")], nas partes em que algum Python mudou. `all=False`: só o que o código de antes não tinha."""
    found = []
    for part in sorted({_part(file) for file in old.keys() | new.keys() if _python(file) and old.get(file) != new.get(file)}):
        before = _Part(old, part)
        after = _Part(new, part, before)
        left = collections.Counter() if all else collections.Counter(text for text, _ in _Part(old, part, before).outside())
        for text, where in after.outside():
            if left[text]:
                left[text] -= 1
            else:
                found.append((text, where))
        found += [(f"a file with the name of a part of Python, {PurePosixPath(file).name}", shown(file)) for file in sorted(new.keys() - old.keys())
                  if _python(file) and _part(file) == part and _hides(file, part)]
    return found


def importable(file: str) -> bool:
    """O Python abriria este arquivo como código, do jeito que ele se chama."""
    return file.endswith(tuple(all_suffixes()))


def shown(file: str) -> str:
    """Como quem conserta vê o arquivo na pasta `code/`."""
    return f"connectors/{file.removeprefix(LIBRARY)}" if file.startswith(LIBRARY) else file.removeprefix(OURS)


def _python(file: str) -> bool:
    return file.endswith(".py") and file.startswith((OURS, LIBRARY)) and not file.startswith(READY)


def _part(file: str) -> str:
    """O que se importa junto: a pasta de um conector, ou todos os passos."""
    parts = file.split("/")
    if file.startswith(LIBRARY) or file.startswith(f"{OURS}connectors/"):
        return "/".join(parts[:3]) + "/"
    return "/".join(parts[:2]) + "/" if len(parts) > 2 else OURS


def _hides(file: str, part: str) -> bool:
    """`hmac.py` na pasta do conector seria o `hmac` de quem o importasse depois, até do Racky."""
    first = file.removeprefix(part).split("/")[0].partition(".")[0]
    return first in sys.stdlib_module_names or first == "racky"


class _Part:
    """O Python de uma parte: o que cada arquivo usa e o que é da casa."""

    def __init__(self, files: Files, part: str, before: _Part | None = None):
        self.trees = {file: tree for file, data in sorted(files.items()) if _python(file) and _part(file) == part and (tree := _tree(data))}
        self._part_, self._sources, self._before = part, files, before
        self.names = {file: _Names(tree) for file, tree in self.trees.items()}
        self.own = {name for names in self.names.values() for name in names.own}
        self.classes = {node.name for tree in self.trees.values() for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
        self.paths = {path for file, tree in self.trees.items() for node in ast.walk(tree) for path in self._paths(file, node)}

    def _paths(self, file: str, node: ast.AST) -> Iterator[str]:
        if isinstance(node, ast.Attribute):
            path = self.names[file].path(node)
            yield path if isinstance(node.ctx, ast.Load) else f"{path}="
        elif isinstance(node, ast.Import):
            yield from (f"import {one.name}" for one in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield from (f"{'.' * node.level}{node.module or ''}.{one.name}" for one in node.names)
        elif isinstance(node, ast.Name) and node.id in self.names[file].modules:
            yield self.names[file].path(node)

    def outside(self) -> Iterator[tuple[str, str]]:
        for file, tree in self.trees.items():
            for text, line in sorted(dict.fromkeys(self._file(file, tree)), key=lambda one: one[1]):
                yield text, f"{shown(file)}, line {line}"

    def _file(self, file: str, tree: ast.Module) -> Iterator[tuple[str, int]]:
        names, parents = self.names[file], {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        fine = set[tuple[int, int]]()         # onde um nome proibido está escrito de um jeito que só lê um atributo já conferido
        for node in ast.walk(tree):
            line = getattr(node, "lineno", 1)
            if type(node).__name__ not in _WRITTEN:
                yield type(node).__name__, line
            yield from ((f"the name {one}", line) for one in _identifiers(node) if one.startswith("__") and one not in _METHODS | {"__name__", "__future__"})
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                yield from ((f"import {one}", line) for one in self._imports(file, node))
            elif isinstance(node, ast.Attribute):
                if not self._attribute(names, node, parents.get(id(node))):
                    yield ast.unparse(node)[-80:], line
            elif isinstance(node, ast.MatchClass):
                yield from ((f"{ast.unparse(node.cls)}({one}=...)", line) for one in node.kwd_attrs if not self._mine(one))
            elif isinstance(node, ast.ClassDef) and node.keywords and not (self._before and node.name in self._before.classes):
                yield f"class {node.name}({', '.join(one.arg or '**' for one in node.keywords)}=...)", line
            elif isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load) and not isinstance(parents.get(id(node)), ast.Attribute) and names.is_module(node, self._own):
                    yield f"{node.id} as a value", line
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if self._safe_call(names, node, parents.get(id(node))):
                    fine.add((node.func.lineno, node.func.col_offset))
        yield from self._loose(file, tree, fine)

    # Nomes soltos --------------------------------------------------------------------------------------------------------------------------
    def _loose(self, file: str, tree: ast.Module, fine: set[tuple[int, int]]) -> Iterator[tuple[str, int]]:
        """Os nomes que o Python procura fora da função: é ele quem diz quais, e uma variável chamada `open` em outro lugar não esconde o `open` daqui."""
        written = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        known = self.names[file].bound | self.names[file].modules.keys()
        try:
            waiting = [compile(tree, "<repair>", "exec", dont_inherit=True)]
        except (SyntaxError, ValueError, RecursionError):
            yield "code that is not valid", 1
            return
        while waiting:
            code = waiting.pop()
            waiting += [one for one in code.co_consts if isinstance(one, types.CodeType)]
            for step in dis.get_instructions(code):
                if step.opname.startswith("LOAD_") and ("NAME" in step.opname or "GLOBAL" in step.opname) and (name := step.argval) in written:
                    at = step.positions
                    here = (at.lineno, at.col_offset) if at else (1, 0)
                    if name not in BUILTINS and (name not in known or hasattr(builtins, name)) and here not in fine:
                        yield name, here[0] or 1

    def _safe_call(self, names: _Names, node: ast.Call, parent: ast.AST | None) -> bool:
        """`getattr(x, "campo")` com o nome escrito é `x.campo`. De `type(x)` só se lê o nome, ou se compara. `super()` só dentro da classe."""
        called, given = node.func.id if isinstance(node.func, ast.Name) else "", node.args
        if called in ("getattr", "hasattr") and len(given) in (2, 3) and not node.keywords:
            return isinstance(given[1], ast.Constant) and isinstance(given[1].value, str) and given[1].value.isidentifier() \
                and self._attribute(names, ast.copy_location(ast.Attribute(given[0], given[1].value, ast.Load()), node), None)
        if called == "type" and len(given) == 1 and not node.keywords:
            return isinstance(parent, ast.Compare) or isinstance(parent, ast.Attribute) and parent.attr == "__name__"
        return called == "super" and not given and not node.keywords and isinstance(parent, ast.Attribute)

    # Atributos -----------------------------------------------------------------------------------------------------------------------------
    def _attribute(self, names: _Names, node: ast.Attribute, parent: ast.AST | None) -> bool:
        path, written = names.path(node), not isinstance(node.ctx, ast.Load)
        before = self._before.paths if self._before else set()
        root = node.value.id if isinstance(node.value, ast.Name) else ""
        if written:
            return node.attr == "cursor" or f"{path}=" in before and self._inherits(node.attr) or root in ("self", "cls") and self._mine(node.attr)
        if node.attr in ("format", "format_map"):
            return node.attr == "format" and isinstance(parent, ast.Call) and parent.func is node and names.plain(node.value)
        if path == "super().__init__":
            return True
        if module := names.module(node, self._own):
            if node.attr in MODULES.get(module, ()) or self._member(module, node.attr) or f"{module}.{node.attr}" in MODULES or _leads(f"{module}.{node.attr}"):
                return True
            return path in before and _known(path)
        return self._named(node.attr) or path in before and self._inherits(node.attr)

    def _named(self, name: str) -> bool:
        return name in NAMES or self._mine(name)

    def _mine(self, name: str) -> bool:
        """Só existe porque uma classe daqui o criou: num objeto de outro, lê-lo é um erro."""
        return name in self.own and name not in elsewhere()

    def _inherits(self, name: str) -> bool:
        return not name.startswith("_") and name not in frames() | doors()

    # Módulos -------------------------------------------------------------------------------------------------------------------------------
    def _imports(self, file: str, node: ast.Import | ast.ImportFrom) -> Iterator[str]:
        """Os que ficam de fora. Sem uso, um módulo que já era importado não faz nada: o que se tira dele é conferido onde se usa."""
        before = self._before.paths if self._before else set()
        if isinstance(node, ast.Import):
            yield from (one.name for one in node.names if one.name not in MODULES and not _leads(one.name) and not self._own(one.name) and f"import {one.name}" not in before)
            return
        module = node.module or ""
        for one in node.names:
            path = f"{'.' * node.level}{module}.{one.name}"
            if one.name in MODULES.get(module, ()) and not node.level or f"{module}.{one.name}" in MODULES and not node.level:
                continue
            if not node.level and one.name != "*" and (self._member(module, one.name) or self._own(f"{module}.{one.name}")):
                continue
            if path not in before or one.name.startswith("_") or not _known(path):
                yield f"{one.name} from {'.' * node.level}{module}"

    def _own(self, module: str) -> str:
        """O arquivo desta parte que este nome abre. Ele também é conferido inteiro."""
        path = module.replace(".", "/")
        roots = {self._part_, OURS, *(f"{PurePosixPath(file).parent}/" for file in self.trees)}
        return next((file for root in sorted(roots) for file in (f"{root}{path}.py", f"{root}{path}/__init__.py") if file in self.trees), "")

    def _member(self, module: str, name: str) -> bool:
        """`helpers.clean_up`, criado naquele arquivo. O que ele importou é de outro, e se pede a quem é."""
        file = self._own(module)
        return bool(file) and name in self.names[file].top and name not in self.names[file].modules


class _Names:
    """Quem é quem num arquivo, sem olhar a ordem: um nome que em algum lugar é um módulo é conferido como módulo em todos, menos onde o próprio Python diz que
    é uma variável da função: `html = ctx.http.get(...).text` num arquivo com `import html`."""

    def __init__(self, tree: ast.Module):
        self.modules: dict[str, str] = {}      # nome → o caminho que ele abre
        self._whole = set[str]()               # os que são com certeza um módulo (`import x`)
        self.bound, self.own, self._texts = set[str](), set[str](), dict[str, list[ast.AST | None]]()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for one in node.names:
                    name = one.asname or one.name.partition(".")[0]
                    self.modules[name] = one.name if one.asname else name
                    self._whole.add(name)
            elif isinstance(node, ast.ImportFrom):
                for one in node.names:
                    self.modules[one.asname or one.name] = f"{'.' * node.level}{node.module or ''}.{one.name}"
            else:
                self.bound |= set(_binds(node))
            if isinstance(node, ast.ClassDef):
                self.own |= {name for one in node.body for name in _creates(one)}
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                self.own.add(node.attr)
            for name, value in _assigns(node):
                self._texts.setdefault(name, []).append(value)
        self._inner = {name for node in ast.walk(tree) if isinstance(node, _FUNCTIONS) for one in ast.walk(node) if isinstance(one, (ast.Import, ast.ImportFrom))
                       for name in ((each.asname or each.name).partition(".")[0] for each in one.names)}
        self._local = dict[int, frozenset[str]]()       # cada nome escrito numa função → as variáveis dela
        self._scopes(tree, _codes(tree), frozenset())
        self.top = {name for one in tree.body for name in _creates(one)}

    def _scopes(self, node: ast.AST, codes: Mapping[tuple[str, int], list[types.CodeType]], local: frozenset[str]) -> None:
        for child in ast.iter_child_nodes(node):
            inside = local
            if isinstance(child, _FUNCTIONS):
                first = min([child.lineno, *(one.lineno for one in child.decorator_list)])
                found = codes.get((child.name, first), [])
                inside = frozenset({*found[0].co_varnames, *found[0].co_cellvars, *found[0].co_freevars} - self._inner - _global(found[0])) if len(found) == 1 else frozenset()
                for one in (*child.decorator_list, child.args, *([child.returns] if child.returns else [])):      # é o lado de fora que faz estas contas
                    self._scopes(ast.Expression(one), codes, local)
                for one in child.body:
                    self._scopes(ast.Expression(one), codes, inside)
                continue
            if isinstance(child, ast.Name):
                self._local[id(child)] = local
            self._scopes(child, codes, inside)

    def _path_of(self, node: ast.Name) -> str:
        return "" if node.id in self._local.get(id(node), ()) else self.modules.get(node.id, "")

    def is_module(self, node: ast.Name, own: Callable[[str], str]) -> bool:
        path = self._path_of(node)
        return bool(path) and (node.id in self._whole or path in MODULES or bool(own(path)))

    def path(self, node: ast.AST) -> str:
        """`dt.datetime.now().date` → `datetime.datetime.now().date`: o caminho inteiro, com o nome verdadeiro do módulo."""
        if isinstance(node, ast.Attribute):
            return f"{self.path(node.value)}.{node.attr}"
        if isinstance(node, ast.Name):
            return self._path_of(node) or node.id
        if isinstance(node, (ast.Call, ast.Subscript)):
            return f"{self.path(node.func if isinstance(node, ast.Call) else node.value)}{'()' if isinstance(node, ast.Call) else '[]'}"
        return f"<{type(node).__name__}>"

    def module(self, node: ast.Attribute, own: Callable[[str], str]) -> str:
        """O módulo de onde este atributo sai direto. "" quando sai de um valor, mesmo que ele tenha vindo de um módulo: `datetime.datetime.now`."""
        inner: ast.AST = node.value
        while isinstance(inner, ast.Attribute):
            inner = inner.value
        if not isinstance(inner, ast.Name) or not self._path_of(inner):
            return ""
        holder = self.path(node.value)
        module, _, member = holder.rpartition(".")
        if member in MODULES.get(module, ()) or not self.is_module(inner, own) and holder not in MODULES:
            return ""
        return holder

    def plain(self, node: ast.AST) -> bool:
        """Um texto escrito aqui, com buracos que só recebem o valor: `{}`, `{name}`, `{0:.2f}`. `{0.campo}` e `{0[x]}` andam por dentro dele."""
        if isinstance(node, ast.Name):
            texts = self._texts.get(node.id) or [None]
            return node.id not in self.modules and all(isinstance(one, ast.Constant) and self.plain(one) for one in texts)
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and _simple(node.value)


def _simple(text: str) -> bool:
    try:
        return all(name is None or _FIELD.fullmatch(name) and _simple(spec or "") for _, name, spec, _ in string.Formatter().parse(text))
    except ValueError:
        return False


def _tree(data: bytes) -> ast.Module | None:
    try:
        return ast.parse(data)
    except (SyntaxError, ValueError, RecursionError):
        return None


def _codes(tree: ast.Module) -> dict[tuple[str, int], list[types.CodeType]]:
    """O que o Python fez de cada função: (nome, primeira linha) → o código dela. Duas iguais na mesma linha não se distinguem, e aí nada é variável."""
    found: dict[tuple[str, int], list[types.CodeType]] = {}
    with contextlib.suppress(SyntaxError, ValueError, RecursionError):
        waiting = [compile(tree, "<repair>", "exec", dont_inherit=True)]
        while waiting:
            code = waiting.pop()
            waiting += (inner := [one for one in code.co_consts if isinstance(one, types.CodeType)])
            for one in inner:
                found.setdefault((one.co_name, one.co_firstlineno), []).append(one)
    return found


def _global(code: types.CodeType) -> set[str]:
    """Os nomes que a função, ou algo dentro dela, procura do lado de fora. Em `[os for os in x]; os.remove(y)` o `os` é uma variável só entre os colchetes,
    e o Python, do 3.12 em diante, o conta com as da função."""
    found = {str(step.argval) for step in dis.get_instructions(code) if step.opname.startswith("LOAD_") and ("NAME" in step.opname or "GLOBAL" in step.opname)}
    return found.union(*(_global(one) for one in code.co_consts if isinstance(one, types.CodeType)))


def _leads(module: str) -> bool:
    """`import urllib`, `urllib.parse`: só o começo do caminho de um que está na lista. Sozinho não é um valor, e o que se pede dele é conferido."""
    return any(one.startswith(f"{module}.") for one in MODULES)


def _known(path: str) -> bool:
    """Se pode herdar isto: é de um pacote que a pessoa instalou, ou de um do Python que só faz contas."""
    first = path.lstrip(".").partition(".")[0]
    if first == "racky":
        return f"{path}.".startswith(_OURS)
    return first in KNOWN or first not in sys.stdlib_module_names and not first.startswith("_")


def _identifiers(node: ast.AST) -> Iterator[str]:
    """Todo nome que esta parte escreve. O Python já trocou letras parecidas pelas de sempre."""
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
        yield node.name
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, ast.alias):
        yield from (part for part in (*node.name.split("."), node.asname or "") if part)
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        yield from node.names
    elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        yield node.name
    elif isinstance(node, ast.MatchMapping) and node.rest:
        yield node.rest


def _binds(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        yield node.id
    elif not isinstance(node, (ast.Name, ast.Attribute, ast.alias, ast.Global, ast.Nonlocal)):
        yield from _identifiers(node)


def _creates(node: ast.stmt) -> Iterator[str]:
    """Os nomes que esta linha cria onde ela está."""
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        yield node.name
    else:
        yield from (one.id for one in ast.walk(node) if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store))


def _assigns(node: ast.AST) -> Iterator[tuple[str, ast.AST | None]]:
    """(nome, o valor escrito), e None quando o valor não é um texto escrito ali."""
    if isinstance(node, ast.Assign) and all(isinstance(one, ast.Name) for one in node.targets):
        yield from ((one.id, node.value) for one in node.targets if isinstance(one, ast.Name))
    elif not isinstance(node, (ast.Name, ast.Assign)):
        yield from ((name, None) for name in _binds(node))
        yield from ((one.id, None) for child in ast.iter_child_nodes(node) for one in ast.walk(child)
                    if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store) and not isinstance(node, (ast.Module, ast.stmt)))
        if isinstance(node, (ast.For, ast.With, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            held = [node.target] if isinstance(node, (ast.For, ast.AugAssign, ast.AnnAssign)) else node.targets if isinstance(node, ast.Delete) else \
                [one.optional_vars for one in node.items if one.optional_vars]
            yield from ((one.id, None) for part in held for one in ast.walk(part) if isinstance(one, ast.Name))
    elif isinstance(node, ast.Assign):
        yield from ((one.id, None) for part in node.targets for one in ast.walk(part) if isinstance(one, ast.Name))


@functools.cache
def frames() -> frozenset[str]:
    """O que há em quadros, funções e módulos do Python, e em mais nada que um conserto use: por ali se chega a tudo."""
    return frozenset(name for kind in _FRAMES for name in dir(kind)) - NAMES - {"close", "send"}


@functools.cache
def elsewhere() -> frozenset[str]:
    """Os atributos dos objetos que o código recebe do Racky. Uma classe da casa com um `_headers` não abre o `_headers` de `ctx`."""
    from racky import http
    from racky.engine import worker
    given = (worker.Context({}), worker.Event({}), http.Client(), http.Request("GET", "", {}, b""), http.Response(200, {}, b""), http.HTTPError("GET", "", 500, {}, b""),
             http.Unreachable("GET", "", ""), functools.partial(len))
    return frozenset(name for one in (*given, *_modules()) for name in dir(one)) | frames()


@functools.cache
def doors() -> frozenset[str]:
    """Os nomes que, num módulo da lista, abrem outro módulo: `re.enum`. Uma variável com um caminho igual ao de antes pode agora ser o módulo."""
    return frozenset(name for one in _modules() for name, value in vars(one).items() if isinstance(value, types.ModuleType)) - NAMES


def _modules() -> list[types.ModuleType]:
    return [importlib.import_module(name) for name in MODULES]
