"""Roda o código escrito para um pipeline: conector, passo ou conferência. Um pedido entra, mensagens saem.

É a única porta para código de fora do motor. Na nuvem ele roda aqui mesmo (`InProcess`), porque a função já é isolada. No Mac o MESMO
módulo roda num processo preso no sandbox (`places/mac/sandbox.py`), com pedido e mensagens em JSON por linha. Por isso tudo que passa por
aqui é JSON puro, e o código de fora nunca vê fila, estado nem cofre: recebe só o acesso daquele app, já pronto.

Pedido (`job`):
  do        fetch, rows, step, check, register, unregister, test, prepare, write, read, count
  folder    pasta do conector ou do pipeline;  file  o arquivo dentro dela;  function  o nome da função
  node      {"id", "config"};  access  {"headers", "params", "values", "cookies", "agent", "hide"};  hosts  endereços permitidos
  connection  o nome dela, quando há: aí os buracos de `hosts` só se enchem com o que a PESSOA digitou nela, nunca com `config`
  cursor, event, batch, inputs, table, tables, limit  conforme o `do`;  keep  {fonte: arquivo com as linhas atuais dela}
  packages  a pasta com o que `requirements.txt` pede, já instalado
  attempt, run, now, day, zone, deadline, scratch
Mensagens:
  {"log": texto, "level": "info|warn|error", "at": s}
  {"page": {"tables": {tabela: {"types", "rows"}}, "cursor": x, "requests": [...]}}   uma por página do fetch
  {"value": x}                                                                       o resultado dos outros
  {"error": {"kind": "retry|stop|sign_in|bug", "text", "after", "file", "line", "code", "trace"}}   sempre a última, se der errado
  {"done": {"seconds": s, "requests": [...]}}                                        sempre a última, se der certo
A última também leva, nos dois casos:
  "cookies"  os do site, quando ele trocou algum: o motor os guarda no cofre. É a única coisa que sai daqui sem os pontos no lugar dos segredos
  "answers"  as últimas respostas cruas de um `fetch` de uma corrida, ou de quem as pediu, na forma de `samples/calls.json`: é o que o conserto lê e repete
"""

from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import importlib.util
import inspect
import io
import itertools
import json
import re
import sys
import threading
import time
import traceback
import types
import urllib.parse
import zoneinfo
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NoReturn

from racky import checks, http, values
from racky.connect import cookies

PAGE = 500          # linhas por página de um fetch que entrega uma por uma
MAX_LOG = 200       # linhas de log por pedido
PACKAGES = "packages"  # a pasta, dentro da do pipeline, com o que `requirements.txt` pede
HIDE = 8            # letras: um valor menor que isto não é segredo, e sumiria com palavra comum
ANSWERS = 3         # respostas cruas guardadas de cada `fetch`
BIGGEST = 1024 * 1024  # bytes de cada uma
_HOLE = re.compile(r"\{([a-z_][a-z0-9_]*)(?::([a-z]+))?\}")
# Nomes que dizem que o valor é credencial. O "token" da página seguinte não é: sem ele não se repete a busca.
_NAMED = (r"(?<![\w.-])(?![\w.-]*(?:next|page|cursor|continu))"
          r"[\w.-]*(?:token|secret|passw|senha|csrf|xsrf|api[-_]?key|authorization|session)[\w.-]*")
_PRIVATE = (re.compile(r"()eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"), re.compile(r"((?i:bearer|basic) )[\w.~+/=-]{12,}"),
            re.compile(rf"""(["']?(?i:{_NAMED})["']?\s*[:=]\s*["'])[^"']{{6,}}"""), re.compile(rf"""([?&;](?i:{_NAMED})=)[^&"'\s<>]{{6,}}"""))
PRIVATE_NAME = re.compile(rf"(?i:{_NAMED}|sig(nature)?|key|code|sid|jwt|state|nonce)")


class Stop(Exception):
    """Tentar de novo não adianta. O texto diz o que a pessoa ou o agente faz."""


