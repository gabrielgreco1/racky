"""Durante uma prova, só leitura sai deste Mac: o código de um conserto ainda não foi lido por ninguém, e roda com o login da pessoa.

O TLS é entre o conector e o app, então o intermediário do sandbox vê o endereço e não o pedido. Aqui o processo preso não alcança app nenhum: a única
porta aberta é um porteiro deste lado, que recebe cada pedido inteiro, decide e o faz. Quem fala com ele é o `ctx.http` de sempre, trocado por `answer`;
um código que passe por fora de `ctx` chega ao mesmo porteiro ou a lugar nenhum.

O que passa:
- GET e HEAD, sem corpo, nos endereços que o conector já tinha, quando o endereço não leva dado de uma linha;
- um POST que é leitura: o código que a pessoa já aprovou fez um igual (o mesmo endereço, os mesmos campos) e só muda o que muda numa busca: a página, a
  data, o número, o texto de uma consulta que não altera nada. Sai daí o GraphQL e a busca do Notion, e não um POST que ninguém tinha feito.
O resto não sai, e a pessoa lê isso antes de dizer sim. O que não dá para fechar: um valor curto e solto num GET do próprio app, ou um que o código
embaralhou, é igual a uma busca; e um app que muda alguma coisa quando recebe um GET muda aqui também.
"""

from __future__ import annotations

import ast
import collections
import contextlib
import http.server
import json
import re
import secrets
import shutil
import tempfile
import threading
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from racky import http as web
from racky.connect import cookies
from racky.engine import worker
from racky.model import Connector
from racky.places.mac.proxy import Proxy

FILE, DOOR = "racky_readonly.py", "racky_readonly.json"
REFUSED = "Not sent during the trial:"
LONG = 2000        # letras de um endereço que o app não deu
WIDE = 300         # letras de um texto de consulta, quando o de antes era curto
ROWS = 5000        # linhas que se lembram para reconhecer num pedido
READS = ("GET", "HEAD", "OPTIONS")
_CODE = '''"""Escrito pelo Racky para uma prova: some no fim dela."""

import connector
from racky.control import readonly
from racky.engine.worker import _call


def fetch(ctx):
    readonly.answer(ctx, __file__)
    return _call(connector.fetch, ctx)


def rows(ctx, event):
    readonly.answer(ctx, __file__)
    return _call(connector.rows, ctx, event)
'''
_OVERRIDE = ("x-http-method-override", "x-http-method", "x-method-override", "_method")
_CHANGES = re.compile(r"\b(mutation|subscription|insert|update|upsert|delete|merge|replace|drop|create|alter|truncate|grant|revoke|call|execute|exec|"
                      r"copy|into)\b", re.I)
_PLACE = re.compile(r"(cursor|next|token|after|before|offset|page|scroll|bookmark|start|since|link|url|href)", re.I)      # onde um app diz de onde continuar
_ONCE = re.compile(r"(id|key|code|uuid|cursor|token|url|link|href|date|time|_at|_on|status|type|currency)$", re.I)         # colunas que uma busca honesta usa
_ID = re.compile(r"\d+|[0-9a-f]{8}-?[0-9a-f-]{12,}|(?=[\w-]*\d)[\w-]{16,}", re.I)
_WHEN = re.compile(r"\d{4}-\d\d-\d\d([T ][\d:.]+(Z|[+-]\d\d:?\d\d)?)?|\d{9,13}(\.\d+)?")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')


# Dentro do processo preso --------------------------------------------------------------------------------------------------------------------
def answer(ctx: worker.Context, file: str) -> None:
    """Daqui em diante quem leva os pedidos de `ctx` é o porteiro."""
    kept = json.loads(Path(file).with_name(DOOR).read_text("utf-8"))
    ctx._hosts = kept["hosts"]       # com os novos: quem diz não a eles é o porteiro, que anota
    if ctx._jar:
        ctx._jar = cookies.Jar(ctx._jar.cookies, kept["approved"])
    ctx.http = _Through(kept["door"], auth=ctx._sign, on_answer=ctx._note, sleep=ctx._sleep)

    def dial(host: str, port: int, timeout: float = 20.0) -> Any:
        ctx._allowed(host, port)
        with contextlib.suppress(web._NotSent, web._Lost):  # ele anota, e diz não
            ctx.http._send(web.Request("DIAL", f"tcp://{host}:{port}/", {}, b""), timeout)
        raise worker.Stop(f"{REFUSED} {DIAL}")
    setattr(ctx, "dial", dial)  # noqa: B010


