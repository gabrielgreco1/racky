"""As fontes com `keep`: a linha atual de cada chave, que qualquer passo lê com `ctx.rows("<fonte>")`.

As linhas moram num arquivo por versão, `keep/<fonte>/<sorteio>.json.gz`, e `keep/<fonte>` no State diz qual vale: {"file", "rows", "at"}. Uma leitura do
State por linha custaria dólares por dia numa lista de 10.000 preços. Um arquivo nunca muda, então quem já leu um não lê de novo, e um evento de outra
fonte só lê a ficha.

O arquivo é o que o `worker` lê direto, no formato de `values.encode`, com mais {"keys": [[chave, hora], ...], "gone": {chave: hora}}: de quem é cada linha e
o que foi apagado há pouco, para um aviso atrasado não trazer de volta.
"""

from __future__ import annotations

import gzip
import json
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import model, values
from racky.engine.kit import DAY, KEEP, Kit
from racky.engine.rows import row_key
from racky.ports import ABSENT, Conflict

ROWS, SIZE = 200_000, 100 * 1024 * 1024  # o teto de uma fonte. O tamanho é o do JSON aberto, que é o que ocupa a memória
SPARE = DAY                              # segundos até apagar um arquivo que nenhuma ficha aponta: alguém pode estar gravando


class TooMany(Exception):
    pass


@dataclass(slots=True)
class _Kept:
    types: dict[str, str] = field(default_factory=dict)
    rows: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)  # chave → (hora do evento, a linha em JSON puro)
    gone: dict[str, float] = field(default_factory=dict)


class Keep:
    def __init__(self, kit: Kit, pipeline: Callable[[], model.Pipeline]):
        self._kit, self._pipeline = kit, pipeline
        self._ours: Path | None = None
        self._known: dict[str, tuple[str, _Kept]] = {}  # fonte → o arquivo que este processo leu ou gravou por último, já aberto
        self._one = threading.Lock()

    # Gravar --------------------------------------------------------------------------------------------------------------------------
    def take(self, node: model.Node, rows: Iterable[tuple[Mapping[str, Any], float, bool]]) -> None:
        """Junta estas linhas: (linha, hora, continua aqui). Ganha a mais nova de cada chave, pela hora do evento; a que foi apagada, ou que não cumpre
        mais o `when` da fonte, sai. Repetir não muda nada. Lança `TooMany`."""
        news = [(f"{row['_table']}:{row_key(values.plain(row[column]) for column in self.key(node, row['_table']))}", row, at, stays)
                for row, at, stays in rows]
        while news:
            doc = self._kit.state.get("keep", node.id)
            kept = self._open(node.id, doc.data["file"]) if doc else _Kept()
            if kept is None:
                continue  # outro gravou uma versão mais nova e apagou esta
            new = _joined(kept, news, self._kit.now())
            if new is None:
                return
            name = f"keep/{node.id}/{secrets.token_hex(12)}.json.gz"
            self._kit.files.put(name, _packed(new), type="application/gzip")
            try:
                self._kit.state.put("keep", node.id, {"file": name, "rows": len(new.rows), "at": self._kit.now()}, expect=doc.version if doc else ABSENT)
            except Conflict:  # chegou outra coisa no meio: junta de novo por cima dela
                self._kit.files.delete([name])
                continue
            self._known[node.id] = name, new
            if doc:
                self._kit.files.delete([doc.data["file"]])
            return

    def key(self, node: model.Node, table: str) -> tuple[str, ...]:
        """As colunas que dizem qual é cada linha: as do nó, ou as da tabela."""
        return node.key or tuple(self._pipeline().connectors[node.connector or ""].gives[table].get("key") or ())

    def _open(self, source: str, file: str) -> _Kept | None:
        name, kept = self._known.get(source, ("", None))
        if name != file:
            data = self._kit.files.get(file)
            if data is None:
                return None
            found = json.loads(gzip.decompress(data))
            kept = _Kept(found["types"], {key: (at, row) for (key, at), row in zip(found["keys"], found["rows"])}, found["gone"])
            self._known[source] = file, kept
        return kept

    # Ler -----------------------------------------------------------------------------------------------------------------------------
    def files(self, pipeline: model.Pipeline) -> dict[str, str]:
        """{fonte: arquivo deste computador com as linhas de agora}, para o pedido do `worker`."""
        return {node.id: str(self._file(node.id)) for node in pipeline.of("source") if node.keep}

    def _file(self, source: str) -> Path:
        with self._one:
            while True:
                doc = self._kit.state.get("keep", source)
                name = doc.data["file"] if doc else f"keep/{source}/none"
                here = self._folder() / name.replace("/", "~")
                if here.exists():
                    return here
                data = self._kit.files.get(name) if doc else _packed(_Kept())
                if data is None:
                    continue  # trocaram o arquivo entre a ficha e a leitura
                for old in here.parent.glob(f"keep~{source}~*"):  # no Mac há passos rodando ao mesmo tempo, e um deles pode abrir o de antes só no fim
                    if self._kit.place.name != "mac" or old.stat().st_mtime < time.time() - 3600:
                        old.unlink(missing_ok=True)
                part = here.with_name(f"{here.name}.{secrets.token_hex(4)}")
                part.write_bytes(data)
                part.replace(here)
                return here

    def _folder(self) -> Path:
        """`place.info["keep"]`: onde o Mac deixa o código preso ler."""
        given = self._kit.place.info.get("keep")
        if given:
            Path(given).mkdir(parents=True, exist_ok=True)
            return Path(given)
        if self._ours is None:
            self._ours = Path(tempfile.mkdtemp(prefix="racky-keep-"))
        return self._ours

    # Limpar --------------------------------------------------------------------------------------------------------------------------
    def tidy(self) -> None:
        """Os arquivos de quem morreu entre gravar e trocar a ficha."""
        used, after = {doc.data["file"] for doc in self._kit.state.list("keep", limit=1000)}, ""
        while files := self._kit.files.list("keep/", after=after):
            self._kit.files.delete([file.key for file in files if file.key not in used and file.modified < self._kit.now() - SPARE])
            after = files[-1].key

    def close(self) -> None:
        if self._ours:
            shutil.rmtree(self._ours, ignore_errors=True)