class Retry(Exception):
    """Vale tentar de novo, daqui a `after` segundos."""

    def __init__(self, text: str, after: float | None = None):
        super().__init__(text)
        self.after = after


class SignIn(Exception):
    """O app não aceita mais o login: só a pessoa resolve."""


class Context:
    """O que o código recebe em `ctx`. É a API inteira para quem escreve conector ou passo."""

    def __init__(self, job: Mapping[str, Any], hide: list[str] | None = None):
        node = job.get("node") or {}
        access = job.get("access") or {}
        self.config: dict[str, Any] = dict(node.get("config") or {})
        self.values: dict[str, Any] = dict(access.get("values") or {})  # campos da conexão: loja, conta, id do projeto
        self.cursor: Any = job.get("cursor")                             # fetch: onde parou. Mude ANTES de cada `yield`
        self.event: Event | None = Event(job["event"]) if job.get("event") else None
        self.table: dict[str, Any] = dict(job.get("table") or {})        # destino: name, key, how, columns
        self.tables: list[str] = list(job.get("tables") or job.get("gives") or ())  # fonte: as tabelas que este pipeline quer. Peça só estas
        self.attempt: int = int(job.get("attempt") or 1)
        self.run: int | None = job.get("run")
        self.now: float = float(job.get("now") or time.time())
        self.zone = zoneinfo.ZoneInfo(job.get("zone") or "UTC")          # o fuso do pipeline: `quando.astimezone(ctx.zone).date()` é o dia de lá
        self.day: dt.date = (dt.date.fromisoformat(job["day"]) if job.get("day")                    # o dia da corrida, ou do evento; igual
                             else dt.datetime.fromtimestamp(self.now, self.zone).date())            # quando ela é refeita na semana seguinte
        self.deadline: float = float(job.get("deadline") or self.now + 300)
        self.scratch = Path(job["scratch"]) if job.get("scratch") else None  # pasta de rascunho; some depois
        self.requests: list[dict[str, Any]] = []
        self.http = http.Client(auth=self._sign, on_answer=self._note, sleep=self._sleep)
        self._headers = dict(access.get("headers") or {})
        self._params = dict(access.get("params") or {})
        self._hosts = hosts(job)
        self._jar = cookies.Jar(access["cookies"], self._hosts) if access.get("cookies") else None  # só de um site em que a pessoa entrou
        self._moved = False                                              # o site trocou algum
        self._hide = [] if hide is None else hide                        # o que `execute` tira de tudo que sai
        self._answers: list[dict[str, Any]] | None = [] if job.get("do") == "fetch" and (job.get("run") or job.get("answers")) else None
        self._inputs = job.get("inputs") or {}
        self._keep = job.get("keep") or {}
        self.looked = False   # o código já leu uma fonte guardada
        self.asked: list[list[Any]] | None = [] if job.get("do") in ("step", "check") else None  # o que ele marcou com `again`
        self._row: Mapping[str, Any] | None = None  # num passo de uma linha por vez, a que está na mão dele
        self._log: list[dict[str, Any]] = []
        self._dropped = 0
        self._job = job

    def log(self, text: str, level: str = "info") -> None:
        if len(self._log) < MAX_LOG:
            self._log.append({"log": str(text)[:2000], "level": level if level in ("info", "warn", "error") else "info", "at": time.time()})
        else:
            self._dropped += 1

    def rows(self, node: str) -> list[dict[str, Any]]:
        """As linhas atuais de uma fonte com `"keep": true`, ou as de UM dos nós de `after`, para um passo que cruza duas fontes."""
        if node in self._keep:
            self.looked = True
            return kept(self._keep[node])
        if node not in self._inputs:
            raise Stop(f'"{node}" is not in the "after" of this node, and is not a source with "keep": true.')
        return values.decode(self._inputs[node])

    def since(self, default: str = "") -> dt.datetime | None:
        """De quando em diante trazer, na primeira vez: `config.start_from`, ou `default`. Aceita "60d", "60" (dias para trás) ou "2026-01-31".
        None quando ninguém pediu nada. O dia começa à meia-noite do fuso do pipeline."""
        asked = str(self.config.get("start_from") or default).strip().lower()
        if not asked:
            return None
        days = re.fullmatch(r"(\d{1,5})\s*d?", asked)
        try:
            first = self.day - dt.timedelta(days=int(days[1])) if days else dt.date.fromisoformat(asked)
        except (ValueError, OverflowError):
            raise Stop('"start_from" must be days, like 60d, or a date, like 2026-01-31.') from None
        return dt.datetime.combine(first, dt.time(), self.zone).astimezone(dt.timezone.utc)

    def again(self, when: Any, row: Mapping[str, Any] | None = None) -> None:
        """Traz esta linha de volta a este passo em `when`, sem nada ter chegado: `ctx.again(order["promised_date"])`, e `is_late` muda sozinho naquele dia.

        `when`: uma hora, ou um dia, que só passa quando o seguinte começa no fuso do pipeline (como `passed` nos avisos). Vazio ou já passado não faz nada.
        Vale o que o passo marcou na última vez que esta linha passou: se não marcou, ela não volta. De duas datas na mesma vez, a primeira.
        `row`: qual linha. Precisa num passo que recebe `rows`, e serve também para uma de `ctx.rows()`."""
        if self.run is not None:
            raise Stop('ctx.again is only for "mode": "live". Here every run can look at every row: def name(rows, ctx) with ctx.rows("<source>").')
        if self.asked is None:
            raise Stop("ctx.again is only for a step.")
        given = row if row is not None else self._row
        if given is None:
            raise Stop("Say which row: ctx.again(when, row).")
        if not given.get("_trace") and not given.get("_source"):
            raise Stop("ctx.again needs a row that came from a source: one this step received, or one of ctx.rows().")
        due = _moment(when, self.zone)
        today = dt.datetime.combine(self.day, dt.time(), self.zone).timestamp()
        if due is None or due <= (self.now if self.now < today + 86400 else today):  # quem compara com `ctx.day`, de um aviso atrasado, ainda não viu o dia passar
            return
        trace = given.get("_trace") or (self._row or {}).get("_trace") or [None]
        self.asked.append([None if trace[0] is None else int(trace[0]),
                           None if given.get("_trace") else {name: values.plain(value) for name, value in given.items() if not isinstance(value, (dict, list))}, due])

    def retry(self, text: str, after: float | None = None) -> NoReturn:
        raise Retry(text, after)

    def stop(self, text: str) -> NoReturn:
        raise Stop(text)

    def sign_in(self, text: str = "The sign-in is no longer valid.") -> NoReturn:
        raise SignIn(text)

    def hurry(self) -> bool:
        """Falta pouco para o tempo acabar: entregue o que tem; o resto continua na próxima chamada."""
        return time.time() > self.deadline - max(10.0, (self.deadline - self.now) * 0.15)

    def text(self, template: str, row: Mapping[str, Any]) -> str:
        """`"{name} bought {order_total:money}"` com os valores da linha. Só nomes: não roda expressão."""
        return fill(template, row)

    def dial(self, host: str, port: int, timeout: float = 20.0):
        """Conexão crua para um banco."""
        self._allowed(host, port)
        return http.dial(host, port, timeout)

    def browser(self) -> contextlib.AbstractContextManager[Any]:
        """`with ctx.browser() as page:` abre um site sem API com o login da pessoa. Só num nó com `"runs": "browser"`. Veja `browser.py`."""
        from racky.engine import browser
        return browser.opened(self, self._job)

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _allowed(self, host: str, port: int | None) -> None:
        name = f"{host}:{port}" if port else host
        for allowed in self._hosts:
            if allowed in (host, name) or (allowed.startswith("*.") and host.endswith(allowed[1:])):
                return
        raise Stop(f'{host} is not in the "hosts" of this connector.')

    def _sign(self, request: http.Request) -> None:
        parts = urllib.parse.urlsplit(request.url)
        self._allowed((parts.hostname or "").lower(), parts.port)
        for name, value in self._headers.items():
            request.headers.setdefault(name.lower(), value)
        if self._params:
            have = {name for name, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)}
            extra = urllib.parse.urlencode({name: value for name, value in self._params.items() if name not in have})
            if extra:
                request.url += ("&" if parts.query else "?") + extra
        if self._jar and (sent := self._jar.header(request.url, time.time())):
            request.headers["cookie"] = sent

    def _note(self, request: http.Request, response: http.Response) -> None:
        if len(self.requests) < 200:
            self.requests.append({"method": request.method, "url": http.without_query(request.url), "status": response.status,
                                  "seconds": round(response.seconds, 3), "at": time.time(), "size": len(response.body)})
        if self._jar and self._jar.take(response.url or request.url, response.cookies, time.time()):
            self._changed(self._jar.cookies)
        if not 300 <= response.status < 400:
            self._answered(request.method, request.url, response.status, response.body, request.body)

    def _answered(self, method: str, url: str, status: int, body: bytes, sent: bytes | None = None) -> None:
        if self._answers is not None:
            address, _, asked = url.partition("?")  # sem o que nós pusemos para assinar: quem repete a busca não tem a chave
            kept = "&".join(one for one in asked.split("&") if urllib.parse.unquote_plus(one.partition("=")[0]) not in self._params)
            self._answers = [*self._answers[1 - ANSWERS:], {"method": method, "url": address + (f"?{kept}" if kept else ""), "status": status,
                                                            "body": body[: BIGGEST + 1], "sent": sent if sent and len(sent) <= BIGGEST else None}]

    def _changed(self, found: list[dict[str, Any]]) -> None:
        """Os cookies como o site os deixou. O valor novo é tão secreto quanto o que a conexão tinha."""
        assert self._jar
        from racky.connect import auth  # só um site com login paga por abrir isto
        self._jar.cookies, self._moved = found, True
        for value in (one["value"] for one in found if auth.secret(one) and one["value"] not in self._hide):
            self._hide += {value, urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), value.replace("/", "\\/")}

    def _window(self, found: list[dict[str, Any]]) -> None:
        """Os cookies de um navegador na hora em que ele fecha. Se não couberem todos no cofre, ficam os que já existiam."""
        if self._jar is None:
            return
        known = {(one["name"], one["domain"], one["path"]) for one in self._jar.cookies}
        kept = sorted(cookies.reaching(found, self._hosts), key=lambda one: (one["name"], one["domain"], one["path"]) not in known)
        while len(json.dumps(kept)) > cookies.MOST:
            kept.pop()
        if kept != self._jar.cookies:
            self._changed(kept)

    def _left(self) -> dict[str, Any]:
        """O que vai na última mensagem."""
        moved = {"cookies": self._jar.cookies} if self._jar and self._moved else {}
        return {**moved, **({"answers": [_answer(one) for one in self._answers]} if self._answers else {})}

    def _sleep(self, seconds: float) -> None:
        if time.time() + seconds > self.deadline:
            raise Retry("The app asked to wait.", seconds)
        time.sleep(seconds)

    def _take_log(self) -> list[dict[str, Any]]:
        taken, self._log = self._log, []
        return taken


