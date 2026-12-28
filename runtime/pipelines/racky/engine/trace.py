"""O que chegou, guardado como chegou, e de onde veio cada linha.

`raw/<fonte>/<dia>/...` tem o aviso inteiro (`.json`) ou até 500 linhas de uma página que buscamos (`.jsonl`: a primeira linha do arquivo é
{"at", "types": {tabela: tipos}}, e cada uma das outras é [tabela, linha]). `trace/<chave>` = {"source", "method", "address" (sem query), "status",
"seconds", "at", "by", "file"}: um por arquivo. As linhas guardam só a chave.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from racky import model, values
from racky.engine.kit import KEEP, Kit, digest, pieces

LINES = 500  # linhas por arquivo, e por tarefa
APART = 0.001  # segundos entre um arquivo e o seguinte: o que vem depois na mesma resposta é mais novo, chegue na ordem que chegar


def key(file: str) -> str:
    """A chave sai do arquivo cru: quem tem um acha o outro."""
    return digest(file)


def event(kit: Kit, body: Mapping[str, Any]) -> dict[str, Any]:
    """Guarda um aviso inteiro, antes de qualquer conta, e devolve a mensagem sem o corpo: daqui para a frente ele está no arquivo."""
    whole = {name: value for name, value in body.items() if name not in ("t", "file")}
    kit.files.put(body["file"], values.dumps(whole).encode(), if_absent=True, type="application/json")
    _save(kit, body["source"], body["file"], body["got"], "", {"method": body["method"], "url": body["address"], "status": 200, "seconds": 0})
    return {name: value for name, value in body.items() if name != "body"}


def page(kit: Kit, source: model.Node, names: Iterator[str], at: float, given: Mapping[str, Any]) -> list[str]:
    """Guarda uma página de um `fetch` e devolve os arquivos. `at` é de ANTES de pedir a página: um aviso que chegou enquanto ela vinha é mais
    novo que ela. Cada arquivo é `APART` mais novo que o de antes."""
    head = {"types": {table: rows["types"] for table, rows in given["tables"].items()}}
    request = (given.get("requests") or [{"method": "", "url": source.title, "status": 200, "seconds": 0}])[-1]
    lines, files, now = rows_of(given), [], kit.now()
    for start in range(0, len(lines), LINES):
        files.append(next(names))
        kit.files.put(files[-1], b"".join(pieces([{**head, "at": at + APART * (len(files) - 1)}, *lines[start:start + LINES]])), type="application/x-ndjson")
        _save(kit, source.id, files[-1], now, kit.place.info.get("worker") or source.title, request)
    return files


def rows_of(page: Mapping[str, Any]) -> list[list[Any]]:
    return [[table, row] for table, rows in page["tables"].items() for row in rows["rows"]]


def _save(kit: Kit, source: str, file: str, at: float, by: str, request: Mapping[str, Any]) -> None:
    kit.state.put("trace", key(file), {"source": source, "method": request["method"], "address": request["url"], "status": request["status"],
                                       "seconds": request["seconds"], "at": at, "by": by, "file": file}, ttl=3 * KEEP)
