"""Valores de uma linha: como viram JSON, como voltam, e que tipo de coluna cada um pede.

Entre processos, na fila e nos arquivos uma linha é JSON puro e o TIPO vai do lado (`types`), por coluna. Quem escreve um passo recebe
`Decimal`, `date` e `datetime` de verdade, nunca texto que parece número.
"""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import math
import tokenize
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

# Tipo de coluna: text, integer, decimal, boolean, date, time, json, bytes. É o que os destinos traduzem para o SQL deles.
TYPES = ("text", "integer", "decimal", "boolean", "date", "time", "json", "bytes")
MARKS = ("_source", "_table", "_at", "_trace")  # nossas, vão junto da linha e nunca viram coluna
MAX_ROW = 256 * 1024


def one_of(table: str) -> str:
    """O nome de uma linha desta tabela: "orders" → "order", "deliveries" → "delivery"; "" quando não dá para saber."""
    name = table.replace("_", " ")
    return "" if not name.endswith("s") or name.endswith("ss") else name[:-3] + "y" if name.endswith("ies") else name[:-1]


def disguised(code: bytes) -> bool:
    """O Python leria este arquivo de um jeito, e a pessoa de outro: uma linha que diz outra codificação faz de um comentário uma linha de código."""
    try:
        return tokenize.detect_encoding(io.BytesIO(code).readline)[0] not in ("utf-8", "utf-8-sig")
    except SyntaxError:
        return True


def type_of(value: Any) -> str | None:
    """O tipo de um valor; None quando ele é vazio (não diz nada sobre a coluna)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, (Decimal, float)):
        return "decimal"
    if isinstance(value, dt.datetime):
        return "time"
    if isinstance(value, dt.date):
        return "date"
    if isinstance(value, str):
        return "text"
    if isinstance(value, (bytes, bytearray)):
        return "bytes"
    if isinstance(value, (dict, list, tuple)):
        return "json"
    raise TypeError(f"a row cannot hold {type(value).__name__}")


def join_types(one: str | None, other: str | None) -> str | None:
    """O tipo que serve para os dois. Inteiro cabe em decimal, data cabe em hora; o resto vira texto."""
    if one == other or other is None:
        return one
    if one is None:
        return other
    pair = {one, other}
    if pair == {"integer", "decimal"}:
        return "decimal"
    if pair == {"date", "time"}:
        return "time"
    return "json" if "json" in pair else "text"


def plain(value: Any, *, cells: bool = False) -> Any:
    """Um valor pronto para JSON. Número com vírgula vira texto exato: 249.90 não pode virar 249.89999.

    `cells`: um float de dentro de um `json` continua número, porque lá não há tipo do lado que diga o que ele era (ver `encode`)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return format(Decimal(repr(value)), "f")
    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else None
    if isinstance(value, dt.datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
        return moment.astimezone(dt.timezone.utc).isoformat(timespec="microseconds" if moment.microsecond else "seconds").replace("+00:00", "Z")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(value).decode()
    if isinstance(value, Mapping):
        return {str(name): _cell(item) if cells else plain(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_cell(item) if cells else plain(item) for item in value]
    raise TypeError(f"a row cannot hold {type(value).__name__}")


def _cell(value: Any) -> Any:
    return value if isinstance(value, float) and math.isfinite(value) else plain(value, cells=True)


def rich(value: Any, type: str | None) -> Any:
    """O contrário de `plain`. Valor que não combina com o tipo volta como veio."""
    if type == "json":
        return plain(value)
    if value is None or type in (None, "text", "boolean", "integer"):
        return value
    try:
        if type == "decimal":
            return Decimal(str(value))
        if type == "time":
            return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if type == "date":
            return dt.date.fromisoformat(str(value))
        if type == "bytes":
            return base64.b64decode(value)
    except (ArithmeticError, ValueError):
        pass
    return value


def encode(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """`{"types": {...}, "rows": [...]}`, pronto para JSON. As marcas (`_source`, ...) passam sem tipo.

    A célula 2166.04 de uma planilha fica número no arquivo. Como texto, uma coluna com `"decimal": ","`, que lê o CSV do mesmo fornecedor, não a leria."""
    types: dict[str, str | None] = {}
    done = []
    for row in rows:
        for name, value in row.items():
            if name not in MARKS:
                types[name] = join_types(types.get(name), type_of(value))
        done.append({name: plain(value, cells=True) for name, value in row.items()})
    texts = [name for name, kind in types.items() if kind == "text"]
    for row in done:  # coluna que juntou número e texto vira texto em todas as linhas
        for name in texts:
            if row.get(name) is not None and not isinstance(row[name], str):
                row[name] = json.dumps(row[name]) if isinstance(row[name], (dict, list, bool)) else str(row[name])
    return {"types": {name: kind for name, kind in types.items() if kind}, "rows": done}


def decode(batch: Mapping[str, Any], *, cells: bool = False) -> list[dict[str, Any]]:
    """`cells`: com os números de dentro de um `json` ainda números, para quem vai limpar a linha. Todos os outros recebem texto exato."""
    types = batch.get("types") or {}
    return [{name: value if cells and types.get(name) == "json" else rich(value, types.get(name)) for name, value in row.items()}
            for row in batch.get("rows") or ()]


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=plain)


def lines(rows: Iterable[Any]) -> bytes:
    """JSON Lines."""
    return b"".join(dumps(row).encode() + b"\n" for row in rows)


def from_lines(data: bytes) -> list[Any]:
    return [json.loads(line) for line in data.splitlines() if line.strip()]