class Event:
    """Um evento que chegou (webhook ou e-mail). `body` é o JSON quando dá, senão o texto."""

    def __init__(self, data: Mapping[str, Any]):
        self.id: str = data.get("id") or ""
        self.type: str = data.get("type") or ""
        self.at: float = data.get("at") or 0.0
        self.headers: dict[str, str] = {name.lower(): value for name, value in (data.get("headers") or {}).items()}
        self.query: dict[str, str] = dict(data.get("query") or {})
        self.body: Any = data.get("body")
        self.test: bool = bool(data.get("test"))


def fill(template: str, row: Mapping[str, Any]) -> str:
    from racky import clean  # só quem escreve um texto paga por abrir isto
    return _HOLE.sub(lambda hole: clean.show(row.get(hole[1]), hole[2]), template)


def unsigned(text: str) -> str:
    """Sem o que parece credencial, mesmo a que não é da conexão: um conector pode pedir um token no meio do trabalho."""
    for private in _PRIVATE:
        text = private.sub(r"\1••••", text)
    return text


def _answer(one: dict[str, Any]) -> dict[str, Any]:
    body, sent = one["body"], one.pop("sent")
    text = unsigned(body[:BIGGEST].decode("utf-8", "replace"))
    found = {**one, "url": unsigned(one["url"]), "body": _json(text)}
    if len(body) > BIGGEST:
        found["cut"] = True
    if sent:
        found["sent"] = _json(unsigned(sent.decode("utf-8", "replace")))
    return found


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


