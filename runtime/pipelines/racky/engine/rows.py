"""A linha guardada de cada destino: o que faz "mesma pessoa, uma linha" funcionar, em qualquer ordem e quantas vezes for.

Cada registro de um app (`shopify.orders:1001`) tem a SUA última palavra sobre cada coluna, com a hora. O que a linha mostra é a palavra mais
nova que não está vazia. Então:
- evento atrasado ou repetido não muda nada: aquele registro já disse coisa mais nova sobre aquela coluna;
- repetir não é corrigir. A hora de uma palavra é a de quando o app MUDOU para ela: o telefone que a loja manda igual em cada pedido novo não passa
  por cima do que a pessoa corrigiu no WhatsApp. Vale para o mesmo registro e para outro do mesmo app (`_since`);
- coluna que não veio não muda; None apaga só o que o próprio registro tinha dito. O telefone que veio do WhatsApp, ou do pedido de ontem, não
  some porque o pedido de hoje veio com `phone: null`;
- a ordem de chegada não importa: o resultado depende só do conjunto do que foi dito (até onde a ficha lembra: `REPEATS` e `RECORDS`);
- a hora é a do registro. Quando a linha foi calculada com fontes guardadas (`keep`), duas contas do mesmo registro têm a mesma hora, e vale a que viu
  a foto mais nova delas. Aí uma hora é [hora, foto].
Uma pessoa pode ter mil pedidos, então de cada tabela só se lembram as últimas palavras sobre cada coluna (`RECORDS`). E pode estar em cem tabelas:
quando a ficha não cabe no lugar, saem as palavras que levariam mais tempo para aparecer de novo.

`row:<destino>/<chave>`:
  row, v, deleted, trace {fonte: rastro}
  from   {coluna: [fonte, hora]}       de quem é o valor que aparece
  said   {coluna: {registro: hora}}    desde quando cada registro diz o que diz da coluna
  heard  {coluna: {registro: [outra, hora, ...]}}   só de quem repetiu ou mudou: quando se soube que o app dizia outra coisa (ou null), e quando repetiu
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
REPEATS = 4           # vezes que se lembra de um registro ter repetido a mesma coisa: um aviso atrasado pode cair no meio delas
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


def tell(doc: Mapping[str, Any], words: Iterable[Word], key: tuple[str, ...], types: Mapping[str, str] | None = None) -> dict[str, Any]:
    """O documento depois destas palavras. Função pura: as mesmas palavras em qualquer ordem dão o mesmo."""
    new: dict[str, Any] = {"row": dict(doc.get("row") or {}), "gone": dict(doc.get("gone") or {}), "trace": dict(doc.get("trace") or {})}
    for name in ("said", "under", "heard"):
        new[name] = {column: dict(each) for column, each in (doc.get(name) or {}).items()}
    types, heard = types or {}, dict[str, dict[str, Any]]()  # o que se ouviu de cada coluna e ainda não se pôs em ordem: uma vez no fim, e não a cada palavra

    def settle() -> None:
        for column, said in heard.items():
            _show(new, column, said, types)
        heard.clear()
    for word in words:
        if word.trace:
            new["trace"][word.source] = word.trace
        if word.deleted:
            settle()
            _erase(new, word, key, types)
        elif _when(word.time) > _when(new["gone"].get(word.who, _NEVER)):
            for column, value in word.values.items():
                if column not in heard:
                    heard[column] = _words(new, column)
                _hear(new, column, heard[column], word, value, types.get(column))
    settle()
    _forget(new, types)
    new["heard"] = {column: each for column, each in new["heard"].items() if each}
    if not new["heard"]:
        del new["heard"]
    new["deleted"] = bool(new["gone"]) and not new["said"]
    new["from"] = {}
    for column, times in new["said"].items():
        who = next(who for who in times if who not in new["under"].get(column, ()))
        new["from"][column] = [_app(who), _when(times[who])[0]]
    return new


def _hear(doc: dict[str, Any], column: str, said: dict[str, Any], word: Word, value: Any, type: str | None) -> None:
    """Uma palavra sobre uma coluna, na ordem em que foi dita e não na que chegou."""
    who, time = word.who, word.time
    if who not in doc["said"].get(column, {}):
        said[who] = value
        return _note(doc, column, who, None, [time])
    other, times = _heard(doc, column, who)
    if _when(time) >= _when(times[-1]):
        same = _same(said[who], value, type)
        said[who] = value
        if not same:
            other, times = times[-1], []
        return _note(doc, column, who, other, [*times, time])
    if other is not None and _when(time) <= _when(other):
        return None  # antes disso ele já tinha dito outra coisa: nada muda
    if _same(said[who], value, type):
        return _note(doc, column, who, other, [*times, time])
    return _note(doc, column, who, time, [one for one in times if _when(one) > _when(time)])


def _heard(doc: Mapping[str, Any], column: str, who: str) -> tuple[Any, list[Any]]:
    """Quando se soube que o app dizia outra coisa, ou None; e as horas em que este registro disse o que diz, da primeira à última."""
    other, *repeats = doc.get("heard", {}).get(column, {}).get(who) or [None]
    return other, [doc["said"][column][who], *repeats]


def _note(doc: dict[str, Any], column: str, who: str, other: Any, times: Iterable[Any]) -> None:
    first, *repeats = sorted({_when(time): time for time in times}.values(), key=_when)
    doc["said"].setdefault(column, {})[who] = first
    if other is None and not repeats:
        doc.get("heard", {}).get(column, {}).pop(who, None)
    else:
        doc.setdefault("heard", {}).setdefault(column, {})[who] = [other, *repeats[-REPEATS:]]


def _since(doc: dict[str, Any], column: str, said: Mapping[str, Any], types: Mapping[str, str]) -> dict[str, Any]:
    """Desde quando cada palavra vale. Outro registro do mesmo app que diz a mesma coisa não corrigiu nada: vale a hora do primeiro, se entre um e
    outro o app não disse coisa diferente."""
    times, since = doc["said"][column], dict[str, Any]()
    last: dict[str, tuple[Any, Any]] = {}  # {app: (desde quando, o que diz)}
    for who in sorted(said, key=lambda who: (_when(times[who]), who)):
        since[who] = times[who]
        if said[who] is None:
            continue
        app, (other, _) = _app(who), _heard(doc, column, who)
        if app in last and _same(last[app][1], said[who], types.get(column)) and (other is None or _when(other) < _when(last[app][0])):
            since[who] = last[app][0]
        last[app] = since[who], said[who]
    return since


def _drop(doc: dict[str, Any], column: str, said: dict[str, Any], who: str, types: Mapping[str, str]) -> None:
    """Esquece o que este registro disse, sem que o app pareça ter corrigido: quem disse depois dele herda a hora, ou a lembrança de que era outra coisa."""
    times = doc["said"][column]
    after = sorted((_when(times[one]), one) for one in said if one != who and said[one] is not None and _app(one) == _app(who)
                   and (_when(times[one]), one) > (_when(times[who]), who))
    if after and said[who] is not None:
        heir = after[0][1]
        other, told = _heard(doc, column, heir)
        if not _same(said[who], said[heir], types.get(column)):
            _note(doc, column, heir, times[who] if other is None else max(other, times[who], key=_when), told)
        elif other is None or _when(other) < _when(times[who]):
            _note(doc, column, heir, _heard(doc, column, who)[0], [times[who], *told])
    del times[who], said[who]
    doc.get("heard", {}).get(column, {}).pop(who, None)


def _when(time: Any) -> tuple[float, int]:
    return (time[0], time[1]) if isinstance(time, list) else (time, 0)


def _app(who: str) -> str:
    return who.partition(":")[0].partition(".")[0]


def _words(doc: dict[str, Any], column: str) -> dict[str, Any]:
    """Tudo que já foi dito desta coluna: `under` mais o que está aparecendo."""
    under = doc["under"].get(column, {})
    return {who: under[who] if who in under else doc["row"].get(column) for who in doc["said"].get(column, ())}


def _show(doc: dict[str, Any], column: str, said: dict[str, Any], types: Mapping[str, str]) -> None:
    best = _order(doc, column, said, types)[0]
    doc["row"][column] = said.pop(best)
    doc["under"].pop(column, None)
    if said:
        doc["under"][column] = said


def _order(doc: dict[str, Any], column: str, said: dict[str, Any], types: Mapping[str, str]) -> list[str]:
    """Quem apareceria primeiro nesta coluna, quem apareceria se ele se calasse, e assim por diante. Mudaram na mesma hora: vale quem falou por último."""
    since = _since(doc, column, said, types)
    return sorted(said, key=lambda who: (said[who] is not None, _when(since[who]), _when(_heard(doc, column, who)[1][-1]), who), reverse=True)


def _erase(doc: dict[str, Any], word: Word, key: tuple[str, ...], types: Mapping[str, str]) -> None:
    doc["gone"][word.who] = gone = max(word.time, doc["gone"].get(word.who, _NEVER), key=_when)
    for column in key:  # o destino precisa da chave para saber qual linha apagar
        doc["row"].setdefault(column, word.values.get(column))
    for column in [column for column, times in doc["said"].items() if word.who in times]:
        other, times = _heard(doc, column, word.who)
        said = _words(doc, column)
        left = [time for time in times if _when(time) > _when(gone)]
        if left:  # disse de novo depois de apagado: vale desde aí
            _note(doc, column, word.who, None if other is None or _when(other) <= _when(gone) else other, left)
        else:
            del doc["said"][column][word.who], said[word.who]
            doc["heard"].get(column, {}).pop(word.who, None)
        if said:
            _show(doc, column, said, types)
            continue
        del doc["said"][column]
        doc["heard"].pop(column, None)
        if column not in key:
            doc["row"][column] = None  # e não sem a coluna: no destino, a que não vai fica com o valor velho


def _forget(doc: dict[str, Any], types: Mapping[str, str]) -> None:
    """O que não faz falta: palavras de registros antigos de uma tabela que já tem outras mais novas sobre a mesma coluna. Fica quem mudou por último, que
    é quem pode aparecer, e quem falou por último: esquecido, o que ele repetir amanhã pareceria uma correção."""
    for column, times in doc["said"].items():
        if len(times) > RECORDS:
            said, stay = _words(doc, column), set[str]()
            for at in (lambda who: times[who], lambda who: _heard(doc, column, who)[1][-1]):
                many = collections.Counter[tuple[str, bool]]()
                for who in sorted(times, key=lambda who: (_when(at(who)), who), reverse=True):
                    kind = who.partition(":")[0], said[who] is None
                    many[kind] += 1
                    if many[kind] <= RECORDS:
                        stay.add(who)
            for who in sorted(times.keys() - stay, key=lambda who: (_when(times[who]), who)):
                _drop(doc, column, said, who, types)
            _show(doc, column, said, types)
    if len(doc["gone"]) > GONE:
        doc["gone"] = dict(sorted(doc["gone"].items(), key=lambda one: _when(one[1]))[-GONE:])


def _fit(doc: dict[str, Any], types: Mapping[str, str]) -> None:
    """O que a linha mostra não muda: só se sabe de menos registros o que voltaria a aparecer quando o app apaga o mais novo."""
    most = max(map(len, doc["said"].values()), default=0)
    while len(values.dumps(doc).encode()) > MAX_DOC:
        most //= 2
        if not most:
            raise TooBig
        for column in doc["said"]:
            said = _words(doc, column)
            for who in reversed(_order(doc, column, said, types)[most:]):
                _drop(doc, column, said, who, types)
            _show(doc, column, said, types)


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
            new = tell(old, words, table.key, table.types)
            columns = changed(old, new, table.types)
            moved = bool(columns) or new["deleted"] != old.get("deleted", False)
            new["v"] = max(old.get("v", 0) + 1, int(self._kit.now() * 1000)) if moved else old["v"]
            if table.followed:
                new["new"] = {**old.get("new", {}), **{column: new["v"] for column in columns if column not in quiet}}
                new["out"] = old.get("out")
            if new != old:
                _fit(new, table.types)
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
        under = (doc.get("under") or {}).get(name, {})
        for who in times:
            other, told = _heard(doc, name, who)
            value = id if name == column else under[who] if who in under else doc["row"].get(name)
            if other is not None:
                words.append(_word(who, other, {name: object()}))  # disse outra coisa, que ninguém mais sabe qual era: a palavra seguinte a troca
            for at in told:
                word = _word(who, at, {name: value})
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