def _joined(kept: _Kept, news: list[tuple[str, Mapping[str, Any], float, bool]], now: float) -> _Kept | None:
    """O conjunto depois destas linhas, ou None quando nada mudou."""
    clean = values.encode({name: value for name, value in row.items() if name != "_trace"} for _, row, _, _ in news)
    rows, gone, changed = dict(kept.rows), dict(kept.gone), False
    for (key, row, at, stays), plain in zip(news, clean["rows"]):
        if at < max(rows[key][0] if key in rows else 0, gone.get(key, 0)):
            continue
        if stays and not row.get("_deleted"):
            changed |= rows.get(key) != (at, plain)
            rows[key] = at, plain
            changed |= gone.pop(key, None) is not None
        else:
            changed |= rows.pop(key, None) is not None or key not in gone
            gone[key] = at
    if not changed:
        return None
    types = {**kept.types, **{name: values.join_types(kept.types.get(name), kind) or kind for name, kind in clean["types"].items()}}
    mixed = [name for name, kind in types.items() if kind == "text" and {kept.types.get(name, kind), clean["types"].get(name, kind)} != {kind}]
    for _, row in rows.values() if mixed else ():  # uma coluna que era número e virou texto é texto em todas as linhas
        row |= {name: values.dumps(row[name]) for name in mixed if row.get(name) is not None and not isinstance(row[name], str)}
    return _Kept(types, rows, {key: at for key, at in gone.items() if at > now - KEEP})


def _packed(kept: _Kept) -> bytes:
    if len(kept.rows) > ROWS:
        raise TooMany
    data = values.dumps({"types": kept.types, "rows": [row for _, row in kept.rows.values()], "keys": [[key, at] for key, (at, _) in kept.rows.items()],
                         "gone": kept.gone}).encode("utf-8", "replace")
    if len(data) > SIZE:
        raise TooMany
    return gzip.compress(data, 6, mtime=0)