def hosts(job: Mapping[str, Any]) -> list[str]:
    """Os endereços deste pedido. Com uma conexão, os buracos só se enchem com os campos dela: um agente escreve `config`, e a chave da pessoa
    iria para onde ele quisesse."""
    config = (job.get("node") or {}).get("config") or {}
    fields = (job.get("access") or {}).get("values") or {}
    try:
        return [http.fill_host(host, fields if job.get("connection") else {**config, **fields}) for host in job.get("hosts") or ()]
    except ValueError as error:
        raise Stop(str(error)) from None


_keeping: dict[str, list[dict[str, Any]]] = {}  # arquivo → linhas já lidas: ele nunca muda, o nome traz a versão


def kept(file: str) -> list[dict[str, Any]]:
    """As linhas de uma fonte com `keep`, no formato de `values.encode`, em gzip. Cada chamada recebe linhas novas: o passo pode mexer nelas."""
    found = _keeping.get(file)
    if found is None:
        found = values.decode(json.loads(gzip.decompress(Path(file).read_bytes())))
        while len(_keeping) >= 8:
            _keeping.pop(next(iter(_keeping)))
        _keeping[file] = found
    return [dict(row) for row in found]


# Código de fora ------------------------------------------------------------------------------------------------------------------
_CODE = "racky_code_"
_modules: dict[tuple[str, int, int], types.ModuleType] = {}
_loading = threading.Lock()


