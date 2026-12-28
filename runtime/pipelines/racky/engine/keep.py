"""As fontes com `keep`: a linha atual de cada chave, que qualquer passo lê com `ctx.rows("<fonte>")`.

As linhas moram num arquivo por versão, `keep/<fonte>/<sorteio>.json.gz`, e a ficha `keep/all` no State diz qual vale para cada uma:
{"v", "sources": {fonte: {"file", "rows", "at"}}}. Uma leitura do State por linha custaria dólares por dia numa lista de 10.000 preços. Um arquivo nunca
muda, então quem já leu um não lê de novo, e um evento de outra fonte só lê a ficha.

Uma ficha para todas, e não uma por fonte, porque `v` sobe a cada mudança e põe em ordem as fotos que os passos veem. O pedido e a entrega dele chegam no
mesmo segundo, e duas contas da mesma linha saem ao mesmo tempo: fica a da foto mais nova, seja qual for a última a gravar (`Landing.merge`). Cada um
grava o que trouxe ANTES de olhar, então quem trouxe a última novidade de uma linha sempre vê tudo que ela tem.

O arquivo é o que o `worker` lê direto, no formato de `values.encode`, com mais {"keys": [[chave, hora], ...], "gone": {chave: hora}}: de quem é cada linha e
o que foi apagado há pouco, para um aviso atrasado não trazer de volta.
"""

from __future__ import annotations

import collections
import contextlib
import gzip
import json
import math
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import model, values
from racky.engine.kit import DAY, KEEP, Kit
from racky.engine.rows import row_key
from racky.ports import ABSENT, Conflict, Doc

ROWS, SIZE = 200_000, 100 * 1024 * 1024  # o teto de uma fonte. O tamanho é o do JSON aberto, que é o que ocupa a memória
SPARE = DAY                              # segundos até apagar um arquivo que a ficha não aponta: alguém pode estar gravando
_ALL = "all"


class TooMany(Exception):
    pass


@dataclass(slots=True)
class _Kept:
    types: dict[str, str] = field(default_factory=dict)
    rows: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)  # chave → (hora do evento, a linha em JSON puro)
    gone: dict[str, float] = field(default_factory=dict)

    def last(self, key: str) -> float:
        """A hora da última notícia desta linha: mudou, ou foi apagada."""
        return max(self.rows[key][0] if key in self.rows else 0, self.gone.get(key, 0))


