"""Respostas guardadas no lugar da rede, dentro do processo preso: é assim que um conector roda sem login e sem internet.

`write` prepara uma cópia da pasta do conector com mais dois arquivos, e o worker chama `fetch` e `test` de lá. O `ctx.http` de sempre continua
igual (assina, tenta de novo, conta os pedidos): só a última volta, a que iria para a rede, é respondida pelo arquivo.
Uma chamada: {"method", "url", "sent"?, "status", "headers"?, "body"}. Todo parâmetro tem de ser igual, `"*"` vale qualquer um, e `sent` confere só
as partes que ele diz. Chamadas iguais respondem na ordem do arquivo, e a última delas continua respondendo.
"""

from __future__ import annotations

import json
import shutil
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from racky import http
from racky.engine.worker import Context, Stop

FILE, CALLS = "racky_replay.py", "racky_replay.json"
MOST = 50             # pedidos de uma leitura
MISSING = "is not in samples/calls.json"
SPENT = "There is no other answer kept for this."   # acabaram as páginas guardadas; não é culpa do código
_CODE = '''"""Escrito pelo Racky para uma prova: some no fim dela."""

import connector
from racky.repair import replay


def _with(ctx, name):
    replay.answer(ctx, __file__)
    return getattr(connector, name)(ctx)


def fetch(ctx):
    return _with(ctx, "fetch")


def test(ctx):
    return _with(ctx, "test")
'''


def write(source: Path, folder: Path, calls: Sequence[Mapping[str, Any]], hosts: Iterable[str], *, loose: bool = False) -> None:
    """`source`: a pasta do conector. `folder`: a cópia, que ainda não existe. Um link simbólico não é seguido: vira um link para lugar nenhum.

    `loose`: `calls` são as últimas respostas de verdade, e não a conversa inteira. Quem pede no mesmo endereço com outros parâmetros (a primeira página,
    ou sem o cursor daquele dia) recebe a próxima que ainda não foi usada."""
    shutil.copytree(source, folder, symlinks=True, ignore=shutil.ignore_patterns("samples", "__pycache__", FILE, CALLS))
    (folder / FILE).write_text(_CODE, "utf-8")
    (folder / CALLS).write_text(json.dumps({"calls": list(calls), "hosts": list(hosts), "loose": loose}), "utf-8")


def answer(ctx: Context, file: str) -> None:
    """Dentro do processo preso: daqui em diante quem responde a `ctx.http` é o arquivo."""
    kept = json.loads(Path(file).with_name(CALLS).read_text("utf-8"))
    ctx._hosts = kept["hosts"]
    client = _Client(kept["calls"], kept.get("loose", False), auth=ctx._sign, sleep=lambda seconds: None)

    def note(request: http.Request, response: http.Response) -> None:
        ctx._note(request, response)
        if ctx.requests:       # o endereço inteiro: aqui ninguém tem chave, e é nele que se vê se o conserto pede menos
            ctx.requests[-1] |= {"asked": request.url[:2000], "exact": client.exact}
    client.on_answer = note
    ctx.http = client


class _Client(http.Client):
    def __init__(self, calls: Sequence[Mapping[str, Any]], loose: bool, **options: Any):
        super().__init__(**options)
        self._calls, self._loose, self._used, self._asked = calls, loose, set[int](), 0
        self.exact = True      # a última resposta era mesmo deste pedido

    def _send(self, request: http.Request, timeout: float) -> http.Response:
        self._asked += 1
        if self._asked > MOST:
            raise Stop(f"This made more than {MOST} requests. It may never stop: end when the answer says there is no other page.")
        same = [at for at, call in enumerate(self._calls) if _same(request, call)]
        self.exact = bool(same)
        if not same and self._loose and (near := [at for at, call in enumerate(self._calls) if _near(request, call)]):
            same = [at for at in near if at not in self._used]
            if not same:
                raise Stop(SPENT)
        if not same:
            raise Stop(_missing(request, self._calls))
        at = next((one for one in same if one not in self._used), same[-1])
        self._used.add(at)
        call = self._calls[at]
        body, headers = call.get("body"), {str(name).lower(): str(value) for name, value in (call.get("headers") or {}).items()}
        text = body if isinstance(body, str) else "" if body is None else json.dumps(body, ensure_ascii=False)
        headers.setdefault("content-type", "text/html; charset=utf-8" if isinstance(body, str) else "application/json")
        return http.Response(int(call["status"]), headers, text.encode(), request.url)


def _same(request: http.Request, call: Mapping[str, Any]) -> bool:
    if request.method != str(call["method"]).upper():
        return False
    (here, asked), (there, wanted) = _split(request.url), _split(call["url"])
    if here != there or sorted(asked) != sorted(wanted):
        return False
    if any(value != "*" and value not in asked[name] for name, values in wanted.items() for value in values) or \
            any(len(asked[name]) != len(values) for name, values in wanted.items()):
        return False
    return "sent" not in call or _within(call["sent"], _body(request))


def _near(request: http.Request, call: Mapping[str, Any]) -> bool:
    return request.method == str(call["method"]).upper() and _split(request.url)[0] == _split(call["url"])[0]


def _split(url: str) -> tuple[tuple[str, str, str], dict[str, list[str]]]:
    parts = urllib.parse.urlsplit(url)
    return (parts.scheme, parts.netloc.lower(), urllib.parse.unquote(parts.path) or "/"), urllib.parse.parse_qs(parts.query, keep_blank_values=True)


def _body(request: http.Request) -> Any:
    text = request.body.decode("utf-8", "replace")
    if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        return dict(urllib.parse.parse_qsl(text, keep_blank_values=True))
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


def _within(part: Any, whole: Any) -> bool:
    if part == "*":
        return True
    if isinstance(part, dict):
        return isinstance(whole, dict) and all(name in whole and _within(value, whole[name]) for name, value in part.items())
    if isinstance(part, list):
        return isinstance(whole, list) and len(part) == len(whole) and all(map(_within, part, whole))
    return part == whole


def _missing(request: http.Request, calls: Sequence[Mapping[str, Any]]) -> str:
    """O pedido que não está no arquivo e, quando há um parecido, no que ele difere: quase sempre é um parâmetro."""
    place, asked = _split(request.url)
    said = f"{request.method} {_shown(request.url)} {MISSING}."
    near = next((call for call in calls if str(call["method"]).upper() == request.method and _split(call["url"])[0] == place), None)
    if near is None:
        return f"{said} Write that call there, with the answer the official docs show, or fix the address."
    wanted = _split(near["url"])[1]
    wrong = [f'{name} is "{", ".join(asked[name])[:60]}" and the file has "{", ".join(wanted[name])[:60]}"' if name in asked and name in wanted
             else f"the file has no {name}" if name in asked else f"the file also has {name}"
             for name in sorted(asked.keys() | wanted.keys()) if name not in asked or name not in wanted
             or ("*" not in wanted[name] and asked[name] != wanted[name])]
    differs = "; ".join(wrong) or 'the body is not what "sent" says'
    return f"{said} The closest call there differs: {differs}."


def _shown(url: str) -> str:
    return url if len(url) <= 300 else f"{url[:300]}..."