def _module(folder: str, file: str) -> types.ModuleType:
    root = Path(folder).resolve()
    path = (root / file).resolve()
    if root not in path.parents or not path.is_file():
        raise Stop(f"{file} does not exist.")
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _loading:
        found = _modules.get(key)
        if found is None:
            name = _CODE + re.sub(r"\W", "_", str(path))
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise Stop(f"{file} is not a Python file.")
            found = importlib.util.module_from_spec(spec)
            sys.modules[name] = found
            try:
                spec.loader.exec_module(found)
            except BaseException:
                sys.modules.pop(name, None)
                raise
            _modules[key] = found
    return found


_helpers: dict[Path, dict[str, tuple[types.ModuleType, float]]] = {}  # pasta → nome → (arquivo auxiliar já aberto, quando ele mudou por último)


@contextlib.contextmanager
def _home(job: Mapping[str, Any]) -> Iterator[None]:
    """Enquanto o código desta pasta roda, `import helpers` acha o arquivo auxiliar DELA. Dois conectores podem ter um `helpers.py`, e o de uma versão
    nova não pode ser o da antiga: o Python guarda por nome e entregaria o primeiro a todos. Vale também para um `import` dentro da função, que só
    acontece na chamada. Os pacotes de fora ficam abertos: muitos não aceitam abrir duas vezes."""
    if not job.get("folder"):
        yield
        return
    root = Path(job["folder"]).resolve()
    mine = _helpers.setdefault(root, {})
    if any(_changed(module) != at for module, at in mine.values()):  # alguém está escrevendo este código agora: quem o importou também abre de novo
        mine.clear()
        for key in [key for key in _modules if root in Path(key[0]).parents]:
            del _modules[key]
    paths = [str((root / str(job.get("file") or "")).parent), str(root), *([str(Path(job["packages"]).resolve())] if job.get("packages") else [])]
    sys.path[:0] = paths
    known = set(sys.modules)
    sys.modules.update({name: module for name, (module, _) in mine.items()})
    try:
        yield
    finally:
        for path in paths:
            with contextlib.suppress(ValueError):
                sys.path.remove(path)
        for name in set(sys.modules) - known:
            module = sys.modules[name]
            where = getattr(module, "__file__", None) or next(iter(getattr(module, "__path__", ())), None)
            parents = Path(where).resolve().parents if where and not name.startswith(_CODE) else ()
            if root in parents and root / PACKAGES not in parents:
                mine[name] = sys.modules.pop(name), _changed(module)