class Keep:
    def __init__(self, kit: Kit, pipeline: Callable[[], model.Pipeline]):
        self._kit, self._pipeline = kit, pipeline
        self._ours: Path | None = None
        self._known: dict[str, tuple[str, _Kept]] = {}  # fonte → o arquivo que este processo leu ou gravou por último, já aberto
        self._one = threading.Lock()
        self._using = collections.Counter[str]()       # arquivo deste computador → quantos caminhos o estão usando agora

    # Gravar --------------------------------------------------------------------------------------------------------------------------
    def take(self, node: model.Node, rows: Iterable[tuple[Mapping[str, Any], float, bool]]) -> set[int]:
        """Junta estas linhas: (linha, hora, continua aqui). Ganha a mais nova de cada chave, pela hora do evento; a que foi apagada, ou que não cumpre
        mais o `when` da fonte, sai. Repetir não muda nada. Devolve o lugar das atrasadas, as que perderam para uma guardada mais nova. Lança `TooMany`."""
        news = [(f"{row['_table']}:{row_key(values.plain(row[column]) for column in self.key(node, row['_table']))}", row, at, stays)
                for row, at, stays in rows]
        while news:
            _, sources = self._held()
            before = sources[node.id]["file"] if node.id in sources else ""
            kept = self._open(node.id, before) if before else _Kept()
            if kept is None:
                continue  # outro gravou uma versão mais nova e apagou esta
            new = _joined(kept, news, self._kit.now())
            late = {place for place, (key, _, at, _) in enumerate(news) if at < (new or kept).last(key)}
            if new is None:
                return late
            name = f"keep/{node.id}/{secrets.token_hex(12)}.json.gz"
            self._kit.files.put(name, _packed(new), type="application/gzip")
            if self._point(node.id, before, name, len(new.rows), max(at for _, _, at, _ in news)):
                self._known[node.id] = name, new
                self._kit.files.delete([before] if before else [])
                return late
            self._kit.files.delete([name])  # chegou outra coisa desta fonte no meio: junta de novo por cima dela
        return set()

    def bump(self) -> int:
        """Um número maior que o de todas as fotos já tiradas, sem nada ter chegado: o que mudou desde elas foi a hora. 0 quando nada é guardado."""
        while True:
            doc, sources = self._held()
            if doc is None:
                return 0
            v = max(doc.data["v"] + 1, int(self._kit.now() * 1000))
            with contextlib.suppress(Conflict):
                self._kit.state.put("keep", _ALL, {"v": v, "sources": sources}, expect=doc.version)
                return v

    def current(self, node: model.Node, key: str) -> tuple[float, dict[str, Any]] | None:
        """(hora, linha) desta chave ("orders:1001") como está guardada agora; None quando ela saiu."""
        while True:
            _, sources = self._held()
            kept = self._open(node.id, sources[node.id]["file"]) if node.id in sources else _Kept()
            if kept is None:
                continue  # trocaram o arquivo entre a ficha e a leitura
            if key not in kept.rows:
                return None
            at, row = kept.rows[key]
            return at, values.decode({"types": kept.types, "rows": [row]})[0]

    def photo(self) -> int:
        """O número da foto que se tiraria agora."""
        doc, _ = self._held()
        return doc.data["v"] if doc else 0

    def _held(self) -> tuple[Doc | None, dict[str, dict[str, Any]]]:
        doc = self._kit.state.get("keep", _ALL)
        return doc, doc.data["sources"] if doc else {}

    def _point(self, source: str, before: str, name: str, rows: int, newest: float) -> bool:
        """Troca o arquivo que vale para esta fonte. Falso quando já não é `before` que está lá. A mudança de outra fonte não refaz nada. A foto nunca é mais
        velha que uma linha dela (`newest`, a mais nova que entrou): é da hora da foto o que um passo monta do zero, e uma versão atrasada ganharia dele."""
        while True:
            doc, sources = self._held()
            there = sources[source]["file"] if source in sources else ""
            if there == name:
                return True  # era a nossa gravação, com a resposta perdida no caminho
            if there != before:
                return False
            now = self._kit.now()
            with contextlib.suppress(Conflict):
                self._kit.state.put("keep", _ALL, {"v": max(doc.data["v"] + 1 if doc else 0, math.ceil(max(now, newest) * 1000)),
                                                   "sources": {**sources, source: {"file": name, "rows": rows, "at": now}}}, expect=doc.version if doc else ABSENT)
                return True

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
    @contextlib.contextmanager
    def shot(self) -> Iterator[tuple[int, dict[str, str]]]:
        """Uma foto de todas as fontes no mesmo instante: o número dela e {fonte: arquivo deste computador}, para o pedido do `worker`. Os arquivos ficam
        enquanto alguém os usa. Num pipeline sem `keep` não há o que ler, e o número é 0."""
        sources = [node.id for node in self._pipeline().of("source") if node.keep]
        v, files = self._look(sources) if sources else (0, {})
        try:
            yield v, files
        finally:
            with self._one:
                self._using.subtract(files.values())

    def _look(self, sources: list[str]) -> tuple[int, dict[str, str]]:
        with self._one:
            while True:
                doc, held = self._held()
                files = {id: here for id in sources if (here := self._file(id, held[id]["file"] if id in held else ""))}
                if len(files) == len(sources):  # senão trocaram um arquivo entre a ficha e a leitura
                    self._using.update(files.values())
                    return doc.data["v"] if doc else 0, files

    def _file(self, source: str, name: str) -> str | None:
        here = self._folder() / (name or f"keep/{source}/none").replace("/", "~")
        if here.exists():
            return str(here)
        data = self._kit.files.get(name) if name else _packed(_Kept())
        if data is None:
            return None
        for old in here.parent.glob(f"keep~{source}~*"):  # no Mac outro processo pode abrir o de antes só no fim
            if not self._using[str(old)] and (self._kit.place.name != "mac" or old.stat().st_mtime < time.time() - 3600):
                old.unlink(missing_ok=True)
        part = here.with_name(f"{here.name}.{secrets.token_hex(4)}")
        part.write_bytes(data)
        part.replace(here)
        return str(here)

    def _folder(self) -> Path:
        """`place.info["keep"]`: onde o Mac deixa o código preso ler."""
        given = self._kit.place.info.get("keep")
        if given:
            Path(given).mkdir(parents=True, exist_ok=True)
            return Path(given)
        if self._ours is None:
            self._ours = Path(tempfile.mkdtemp(prefix="racky-keep-"))
        return self._ours

    def alike(self, node: model.Node, columns: tuple[str, ...], wanted: Collection[str]) -> dict[str, list[dict[str, Any]]] | None:
        """As linhas vivas, em todas as tabelas de onde vem o que chega a `node`, que têm estes valores em `columns`: {`row_key` deles: linhas}. None
        quando uma dessas tabelas não é guardada, e então não há como saber."""
        pipeline, found = self._pipeline(), collections.defaultdict[str, list[dict[str, Any]]](list)
        for source in (pipeline.node(id) for id in pipeline.upstream(node.id)):
            if source.kind != "source" or not (tables := {name for name, what in gives(pipeline, source).items() if {*columns} <= {*what["fields"]}}):
                continue
            if not source.keep:
                return None
            kept = None
            while kept is None:  # trocaram o arquivo entre a ficha e a leitura
                file = self._held()[1].get(source.id, {}).get("file")
                kept = self._open(source.id, file) if file else _Kept()
            for _, row in kept.rows.values():
                if row.get("_table") in tables and (key := row_key(row.get(column) for column in columns)) in wanted:
                    found[key] += values.decode({"types": kept.types, "rows": [row]})
        return dict(found)

    # Limpar --------------------------------------------------------------------------------------------------------------------------
    def tidy(self) -> None:
        """Os arquivos de quem morreu entre gravar e trocar a ficha."""
        used, after = {one["file"] for one in self._held()[1].values()}, ""
        while files := self._kit.files.list("keep/", after=after):
            self._kit.files.delete([file.key for file in files if file.key not in used and file.modified < self._kit.now() - SPARE])
            after = files[-1].key

    def close(self) -> None:
        if self._ours:
            shutil.rmtree(self._ours, ignore_errors=True)


def gives(pipeline: model.Pipeline, source: model.Node) -> dict[str, dict[str, Any]]:
    """{tabela: o que `gives` diz dela, com as colunas de `add` por cima}, só das tabelas que este pipeline quer."""
    return {name: {**what, "fields": {**(what.get("fields") or {}), **source.add.get(name, {})}}
            for name, what in pipeline.connectors[source.connector or ""].gives.items() if name in source.tables}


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
            changed |= rows.pop(key, None) is not None or gone.get(key) != at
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
