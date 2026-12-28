"""Chama o código de fora (conector, passo, conferência) e traz de volta o resultado ou um `Trouble`.

Aqui se monta o pedido do `worker`: a pasta, os endereços permitidos, o prazo e o acesso já pronto do app. Quem roda é `Code`: `InProcess` na
nuvem, um processo preso no Mac.
"""

from __future__ import annotations

import ast
import collections
import contextlib
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol

from racky import model, values
from racky.connect import auth, cookies
from racky.engine.kit import DAY, Kit, day, digest
from racky.engine.worker import PACKAGES, hosts
from racky.ports import PlaceError, Unavailable, newest_first_key

LOG_LINES = 2000  # por lote
EVIDENCE = {"page.png": "image/png", "page.html": "text/html", "requests.json": "application/json"}  # o que `browser.py` deixa quando falha
BIGGEST = 20 * 1024 * 1024  # bytes de cada um
SCRATCH = "racky-step-"  # o nome das pastas de rascunho; `start.sweep` apaga a de um passo que morreu no meio
DEATHS = 3        # vezes que o processo morreu com o mesmo trabalho na mão até ele ser separado


class Code(Protocol):
    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]: ...


class Trouble(Exception):
    """O que deu errado num nó. `kind`: retry, stop, sign_in, bug (vêm do `worker`), needed, check (do motor)."""

    def __init__(self, kind: str, text: str, *, after: float | None = None, **more: Any):
        super().__init__(text)
        self.kind, self.text, self.after = kind, text, after if after is None else min(after, DAY)  # veja `Kit.ahead`
        self.more = {name: value for name, value in more.items() if value}  # file, line, code, trace, row, title
        self.requests: list[dict[str, Any]] = []


def crashed(title: str = "") -> Trouble:
    return Trouble("crash", "The program stopped in the middle of this, more than once.", title=title)


