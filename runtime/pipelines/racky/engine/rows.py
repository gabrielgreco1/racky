"""A linha guardada de cada destino: o que faz "mesma pessoa, uma linha" funcionar, em qualquer ordem e quantas vezes for.

Cada registro de um app (`shopify.orders:1001`) tem a SUA última palavra sobre cada coluna, com a hora. O que a linha mostra é a palavra mais
nova que não está vazia. Então:
- evento atrasado ou repetido não muda nada: aquele registro já disse coisa mais nova sobre aquela coluna;
- coluna que não veio não muda; None apaga só o que o próprio registro tinha dito. O telefone que veio do WhatsApp, ou do pedido de ontem, não
  some porque o pedido de hoje veio com `phone: null`;
- a ordem de chegada não importa: o resultado depende só do conjunto do que foi dito;
- a hora é a do registro. Quando a linha foi calculada com fontes guardadas (`keep`), duas contas do mesmo registro têm a mesma hora, e vale a que viu
  a foto mais nova delas. Aí uma hora é [hora, foto].
Uma pessoa pode ter mil pedidos, então de cada tabela só se lembram as últimas palavras sobre cada coluna (`RECORDS`). E pode estar em cem tabelas:
quando a ficha não cabe no lugar, saem as palavras que levariam mais tempo para aparecer de novo.

`row:<destino>/<chave>`:
  row, v, deleted, trace {fonte: rastro}
  from   {coluna: [fonte, hora]}       de quem é o valor que aparece
  said   {coluna: {registro: hora}}    quando cada registro falou da coluna pela última vez
  under  {coluna: {registro: valor}}   as palavras que não estão aparecendo
  gone   {registro: hora}              o app apagou este registro
  new  {coluna: versão}                só quando há nós depois do destino: a versão que mudou cada coluna
  out  {v, turn, changed, trace}       a última versão que seguiu para eles, em que volta da descarga e com que colunas mudadas
  same_as                              esta pessoa virou outra: quem escreve aqui vai para lá

`v` sobe a cada mudança e nunca é menor que a hora em milissegundos: um pipeline apagado e criado de novo em cima da mesma tabela continua
gravando por cima, em vez de começar em 1 e ser ignorado pelo destino.
"""

from __future__ import annotations

import collections
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from racky import values
from racky.engine.kit import Kit
from racky.ports import ABSENT, Conflict, safe_key

MAX_DOC = 290 * 1024  # um documento do State vai até 300 KB
RECORDS = 3           # registros de uma tabela que se lembram por coluna, e outros tantos que a deixaram vazia
GONE = 50             # registros apagados que se lembram, para um aviso atrasado não os trazer de volta
_NEVER = float("-inf")


class TooBig(Exception):
    pass


@dataclass(slots=True)
class Word:
    """O que um registro de um app disse, e quando. `values` já em JSON puro."""

    source: str
    table: str
    at: float
    values: dict[str, Any]
    deleted: bool = False
    trace: str = ""
    record: str = ""  # vazio quando a linha é de um registro só, ou quando não se sabe qual é
    seen: int = 0     # a foto das fontes guardadas de onde a conta saiu (`Walk.seen`); 0 = de nenhuma

    @property
    def who(self) -> str:
        table = f"{self.source}.{self.table}" if self.table else self.source
        return f"{table}:{self.record}" if self.record else table

    @property
    def time(self) -> Any:
        """Como a hora fica guardada."""
        return [self.at, self.seen] if self.seen else self.at


@dataclass(frozen=True, slots=True)
class Table:
    """O que se precisa saber de um destino para juntar linhas."""

    id: str
    key: tuple[str, ...]
    types: Mapping[str, str]
    followed: bool = False  # há nós depois dele

    @property
    def part(self) -> str:
        return f"row:{self.id}"


def row_key(parts: Iterable[Any]) -> str:
    """O nome da linha: o próprio valor quando a chave é uma coluna só, senão a lista."""
    texts = [str(part) for part in parts]
    return safe_key(texts[0] if len(texts) == 1 else values.dumps(texts))


def tell(doc: Mapping[str, Any], words: Iterable[Word], key: tuple[str, ...]) -> dict[str, Any]:
    """O documento depois destas palavras. Função pura: as mesmas palavras em qualquer ordem dão o mesmo."""
    new: dict[str, Any] = {"row": dict(doc.get("row") or {}), "gone": dict(doc.get("gone") or {}), "trace": dict(doc.get("trace") or {})}
    for name in ("said", "under"):
        new[name] = {column: dict(each) for column, each in (doc.get(name) or {}).items()}
    heard: dict[str, dict[str, Any]] = {}  # o que se ouviu de cada coluna e ainda não se pôs em ordem: uma vez no fim, e não a cada palavra

    def settle() -> None:
        for column, said in heard.items():
            _show(new, column, said)
        heard.clear()
    for word in words:
        if word.trace:
            new["trace"][word.source] = word.trace
        if word.deleted:
            settle()
            _erase(new, word, key)
        elif _when(word.time) > _when(new["gone"].get(word.who, _NEVER)):
            for column, value in word.values.items():
                if _when(word.time) >= _when(new["said"].get(column, {}).get(word.who, _NEVER)):
                    if column not in heard:
                        heard[column] = _words(new, column)
                    heard[column][word.who] = value
                    new["said"].setdefault(column, {})[word.who] = word.time
    settle()
    _forget(new)
    new["deleted"] = bool(new["gone"]) and not new["said"]
    new["from"] = {}
    for column, times in new["said"].items():
        who = next(who for who in times if who not in new["under"].get(column, ()))
        new["from"][column] = [who.partition(".")[0], _when(times[who])[0]]
    return new