def _changed(module: types.ModuleType) -> float:
    try:
        return Path(getattr(module, "__file__", None) or "").stat().st_mtime
    except OSError:
        return 0.0


def _function(job: Mapping[str, Any], name: str, *, needed: bool = True):
    found = getattr(_module(job["folder"], job["file"]), name, None)
    if not callable(found):
        if needed:
            raise Stop(f'{job["file"]} has no function called "{name}".')
        return None
    return found


def _call(function: Any, *arguments: Any) -> Any:
    """Chama com os argumentos que a função aceita: `ctx` pode ficar de fora."""
    accepts = [p for p in inspect.signature(function).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return function(*arguments[: len(accepts)])


def _tables(given: Any, job: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """O que um conector entrega: `{"orders": [...]}`, ou só a lista quando ele tem uma tabela."""
    if given is None:
        return {}
    if not isinstance(given, Mapping) or not all(isinstance(rows, (list, tuple)) for rows in given.values()):
        gives = list(job.get("gives") or ())
        if len(gives) != 1:
            raise Stop(f'Return {{"table": [rows]}}. Tables of this connector: {", ".join(gives) or "none"}.')
        given = {gives[0]: list(given) if isinstance(given, (list, tuple)) else [given]}
    known = job.get("gives")
    for name, rows in given.items():
        if known and name not in known:
            raise Stop(f'"{name}" is not in "gives" of connector.json.')
        if not all(isinstance(row, Mapping) for row in rows):
            raise Stop(f'Every row of "{name}" must be an object.')
    return {name: values.encode(rows) for name, rows in given.items() if rows}


def _fetch(job: Mapping[str, Any], ctx: Context) -> Iterator[dict[str, Any]]:
    given = _call(_function(job, job.get("function") or "fetch"), ctx)
    pages = given if inspect.isgenerator(given) or isinstance(given, Iterator) else iter([given])
    loose: list[Any] = []
    try:
        for page in pages:
            if isinstance(page, Mapping) and not all(isinstance(v, (list, tuple)) for v in page.values()):
                loose.append(page)  # entregou linha por linha
                if len(loose) < PAGE:
                    continue
                page, loose = loose, []
            yield from ctx._take_log()
            yield {"page": {"tables": _tables(page, job), "cursor": values.plain(ctx.cursor), "requests": ctx.requests}}
            ctx.requests = []
    finally:
        if inspect.isgenerator(given):
            given.close()
    if loose:
        yield {"page": {"tables": _tables(loose, job), "cursor": values.plain(ctx.cursor), "requests": ctx.requests}}
        ctx.requests = []


def _step(job: Mapping[str, Any], ctx: Context) -> dict[str, Any]:
    """`def clean(row, ctx)` trata uma linha: devolve a linha, None para tirar, ou uma lista. `def join(rows, ctx)` trata todas."""
    function = _function(job, job["function"])
    names = list(inspect.signature(function).parameters)
    rows = values.decode(job.get("batch") or {})
    if not names or names[0] not in ("row", "rows"):
        raise Stop(f'The first argument of {job["function"]} must be "row" (one at a time) or "rows" (all of them).')
    if names[0] == "row":
        done, same = [], set[str]()
        for row in rows:
            marks = {name: row[name] for name in values.MARKS if name in row}
            ctx._row = dict(marks)
            try:
                given = _call(function, row, ctx)
            except (Stop, Retry, SignIn, http.HTTPError, http.Unreachable):
                raise
            except Exception as error:
                error.row = {name: value for name, value in row.items() if name not in values.MARKS}  # para mostrar qual linha quebrou
                raise
            for one in [given] if isinstance(given, Mapping) else given or ():
                if not isinstance(one, Mapping):
                    raise Stop(f'{job["function"]} must return a row, a list of rows or None.')
                if ctx.looked and "_source" not in one:   # contada com as linhas guardadas: é a palavra do passo, seja quem for que o acordou
                    if job.get("once"):   # cem preços refazem os mesmos pedidos, e só chegam a tabelas: basta uma vez
                        if (text := values.dumps(one)) in same:
                            continue
                        same.add(text)
                    done.append({"_trace": marks.get("_trace", []), "_source": job["node"]["id"], **one})
                else:
                    done.append({**marks, **one})
        return _with_dates(done, ctx)
    given = _call(function, rows, ctx)
    done = [dict(row) for row in given or ()]
    everyone = list(dict.fromkeys(itertools.chain.from_iterable(row.get("_trace") or () for row in rows)))[:5]
    for row in done:
        row.setdefault("_trace", everyone)
    return _with_dates(done, ctx)


def _with_dates(rows: list[dict[str, Any]], ctx: Context) -> dict[str, Any]:
    return {**values.encode(rows), **({"again": ctx.asked} if ctx.asked else {})}


def _moment(when: Any, zone: dt.tzinfo) -> float | None:
    """A hora de `ctx.again`, com a mesma conta dos avisos; None quando não há hora."""
    if when in (None, ""):
        return None
    try:
        if isinstance(when, (int, float)) and not isinstance(when, bool):  # `ctx.now + 3600`
            return dt.datetime.fromtimestamp(when, dt.timezone.utc).timestamp()
        return checks.due([{"rule": "passed", "field": "when"}], {"when": when}, str(zone))
    except OverflowError:
        return None
    except (ValueError, TypeError):
        raise Stop(f"ctx.again needs a date or a time, and got {str(when)[:60]!r}.") from None


def execute(job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Faz um pedido e entrega as mensagens. Nunca lança por culpa do código de fora: isso vira `{"error": ...}`.

    Linha, log e erro saem sem os valores de `access.hide`: um conector que imprime o cabeçalho não põe a chave da pessoa na tela nem no banco.
    Quem lê pode desistir no meio: cada `closing` daqui para dentro fecha o de baixo na hora, até o `with` do conector. Contar com o Python para isso
    não basta: o navegador guarda os quadros de quem o chamou, e ficaria aberto."""
    hide = list((job.get("access") or {}).get("hide") or ())  # cresce no meio do trabalho, quando um site troca os cookies
    with contextlib.closing(_execute(job, hide)) as messages:
        for message in messages:
            last = message.get("done") or message.get("error") or {}
            moved = {"cookies": last.pop("cookies")} if "cookies" in last else {}
            secrets = sorted((text for text in hide if len(text) >= HIDE), key=len, reverse=True)
            message = _covered(message, secrets) if secrets else message
            if moved:
                (message.get("done") or message["error"]).update(moved)
            yield message


def _covered(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            if secret in value:
                value = value.replace(secret, "••••")
        return value
    if isinstance(value, Mapping):
        return {name: _covered(one, secrets) for name, one in value.items()}
    return [_covered(one, secrets) for one in value] if isinstance(value, (list, tuple)) else value


def _execute(job: Mapping[str, Any], hide: list[str]) -> Iterator[dict[str, Any]]:
    started = time.monotonic()
    said = _Said()
    ctx: Context | None = None
    try:
        ctx = Context(job, hide)
        what = job["do"]
        with contextlib.redirect_stdout(said), _home(job):
            if what == "fetch":
                with contextlib.closing(_fetch(job, ctx)) as messages:
                    for message in messages:
                        yield from said.take()
                        yield message
            elif what == "rows":
                yield {"value": _tables(_call(_function(job, job.get("function") or "rows"), ctx, ctx.event), job)}
            elif what in ("step", "check"):
                yield {"value": _step(job, ctx)}
            elif what in ("write", "prepare", "read", "count", "register", "unregister", "test"):
                given = [ctx]
                if what == "write":
                    given.append(values.decode(job.get("batch") or {}))
                elif what == "read":
                    given.append(int(job.get("limit") or 50))
                elif what in ("register", "unregister"):
                    given.append(job.get("address") if what == "register" else job.get("registered"))
                found = _call(_function(job, job.get("function") or what), *given)
                yield {"value": values.encode(found or ()) if what == "read" else values.plain(found)}
            else:
                raise Stop(f'"{what}" is not something a connector does.')
        yield from said.take()
        yield from ctx._take_log()
        if ctx._dropped:
            yield {"log": f"{ctx._dropped} more log lines were left out.", "level": "warn", "at": time.time()}
        yield {"done": {"seconds": round(time.monotonic() - started, 3), "requests": ctx.requests, **ctx._left()}}
    except GeneratorExit:
        raise
    except BaseException as error:
        yield from said.take()
        if ctx:
            yield from ctx._take_log()
        yield {"error": {**explain(error, job, ctx), **(ctx._left() if ctx else {})}}
    finally:
        if ctx:
            ctx.http.close()


def explain(error: BaseException, job: Mapping[str, Any], ctx: Context | None = None) -> dict[str, Any]:
    """O que deu errado, onde, e se adianta tentar de novo."""
    kind, after, text = "bug", None, str(error) or type(error).__name__
    if isinstance(error, Stop):
        kind = "stop"
    elif isinstance(error, SignIn):
        kind = "sign_in"
    elif isinstance(error, Retry):
        kind, after = "retry", error.after
    elif isinstance(error, http.HTTPError):
        if error.status == 401:
            kind = "sign_in"
        elif error.status in http.RETRY:
            kind, after = "retry", error.retry_after
        said = error.body[:300].decode("utf-8", "replace").strip()
        text = f"{error}{': ' + said if said and not said.startswith('<') else ''}"
    elif isinstance(error, (http.Unreachable, TimeoutError, ConnectionError)):
        kind = "retry"
    elif isinstance(error, MemoryError):
        text = "This step ran out of memory."
    elif not isinstance(error, (SystemExit, KeyboardInterrupt)):
        text = f"{type(error).__name__}: {text}"
    found: dict[str, Any] = {"kind": kind, "text": text[:1000], "after": after, "requests": ctx.requests if ctx else []}
    root = str(Path(job.get("folder") or "/nowhere").resolve())
    for frame in reversed(traceback.extract_tb(error.__traceback__)):
        if frame.filename.startswith(root + "/"):
            found |= {"file": frame.filename[len(root) + 1:], "line": frame.lineno, "code": (frame.line or "")[:300]}
            break
    if isinstance(error, SyntaxError) and error.filename and error.filename.startswith(root):
        found |= {"file": error.filename[len(root) + 1:], "line": error.lineno, "code": (error.text or "").strip()[:300]}
    if kind == "bug":
        found["trace"] = "".join(traceback.format_exception(error))[-4000:].replace(root + "/", "")
        if getattr(error, "row", None) is not None:
            found["row"] = values.plain(error.row)
    return found


class _Said(io.TextIOBase):
    """`print` no código de fora vira log, linha por linha."""

    def __init__(self) -> None:
        self._text = ""
        self._count = 0

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if self._count < MAX_LOG:
            self._text += text[:10_000]
        return len(text)

    def take(self) -> list[dict[str, Any]]:
        lines, self._text = self._text.splitlines(), ""
        self._count += len(lines)
        return [{"log": line[:2000], "level": "info", "at": time.time()} for line in lines if line.strip()]


class InProcess:
    """`Code` para a nuvem: a própria função isola um pipeline do outro."""

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        yield from execute(json.loads(json.dumps(job, default=values.plain)))


def main() -> None:
    """Dentro do sandbox do Mac: um pedido por linha na entrada, mensagens por linha na saída. `{"end": true}` fecha cada pedido."""
    out, sys.stdout = sys.stdout, sys.stderr
    for line in sys.stdin:
        for message in execute(json.loads(line)):
            out.write(values.dumps(message) + "\n")
            out.flush()
        out.write('{"end":true}\n')
        out.flush()


if __name__ == "__main__":
    main()