class Hands:
    def __init__(self, kit: Kit, code: Code, pipeline: Callable[[], model.Pipeline]):
        self._kit, self._code, self._pipeline = kit, code, pipeline
        self._functions: dict[tuple[str, int], dict[str, str]] = {}
        self._dates: dict[Path, set[str]] = {}  # pasta → os nós dela que chamam `ctx.again`
        self._access: dict[tuple[str, str], tuple[float, dict[str, Any], str]] = {}  # (conexão, pasta do conector) → (até quando vale, acesso, token)
        self._refused: dict[str, str] = {}                                           # conexão → o token que o app recusou
        self._log: collections.deque[dict[str, Any]] = collections.deque()  # no Mac várias threads escrevem ao mesmo tempo

    def call(self, node: model.Node, do: str, deadline: float, **job: Any) -> Any:
        """O valor que a função devolveu."""
        value = None
        for message in self._run(node, do, deadline, job):
            value = message.get("value", value)
        return value

    def pages(self, node: model.Node, deadline: float, answers: list[Any] | None = None, **job: Any) -> Iterator[dict[str, Any]]:
        """As páginas de um `fetch`, na hora em que saem, só com as tabelas que este pipeline quer. `answers`: onde deixar, no fim, o que o app respondeu."""
        for message in self._run(node, "fetch", deadline, {**job, "answers": True if answers is not None else None}):
            if answers is not None and "answers" in message:
                answers[:] = message["answers"]
            elif "page" in message:
                page = message["page"]
                yield {**page, "tables": {table: rows for table, rows in page["tables"].items() if table in node.tables}}

    def step(self, node: model.Node, rows: list[dict[str, Any]], deadline: float, asked: list[Any] | None = None, **job: Any) -> list[tuple[dict[str, Any], int]]:
        """Cada linha que saiu, com o lugar da linha que entrou. Num passo que pede `rows` o que sai é de todas, e o lugar é sempre 0. `asked`: onde deixar o que
        ele marcou com `ctx.again`."""
        batch = values.encode({**row, "_trace": [str(at)]} for at, row in enumerate(rows))
        whole = self.takes(node) != "row"
        made = self.call(node, node.kind, deadline, batch=batch, **job) or {}
        if asked is not None:
            asked += made.get("again") or ()
        return [({name: value for name, value in row.items() if name != "_trace"}, 0 if whole else int(row["_trace"][0])) for row in values.decode(made)]

    def dates(self, node: model.Node) -> bool:
        """O código deste nó chama `ctx.again`?"""
        pipeline = self._pipeline()
        folder = pipeline.folder or Path()
        if folder not in self._dates:
            self._dates[folder] = dated(pipeline)
        return node.id in self._dates[folder]

    def takes(self, node: model.Node) -> str:
        """O nome do primeiro argumento da função de um passo: `row` ou `rows`."""
        return self._read(Path(self._pipeline().folder or ".") / (node.code or "")).get(_function(node), "rows")

    def good(self, node: model.Node, answers: list[Any]) -> None:
        """Guarda o que o app respondeu a uma busca ao vivo que deu certo: é com isso que um conserto compara. Com algo quebrado ficam as de antes."""
        after = ""
        try:
            while docs := self._kit.state.list("incident", after=after, limit=100):
                if any(doc.data["state"] == "open" for doc in docs):
                    return
                after = docs[-1].key
            self._put_answers(f"answers/{node.id}/", answers)
        except PlaceError as error:
            self.log(node.id, f"What {node.title} answered could not be kept: {error}", "warn")

    def has(self, connector: model.Connector, function: str) -> bool:
        return function in self._read(Path(connector.folder or ".") / "connector.py")

    def log(self, node: str, text: str, level: str = "info", **more: Any) -> None:
        if len(self._log) < LOG_LINES:
            self._log.append({"at": self._kit.now(), "node": node, "level": level, "text": text, **more})

    def save_log(self) -> None:
        """Um arquivo por trabalho, em `logs/<dia>/<mais novo primeiro>.jsonl`."""
        lines = []
        with contextlib.suppress(IndexError):  # até esvaziar: outra thread pode estar levando a outra metade
            while True:
                lines.append(self._log.popleft())
        if lines:
            now = self._kit.now()
            self._kit.files.put(f"logs/{day(now)}/{newest_first_key(now, digest(values.dumps(lines)))}.jsonl", values.lines(lines), type="application/x-ndjson")

    def forget_access(self) -> None:
        self._access.clear()
        self._refused.clear()

    def _run(self, node: model.Node, do: str, deadline: float, more: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Faz o pedido. Um app pode matar o token antes do prazo: antes de chamar a pessoa, troca o token e tenta mais uma vez."""
        refused = said = False
        while True:
            try:
                for message in self._once(node, do, deadline, more):
                    said = True
                    yield message
                return
            except Trouble as trouble:
                _, _, token = self._access.pop(self._held(node), (0.0, {}, ""))
                if trouble.kind != "sign_in" or refused or not token:
                    raise
                self._refused[node.connection or ""] = token
                refused = True
                if said:
                    raise Trouble("retry", trouble.text, after=1) from None  # já saiu página: quem chamou continua do cursor

    def _once(self, node: model.Node, do: str, deadline: float, more: dict[str, Any]) -> Iterator[dict[str, Any]]:
        now = self._kit.now()
        with tempfile.TemporaryDirectory(prefix=SCRATCH) as scratch:
            job = {"do": do, "node": {"id": node.id, "config": dict(node.config)}, "now": now, "zone": self._pipeline().zone, "day": self._kit.day(),
                   "deadline": min(deadline, now + node.timeout), "scratch": scratch,
                   **self._where(node), **{name: value for name, value in more.items() if value is not None}}
            if "address" in job:  # quem tem a chave manda avisos falsos, e o app pode repetir o endereço inteiro na mensagem de erro
                job["access"] = {**job["access"], "hide": [*job["access"].get("hide", ()), job["address"].rpartition("/")[2]]}
            for message in self._code.run(job):
                if "log" in message:
                    self.log(node.id, message["log"], message.get("level", "info"), **({"run": job["run"]} if job.get("run") else {}))
                elif "error" in message:
                    self._left(node, job, message["error"])
                    self._evidence(node, job)
                    raise _trouble(message["error"])
                elif "done" in message:
                    self._left(node, job, message["done"])
                    if job.get("answers"):
                        yield {"answers": message["done"].get("answers") or []}
                else:
                    yield message

    def _left(self, node: model.Node, job: Mapping[str, Any], last: Mapping[str, Any]) -> None:
        """O que a última mensagem traz para guardar. Nada daqui muda o que o trabalho fez: se o lugar falhar agora, fica dito no log e segue."""
        try:
            if "cookies" in last and node.connection:
                auth.remember(node.connection, self._kit.secrets, job["access"]["cookies"], cookies.reaching(last["cookies"], hosts(job)))
                for held in [one for one in self._access if one[0] == node.connection]:
                    self._access.pop(held, None)
            if job.get("run") and (answers := last.get("answers")):
                self._put_answers(f"runs/{job['run']}/{node.id}/answers/", answers)
        except PlaceError as error:
            self.log(node.id, f"What {node.title} answered could not be kept: {error}", "warn")

    def _put_answers(self, folder: str, answers: list[Any]) -> None:
        """No lugar das que estavam ali."""
        names = [f"{folder}{number}.json" for number in range(1, len(answers) + 1)]
        for name, answer in zip(names, answers):
            self._kit.files.put(name, values.dumps(answer).encode(), type="application/json")
        self._kit.files.delete([file.key for file in self._kit.files.list(folder) if file.key not in names])

    def _evidence(self, node: model.Node, job: Mapping[str, Any]) -> None:
        """A foto, o HTML e os pedidos de uma visita que deu errado vão para a corrida antes de o rascunho sumir. Quem escreveu ali pode ter sido o código
        de fora: um atalho para outro arquivo deste Mac não é seguido."""
        if not job.get("run"):
            return
        with contextlib.suppress(OSError, PlaceError):
            folder = os.open(Path(job["scratch"]) / "evidence", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for name, type in EVIDENCE.items():
                    with contextlib.suppress(FileNotFoundError), open(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb") as file:
                        if stat.S_ISREG(os.fstat(file.fileno()).st_mode) and len(data := file.read(BIGGEST + 1)) <= BIGGEST:
                            self._kit.files.put(f"runs/{job['run']}/{node.id}/evidence/{name}", data, type=type)
            finally:
                os.close(folder)

    def _where(self, node: model.Node) -> dict[str, Any]:
        pipeline = self._pipeline()
        packages = Path(pipeline.folder or ".") / PACKAGES
        here = {"packages": str(packages)} if packages.is_dir() else {}
        if node.connector is None:
            return {**here, "folder": str(pipeline.folder), "file": node.code, "function": _function(node)}
        connector = pipeline.connectors[node.connector]
        return {**here, "folder": str(connector.folder), "file": "connector.py", "app": connector.app, "hosts": list(connector.hosts),
                "gives": dict(connector.gives), "tables": list(node.tables), "connection": node.connection, "access": self._allow(node, connector)}

    def _held(self, node: model.Node) -> tuple[str, str]:
        """Pela pasta, e não pelo nome do app: a versão nova de um conector pode mandar para outro endereço, e aí o sim da pessoa é conferido de novo."""
        return node.connection or "", str(self._pipeline().connectors[node.connector].folder) if node.connector else ""

    def _allow(self, node: model.Node, connector: model.Connector) -> dict[str, Any]:
        """O acesso pronto daquele app, sem o token de renovação. Vale por alguns minutos na memória."""
        connection = node.connection
        if connection is None:
            return {}
        now = self._kit.now()
        until, access, _ = self._access.get(self._held(node), (0.0, {}, ""))
        if until <= now:
            try:
                doc = auth.fresh(connection, self._kit.secrets, self._kit.state, now, refused=self._refused.get(connection, ""))
                access = {**auth.access(connector, doc, self._pipeline().name), "agent": doc.get("agent") or ""}  # o site conhece o navegador da pessoa
            except auth.SignInAgain as error:
                raise Trouble("sign_in", str(error)) from None
            except Unavailable as error:
                raise Trouble("retry", str(error), after=error.retry_after) from None
            until = min(now + 300, (access["expires_at"] or now + 600) - 300)
            self._access[self._held(node)] = until, access, doc.get("access_token") or ""
        return {name: access[name] for name in ("headers", "params", "values", "cookies", "agent", "hide")}

    def _read(self, file: Path) -> dict[str, str]:
        """As funções de um arquivo e o primeiro argumento de cada uma, sem rodar o arquivo."""
        try:
            key = (str(file), file.stat().st_mtime_ns)
            if key not in self._functions:
                tree = ast.parse(file.read_bytes())
                self._functions[key] = {item.name: next((one.arg for one in (*item.args.posonlyargs, *item.args.args)), "")
                                        for item in tree.body if isinstance(item, ast.FunctionDef)}
        except (OSError, SyntaxError):
            return {}  # quem roda o arquivo dá o erro completo, com a linha
        return self._functions[key]


def dated(pipeline: model.Pipeline) -> set[str]:
    """Os nós cujo código chama `ctx.again`. Conta também o arquivo auxiliar que qualquer um pode usar: o que não é de nó nenhum."""
    folder = pipeline.folder
    if folder is None:
        return set()
    files = {str(file.relative_to(folder)) for file in folder.rglob("*.py")
             if file.relative_to(folder).parts[0] not in ("connectors", "tests", PACKAGES) and re.search(rb"\.again\b", file.read_bytes())}
    shared = files - {node.code for node in pipeline.nodes if node.code}
    return {node.id for node in pipeline.nodes if node.code and (shared or node.code in files)}


def hurried(begun: float, deadline: float, now: float) -> bool:
    """Uma busca que acabou agora parou porque o tempo ia acabar? É a mesma conta de `ctx.hurry`: na dúvida pergunta-se de novo, do cursor."""
    return now > deadline - max(10.0, (deadline - begun) * 0.15)


def _function(node: model.Node) -> str:
    return node.function or node.id.replace("-", "_")


def _trouble(error: Mapping[str, Any]) -> Trouble:
    found = Trouble(error["kind"], error["text"], after=error.get("after"), **{name: error.get(name) for name in ("file", "line", "code", "trace", "row")})
    found.requests = error.get("requests") or []
    return found


def isolate(rows: list[Any], do: Callable[[list[Any]], Iterable[Any]], split: Callable[[Trouble], bool], *,
            hopeless: int | None = None) -> tuple[list[Any], list[tuple[Any, Trouble]]]:
    """Faz `do` com todas as linhas juntas. Se der errado, vai dividindo ao meio até achar quem estraga: uma linha ruim não leva as boas junto.

    `split` diz se aquele erro pode ser culpa de uma linha. Os pedaços são tentados por tamanho, do maior para o menor, então `hopeless`
    erros sem nenhum acerto querem dizer que o quebrado não são as linhas: aí o erro sobe, e nada é dado como ruim.
    """
    done: list[tuple[int, list[Any]]] = []
    bad: list[tuple[Any, Trouble]] = []
    waiting, wrong = collections.deque([(0, rows)]), 0
    while waiting:
        start, some = waiting.popleft()
        try:
            done.append((start, list(do(some))))
        except Trouble as trouble:
            wrong += 1
            if hopeless and wrong >= hopeless and not done:
                raise
            if len(some) == 1 or not split(trouble):
                bad += [(row, trouble) for row in some]
            else:
                half = len(some) // 2
                waiting += [(start, some[:half]), (start + half, some[half:])]
    return [one for _, part in sorted(done, key=lambda each: each[0]) for one in part], bad