def _when(time: Any) -> tuple[float, int]:
    return (time[0], time[1]) if isinstance(time, list) else (time, 0)


def _words(doc: dict[str, Any], column: str) -> dict[str, Any]:
    """Tudo que já foi dito desta coluna: `under` mais o que está aparecendo."""
    under = doc["under"].get(column, {})
    return {who: under[who] if who in under else doc["row"].get(column) for who in doc["said"].get(column, ())}


def _show(doc: dict[str, Any], column: str, said: dict[str, Any]) -> None:
    best = _order(doc, column, said)[0]
    doc["row"][column] = said.pop(best)
    doc["under"].pop(column, None)
    if said:
        doc["under"][column] = said


def _order(doc: dict[str, Any], column: str, said: dict[str, Any]) -> list[str]:
    """Quem apareceria primeiro nesta coluna, quem apareceria se ele se calasse, e assim por diante."""
    times = doc["said"][column]
    return sorted(said, key=lambda who: (said[who] is not None, _when(times[who]), who), reverse=True)


def _erase(doc: dict[str, Any], word: Word, key: tuple[str, ...]) -> None:
    doc["gone"][word.who] = max(word.time, doc["gone"].get(word.who, _NEVER), key=_when)
    for column in key:  # o destino precisa da chave para saber qual linha apagar
        doc["row"].setdefault(column, word.values.get(column))
    for column, times in list(doc["said"].items()):
        if _when(times.get(word.who, float("inf"))) > _when(word.time):
            continue
        said = _words(doc, column)
        del times[word.who], said[word.who]
        if said:
            _show(doc, column, said)
            continue
        del doc["said"][column]
        if column not in key:
            doc["row"][column] = None  # e não sem a coluna: no destino, a que não vai fica com o valor velho


def _forget(doc: dict[str, Any]) -> None:
    """O que não faz falta: palavras de registros antigos de uma tabela que já tem outras mais novas sobre a mesma coluna."""
    for column, times in doc["said"].items():
        if len(times) > RECORDS:
            said, many = _words(doc, column), collections.Counter[tuple[str, bool]]()
            for who in sorted(times, key=lambda who: (_when(times[who]), who), reverse=True):
                kind = who.partition(":")[0], said[who] is None
                many[kind] += 1
                if many[kind] > RECORDS:
                    del times[who], said[who]
            _show(doc, column, said)
    if len(doc["gone"]) > GONE:
        doc["gone"] = dict(sorted(doc["gone"].items(), key=lambda one: _when(one[1]))[-GONE:])


def _fit(doc: dict[str, Any]) -> None:
    """O que a linha mostra não muda: só se sabe de menos registros o que voltaria a aparecer quando o app apaga o mais novo."""
    most = max(map(len, doc["said"].values()), default=0)
    while len(values.dumps(doc).encode()) > MAX_DOC:
        most //= 2
        if not most:
            raise TooBig
        for column, times in doc["said"].items():
            said = _words(doc, column)
            for who in _order(doc, column, said)[most:]:
                del times[who], said[who]
            _show(doc, column, said)


def changed(old: Mapping[str, Any], new: Mapping[str, Any], types: Mapping[str, str]) -> set[str]:
    """Colunas com valor diferente. 249.9 e 249.90 são o mesmo dinheiro."""
    before, after = old.get("row") or {}, new["row"]
    return {column for column in {*before, *after} if not _same(before.get(column), after.get(column), types.get(column))}


def _same(one: Any, other: Any, type: str | None) -> bool:
    if one == other or type != "decimal" or one is None or other is None:
        return one == other
    try:
        return Decimal(str(one)) == Decimal(str(other))
    except InvalidOperation:
        return False