DIAL = "code that changed opens its own connection with ctx.dial, and nobody can see what goes through it."


class _Through(web.Client):
    def __init__(self, door: str, **options: Any):
        super().__init__(**options)
        self._door = door

    def _send(self, request: web.Request, timeout: float) -> web.Response:
        head = {"method": request.method, "url": request.url, "headers": request.headers, "timeout": timeout}
        got = super()._send(web.Request("POST", self._door, {}, json.dumps(head).encode() + b"\n" + request.body), timeout + 15)
        about, _, body = got.body.partition(b"\n")
        said = json.loads(about)
        if "refused" in said:
            raise worker.Stop(f"{REFUSED} {said['refused']}")
        if "failed" in said:
            raise (web._NotSent if said["before"] else web._Lost)(said["failed"])
        return web.Response(said["status"], said["headers"], body, request.url, said["seconds"], said["cookies"])


# Do lado de fora -----------------------------------------------------------------------------------------------------------------------------
class Readonly:
    """O porteiro de uma fonte durante uma prova. `hosts`: os que a pessoa já aprovou. `calls`: o que o código aprovado pediu, na forma de
    `samples/calls.json`. `rows`: o que já veio desta fonte, para reconhecer num pedido."""

    def __init__(self, hosts: Sequence[str], calls: Iterable[Mapping[str, Any]] = (), rows: Iterable[Mapping[str, Any]] = ()):
        self.hosts, self.learning, self.refused = tuple(hosts), False, list[str]()
        self._known: list[_Call] = []
        self._rows: dict[frozenset[str], None] = {}
        self._common, self._given = collections.Counter[str](), set[str]()
        for row in rows:
            self._row(row)
        for call in calls:
            with contextlib.suppress(KeyError, TypeError, ValueError):   # um exemplo torto não ensina nada
                self._known.append(_Call(str(call["method"]), str(call["url"]), _opened(call.get("sent"))))
                self._heard(call.get("body"), str(call["url"]))

    @contextlib.contextmanager
    def open(self, job: Mapping[str, Any], near: str) -> Iterator[tuple[dict[str, Any], str]]:
        """O mesmo pedido, com o porteiro como único endereço: (o pedido, o `near` dele)."""
        try:
            hosts, new = (worker.hosts({**job, "hosts": some}) for some in (self.hosts, job["hosts"]))
        except worker.Stop:
            hosts, new = [], []
        with tempfile.TemporaryDirectory(prefix="racky-only-") as temp, contextlib.closing(_Door(self, hosts, near, job.get("access") or {})) as door:
            folder = Path(temp).resolve() / "code"
            shutil.copytree(job["folder"], folder, symlinks=True, ignore=shutil.ignore_patterns("samples", "__pycache__", FILE, DOOR))
            (folder / FILE).write_text(_CODE, "utf-8")
            (folder / DOOR).write_text(json.dumps({"door": door.url, "hosts": new, "approved": hosts}), "utf-8")
            yield {**job, "folder": str(folder), "file": FILE, "hosts": [door.host]}, door.host

    def why_not(self, request: web.Request, hosts: Sequence[str], access: Mapping[str, Any]) -> str:
        """Por que este pedido não sai, ou vazio."""
        parts = urllib.parse.urlsplit(request.url)
        host = (parts.hostname or "").lower()
        if request.method == "DIAL":
            return self._no(DIAL)
        if not _reaches(host, parts, hosts):
            return self._no(f"{host} may not get anything before the person says yes.")
        call = _Call(request.method, request.url, _opened(request.body), access.get("params") or {})
        if self.learning:
            self._known.append(call)
            return ""
        if any(call.same(one) for one in self._known):
            return ""
        why = self._sends(call, request) or self._carries(call, request, access)
        return self._no(f"{call.shown} {why}") if why else ""

    def _no(self, why: str) -> str:
        if why not in self.refused:
            self.refused.append(why)
        return why

    def _sends(self, call: _Call, request: web.Request) -> str:
        """Isto é mais que uma leitura?"""
        if {name for name, _ in call.query} & {*_OVERRIDE} or {*request.headers} & {*_OVERRIDE} or isinstance(call.body, dict) and "_method" in call.body:
            return "says that it is another kind of request."
        if call.method in READS and not request.body:
            return "has an address that is too long." if len(request.url) > LONG and request.url not in self._given else ""
        alike = [one for one in self._known if one.place == call.place]
        if call.method not in (*READS, "POST") or not alike:
            return "sends something that the code of today never sent."
        known = collections.defaultdict[tuple[str, ...], list[Any]](list)
        for one in alike:
            for path, value in one.leaves:
                known[path].append(value)
        for path, value in call.leaves:
            name = next((part for part in reversed(path) if part != "*"), "a body")
            if value is not None and path not in known:
                return f"sends {name[:60]}, which the code of today never sent."
            if not self._varies(value, known[path]):
                return f"sends another {name[:60]} than the code of today."
        return ""

    def _varies(self, value: Any, was: Sequence[Any]) -> bool:
        """É o que muda de uma busca para outra? Uma palavra solta diferente não é: `search` e `delete` são só palavras."""
        if value is None or any(value == one and type(value) is type(one) for one in was):
            return True
        texts = [one for one in was if isinstance(one, str)]
        numbers = any(isinstance(one, (int, float)) and not isinstance(one, bool) for one in was) or any(one.isdigit() for one in texts)
        if not isinstance(value, str):
            return numbers and not isinstance(value, bool)
        if value in self._given or value.isdigit() and numbers or _WHEN.fullmatch(value) and any(map(_WHEN.fullmatch, texts)):
            return True
        asks = [one for one in texts if len(one.split()) > 2]
        return bool(asks) and self._asks(value, asks)

    def _asks(self, text: str, was: Sequence[str]) -> bool:
        """Uma consulta escrita (GraphQL, SQL) que pede outra coisa, sem mudar nada nem levar um texto novo."""
        before = " ".join(was)
        if len(text) > max(WIDE, 2 * max(map(len, was))) or _words(text) - _words(before):
            return False
        new = {one for one in _quoted(text) if one not in before and one not in self._given and not _WHEN.fullmatch(one)}
        return not new and not self._found(text, before, 1)

    def _carries(self, call: _Call, request: web.Request, access: Mapping[str, Any]) -> str:
        """Leva dois dados da mesma linha? Um só pode ser o nome que se procura; dois juntos são a linha."""
        own = {*map(str, (access.get("headers") or {}).values())} | ({request.headers.get("cookie", "")} if access.get("cookies") else set[str]())
        heads = [value for value in request.headers.values() if value not in own]
        if sum(map(len, heads)) > LONG:
            return "has headers that are too long."
        said = [] if request.url in self._given else [urllib.parse.unquote(call.path), *(f"{name} {value}" for name, value in call.query)]
        text = "\n".join([*said, *(str(value) for _, value in call.leaves), *heads])
        return "carries data from a row." if self._found(text, "", 2) else ""

    def _found(self, text: str, before: str, least: int) -> bool:
        rare = max(3, len(self._rows) // 10)    # um país ou um plano está em muitas linhas, e não diz de qual é
        return any(sum(value in text and value not in before and self._common[value] <= rare for value in row) >= least for row in self._rows)

    # O que o app deu ----------------------------------------------------------------------------------------------------------------------
    def heard(self, response: web.Response) -> None:
        self._given |= set(re.findall(r"<([^>]+)>", response.headers.get("link", "")))
        if len(response.body) <= 20 * 1024 * 1024:
            self._heard(response.text, response.url)

    def _heard(self, body: Any, url: str) -> None:
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                self._given |= {urllib.parse.urljoin(url, link) for link in re.findall(r"""href=["']([^"']+)""", body)[:ROWS]}
                return
        left: list[tuple[str, Any]] = [("", body)]
        while left:
            name, value = left.pop()
            if isinstance(value, dict):
                left += [(str(key), one) for key, one in value.items()]
            elif isinstance(value, list):
                for one in value:
                    if isinstance(one, dict):
                        self._row(one)
                    left.append((name, one))
            elif isinstance(value, str) and (_PLACE.search(name) or value.startswith(("http://", "https://"))) and len(self._given) < 10 * ROWS:
                self._given.add(value)

    def _row(self, row: Mapping[str, Any]) -> None:
        """Os valores que dizem de quem é esta linha."""
        found, left = set[str](), [*row.items()]
        while left:
            name, value = left.pop()
            if isinstance(value, dict):
                left += value.items()
            elif not isinstance(value, (str, int, float)) or isinstance(value, bool) or _ONCE.search(str(name)) or _PLACE.fullmatch(str(name)):
                continue
            elif len(text := str(value).strip()) >= 4 and not _WHEN.fullmatch(text) and not (isinstance(value, str) and _ID.fullmatch(text)):
                found.add(text)
        if found and len(self._rows) < ROWS and (row_ := frozenset(found)) not in self._rows:
            self._rows[row_] = None
            self._common.update(row_)


class _Call:
    """Um pedido, aberto: para onde, e cada valor que ele leva com o nome do lugar em que vai."""

    def __init__(self, method: str, url: str, body: Any, signed: Mapping[str, Any] = {}):
        parts = urllib.parse.urlsplit(url)
        self.method, self.path, self.body = method.upper(), parts.path or "/", body
        self.query = [(name, value) for name, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if name not in signed]
        shape = "/".join("*" if _ID.fullmatch(urllib.parse.unquote(one)) else one for one in self.path.split("/"))
        self.place = (self.method, parts.netloc.lower().rpartition("@")[2], shape)
        self.shown = f"{self.method} {self.place[1]}{shape[:120]}"
        self.leaves = [*((("?", name), value) for name, value in self.query), *_leaves(body)]

    def same(self, other: _Call) -> bool:
        return (self.place, self.path, sorted(self.query), self.body) == (other.place, other.path, sorted(other.query), other.body)


class _Door:
    """Uma porta em 127.0.0.1, com um nome sorteado, que só o processo desta prova conhece."""

    def __init__(self, guard: Readonly, hosts: Sequence[str], near: str, access: Mapping[str, Any]):
        self._proxy = Proxy(hosts, near=near)            # confere para onde cada nome leva, como para qualquer passo
        client, word = _Out(self._proxy.port), f"/{secrets.token_urlsafe(24)}"

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                given = self.rfile.read(int(self.headers.get("content-length") or 0))
                if not secrets.compare_digest(self.path.encode(), word.encode()):
                    return self.send_error(404)
                head, _, body = given.partition(b"\n")
                about, back = _asked(guard, client, hosts, access, json.loads(head), body)
                data = json.dumps(about).encode() + b"\n" + back
                self.send_response(200)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def finish(self) -> None:
                super().finish()
                client.close()                          # cada thread tem as próprias conexões com o app

            def log_message(self, format: str, *args: Any) -> None:
                """Um endereço pode ter credencial: nada daqui vai para um log."""

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.host = f"127.0.0.1:{self._server.server_address[1]}"
        self.url = f"http://{self.host}{word}"
        threading.Thread(target=self._server.serve_forever, name="racky-readonly", daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._proxy.close()


def _asked(guard: Readonly, client: web.Client, hosts: Sequence[str], access: Mapping[str, Any], head: Mapping[str, Any],
           body: bytes) -> tuple[dict[str, Any], bytes]:
    headers = {str(name).lower(): str(value) for name, value in head["headers"].items()}
    request = web.Request(str(head["method"]).upper(), str(head["url"]), headers, body)
    if why := guard.why_not(request, hosts, access):
        return {"refused": why}, b""
    try:
        got = client._send(request, min(float(head["timeout"]), 120.0))
    except (web._NotSent, web._Lost, ValueError) as error:
        return {"failed": str(error), "before": isinstance(error, web._NotSent)}, b""
    guard.heard(got)
    return {"status": got.status, "headers": got.headers, "cookies": got.cookies, "seconds": got.seconds}, got.body


class _Out(web.Client):
    """Sai pelo `Proxy` daqui, e não por um que esteja no ambiente do serviço."""

    def __init__(self, port: int):
        super().__init__()
        self._port = port

    def _connection(self, parts: urllib.parse.SplitResult, timeout: float) -> tuple[Any, bool]:
        connection, reused = super()._connection(parts, timeout)
        if connection.sock is None:
            connection.host, connection.port = "127.0.0.1", self._port
            connection.set_tunnel(parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80))
        return connection, reused


def _reaches(host: str, parts: urllib.parse.SplitResult, hosts: Iterable[str]) -> bool:
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return any(one in (host, f"{host}:{port}") or one.startswith("*.") and host.endswith(one[1:]) for one in hosts)


def _opened(body: Any) -> Any:
    """O corpo de um pedido, seja como saiu ou como ficou guardado."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    if not isinstance(text, str):
        return text
    if not text:
        return None
    with contextlib.suppress(ValueError):
        return json.loads(text)
    pairs = urllib.parse.parse_qsl(text, keep_blank_values=True) if re.fullmatch(r"[\w.\[\]%-]+=[^\s&]*(&[\w.\[\]%-]+=[^\s&]*)*", text) else []
    return {name: [value for one, value in pairs if one == name] for name, _ in pairs} if pairs else text


def _leaves(value: Any, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], Any]]:
    if isinstance(value, dict) and value:
        return [leaf for name, one in value.items() for leaf in _leaves(one, (*path, str(name)))]
    if isinstance(value, list) and value:
        return [leaf for one in value for leaf in _leaves(one, (*path, "*"))]
    return [] if value is None and not path else [(path, None if value in ({}, []) else value)]


def _words(text: str) -> set[str]:
    return {one.lower() for one in _CHANGES.findall(text)}


def _quoted(text: str) -> list[str]:
    return [one or other for one, other in _QUOTED.findall(text) if one or other]


# O que roda sem o porteiro -------------------------------------------------------------------------------------------------------------------
def same_code(old: Connector, new: Connector) -> bool:
    """O Python é o mesmo que a pessoa já aprovou? Então o que ele pede é o que já pede todo dia, e o conserto está só na descrição."""
    return _python(old) == _python(new)


def _python(connector: Connector) -> dict[str, bytes]:
    folder = connector.folder or Path()
    return {str(file.relative_to(folder)): file.read_bytes() for file in sorted(folder.rglob("*.py")) if file.is_file() and not file.is_symlink()}


def looks_only(old: Connector, new: Connector) -> bool:
    """O código novo de um navegador só olha a página? Ali quem pede é a página, dentro de outro computador, e nenhum porteiro vê se ela lê ou manda. Então só
    anda com o login o que se sabe pelo texto: o que clica, escreve, abre endereço ou pede é igual ao de antes e não leva variável nenhuma, e um script novo
    só usa palavras que os aprovados já usavam, sem contar seletores."""
    was, now = _parsed(old), _parsed(new)
    if was is None or now is None:
        return False
    scripts = [one for tree in was for one in _scripts(tree)]
    before = {ast.unparse(node) for tree in was for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for tree in now:
        fixed = _constants(tree)
        equal = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node) in before and _is_fixed(node, fixed)]
        settled = {id(part) for node in equal for part in ast.walk(node)}
        for node in ast.walk(tree):
            if id(node) in settled:
                continue
            if isinstance(node, ast.Attribute) and (node.attr in _ACTS or node.attr.startswith("_")) or \
                    isinstance(node, ast.Name) and node.id in _REACHES:
                return False
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _RUNS:
                others = [*node.args[1:], *(word.value for word in node.keywords)]
                if not node.args or not _script(node.args[0], fixed) or not all(_is_fixed(one, fixed) for one in others):
                    return False
        if not all(one in scripts or _only_reads(one, scripts) for one in _scripts(tree)):
            return False
    return True


_ACTS = set("""goto click dblclick tap fill type press press_sequentially check uncheck set_checked select_option set_input_files dispatch_event drag_to
    drag_and_drop clear keyboard mouse touchscreen add_init_script add_script_tag add_style_tag set_content expose_function expose_binding route route_from_har
    unroute fulfill continue_ fallback request http dial post put patch delete fetch new_page new_context new_cdp_session set_extra_http_headers add_cookies
    clear_cookies storage_state context browser_type""".split())
_RUNS = {"evaluate", "evaluate_all", "evaluate_handle", "eval_on_selector", "eval_on_selector_all", "wait_for_function"}
_REACHES = {"getattr", "setattr", "vars", "globals", "locals", "eval", "exec", "compile", "__import__"}
_SENDS = re.compile(r"\b(fetch|XMLHttpRequest|send\w*|submit|requestSubmit|click|open|location|WebSocket|EventSource|import|Image|src\w*|href|action|cookie|"
                    r"set\w*|append\w*|insert\w*|write\w*|create\w*|dispatchEvent|innerHTML|outerHTML|eval|Function|constructor|postMessage|assign|replace\w*)\b")


def _parsed(connector: Connector) -> list[ast.Module] | None:
    try:
        return [ast.parse(data) for data in _python(connector).values()]
    except (SyntaxError, ValueError):
        return None


def _constants(tree: ast.Module) -> dict[str, ast.expr]:
    """Os nomes que o arquivo escreve uma vez só, no topo, com um valor escrito."""
    told = collections.Counter(node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load))
    return {one.targets[0].id: one.value for one in tree.body if isinstance(one, ast.Assign) and isinstance(one.targets[0], ast.Name)
            and told[one.targets[0].id] == 1 and isinstance(one.value, ast.Constant)}


def _is_fixed(node: ast.AST, fixed: Mapping[str, ast.expr]) -> bool:
    """Não leva nada que veio do app: só o que está escrito, e o que a pessoa configurou. O objeto em que se chama não conta."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        inside: list[ast.AST] = [*node.args, *(word.value for word in node.keywords)]
        chain = node.func.value
        while isinstance(chain, (ast.Attribute, ast.Call)):
            if isinstance(chain, ast.Call):
                inside += [*chain.args, *(word.value for word in chain.keywords)]
                chain = chain.func
            else:
                chain = chain.value
        return isinstance(chain, ast.Name) and all(_is_fixed(one, fixed) for one in inside)
    if isinstance(node, ast.Name):
        return node.id in fixed
    if ast.unparse(node).startswith("ctx.config") and isinstance(node, (ast.Subscript, ast.Attribute)):
        return isinstance(node, ast.Attribute) or isinstance(node.slice, ast.Constant)
    return isinstance(node, ast.Constant) or isinstance(node, (ast.JoinedStr, ast.FormattedValue, ast.BinOp, ast.Dict, ast.List, ast.Tuple)) and all(
        _is_fixed(one, fixed) for one in ast.iter_child_nodes(node) if not isinstance(one, (ast.operator, ast.expr_context)))


def _script(node: ast.expr, fixed: Mapping[str, ast.expr]) -> str:
    value = fixed.get(node.id) if isinstance(node, ast.Name) else node
    return value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else ""


def _scripts(tree: ast.Module) -> list[str]:
    fixed = _constants(tree)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _RUNS]
    return [text for node in calls for one in node.args[:2] if (text := _script(one, fixed))]


def _only_reads(text: str, before: Sequence[str]) -> bool:
    bare, known = _QUOTED.sub("Q", text), _QUOTED.sub("Q", " ".join(before))
    inside = re.compile(r"[\w)\]]\s*\[(?!\d)[^\]]*\]?")       # `window["fe" + "tch"]` escreve um nome sem ele aparecer
    return not _SENDS.search(bare) and {*re.findall(r"[A-Za-z_$][\w$]*", bare)} <= {*re.findall(r"[A-Za-z_$][\w$]*", known)} and \
        {*inside.findall(bare)} <= {*inside.findall(known)}