class Rows:
    def __init__(self, kit: Kit):
        self._kit = kit

    def merge(self, table: Table, key: str, words: list[Word], *, again: bool = False, quiet: Collection[str] = ()) -> dict[str, Any] | None:
        """Junta e devolve o que vai para `stage/`, ou None quando nada mudou. `again`: devolve mesmo assim, porque uma tentativa que morreu
        pode ter gravado a linha e não a descarga. `quiet`: colunas que mudaram mas já foram avisadas."""
        while True:
            doc = self._kit.state.get(table.part, key)
            old = doc.data if doc else {}
            if old.get("same_as"):
                key = row_key([old["same_as"]])
                words = [replace(word, values={**word.values, table.key[0]: old["same_as"]}) for word in words]
                continue
            if not doc and not words:
                return None
            new = tell(old, words, table.key)
            columns = changed(old, new, table.types)
            moved = bool(columns) or new["deleted"] != old.get("deleted", False)
            new["v"] = max(old.get("v", 0) + 1, int(self._kit.now() * 1000)) if moved else old["v"]
            if table.followed:
                new["new"] = {**old.get("new", {}), **{column: new["v"] for column in columns if column not in quiet}}
                new["out"] = old.get("out")
            if new != old:
                _fit(new)
                try:
                    self._kit.state.put(table.part, key, new, expect=doc.version if doc else ABSENT)
                except Conflict:
                    again = True  # quem mudou pode ter sido a nossa própria gravação, com a resposta perdida no caminho
                    continue
            return line(key, new) if moved or again else None

    def join(self, table: Table, old_id: str, id: str) -> list[dict[str, Any]]:
        """Duas pessoas são a mesma: a linha de `old_id` entra na de `id` e é apagada no destino. Fica uma placa apontando para a nova, para
        quem ainda ia escrever na antiga. Repetir dá as mesmas linhas para descarregar."""
        column, key = table.key[0], row_key([old_id])
        lines: list[dict[str, Any] | None] = []
        while True:
            doc = self._kit.state.get(table.part, key)
            old = doc.data if doc else {}
            if old.get("same_as"):
                return [one for one in (self.merge(table, row_key([id]), [], again=True), line(key, old) if old["v"] else None) if one]
            told = {name for name, v in (old.get("new") or {}).items() if v <= _out(old)}
            lines.append(self.merge(table, row_key([id]), _said(old, column, id), again=True, quiet=told))
            sign = {"row": {column: old_id}, "deleted": True, "same_as": id, "out": old.get("out"),
                    "v": max(old["v"] + 1, int(self._kit.now() * 1000)) if doc else 0}
            try:
                self._kit.state.put(table.part, key, sign, expect=doc.version if doc else ABSENT)
            except Conflict:
                continue
            return [one for one in (*lines, line(key, sign) if sign["v"] else None) if one]

    def leave(self, table: Table, key: str, v: int, turn: int) -> dict[str, Any] | None:
        """Marca que esta versão segue para os nós de depois, e devolve o que mudou desde a última que seguiu; None quando não há o que seguir.
        É ANTES de mandar: a mesma volta, refeita, acha a marca dela e manda de novo a mesma coisa, mesmo que a pessoa tenha virado outra no
        meio. Quem marcasse depois avisaria duas vezes, uma por cada id."""
        def mark(old: dict[str, Any]) -> dict[str, Any] | None:
            if "same_as" in old or v <= _out(old):
                return None
            changed = sorted(name for name, at in old["new"].items() if _out(old) < at <= v)
            return {**old, "out": {"v": v, "turn": turn, "changed": changed, "trace": _trace(old, changed)}}
        out = self._kit.change(table.part, key, mark).get("out")
        return out if out and out["turn"] == turn else None


def _out(doc: Mapping[str, Any]) -> int:
    return (doc.get("out") or {}).get("v", 0)


def _trace(doc: Mapping[str, Any], changed: list[str]) -> str:
    """O rastro de quem mudou esta linha por último, para o que vem depois também dizer de onde veio."""
    told = [doc["from"][name] for name in changed if name in doc["from"]]
    return doc["trace"].get(max(told, key=lambda one: one[1])[0], "") if told else ""


def _said(doc: Mapping[str, Any], column: str, id: str) -> list[Word]:
    """As palavras de uma linha, de volta, para outra linha ouvir."""
    words = [_word(who, at, {column: id}, deleted=True) for who, at in (doc.get("gone") or {}).items()]
    for name, times in (doc.get("said") or {}).items():
        for who, at in times.items():
            under = (doc.get("under") or {}).get(name, {})
            word = _word(who, at, {name: id if name == column else under[who] if who in under else doc["row"].get(name)})
            words.append(replace(word, trace=(doc.get("trace") or {}).get(word.source, "")))
    return words


def _word(who: str, time: Any, said: dict[str, Any], *, deleted: bool = False) -> Word:
    origin, _, record = who.partition(":")
    source, _, table = origin.partition(".")
    at, seen = _when(time)
    return Word(source, table, at, said, deleted, record=record, seen=seen)


def line(key: str, doc: Mapping[str, Any]) -> dict[str, Any]:
    """Uma linha a gravar, como vai em `stage/`. De uma apagada só vai a chave."""
    if doc["deleted"]:
        return {"k": key, "v": doc["v"], "row": {name: value for name, value in doc["row"].items() if value is not None}, "deleted": True}
    return {"k": key, "v": doc["v"], "row": doc["row"]}
