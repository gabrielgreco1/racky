"""Google Sheets: lê uma aba com cabeçalho e grava numa aba sem mexer no que é das pessoas.

Ler: a API não diz o que mudou. Cada linha tem um resumo curto guardado em `cursor`, e só segue adiante a que ainda não estava lá.
`config.fields` dá nome e tipo às colunas. A linha que não dá para ler fica fora do resumo: volta a ser lida até alguém consertar a célula.
Gravar: lê a aba, acha as colunas pelo cabeçalho e as linhas pela chave, e manda tudo num pedido só, que o Google aplica inteiro ou não
aplica. O pedido fala em NÚMERO de linha: se alguém ordenar a aba no segundo entre a leitura e a gravação, um valor cai na linha errada.
A resposta traz as chaves já depois da gravação, e é assim que `_merge` percebe e conserta.
Data e hora numa planilha são números contados no fuso DELA; aqui entram e saem em UTC.
"""

import base64
import bisect
import collections
import dataclasses
import datetime as dt
import hashlib
import itertools
import json
import re
import unicodedata
import zlib
import zoneinfo
from decimal import Decimal

from racky import clean, values
from racky.http import HTTPError

API = "https://sheets.googleapis.com/v4/spreadsheets"
CELLS = 50_000  # por pedido, de leitura (uns 5 MB) e de gravação (uns 3 MB)
ROWS = 30_000   # resumos guardados: 240 KB, o que cabe num documento de estado
PAGE = 1_000    # linhas por página entregue
TEXT = 50_000   # letras que cabem numa célula
EPOCH = dt.datetime(1899, 12, 30)
MOMENTS = ("DATE", "DATE_TIME", "TIME")
BOOK = "properties(timeZone),sheets(merges,properties(sheetId,title,sheetType,gridProperties(rowCount,columnCount)))"
GRID = "sheets(data(startColumn,rowData(values(effectiveValue,effectiveFormat(numberFormat)))))"


@dataclasses.dataclass
class Tab:
    id: int
    title: str
    zone: zoneinfo.ZoneInfo
    rows: int     # tamanho da grade, contando as linhas vazias do fim
    columns: int
    top: int      # linha do cabeçalho
    where: dict = dataclasses.field(default_factory=dict)   # nome de coluna → posição
    lines: dict = dataclasses.field(default_factory=dict)   # número → células, só das linhas com algum valor
    styles: dict = dataclasses.field(default_factory=dict)  # posição → o último formato de número visto na coluna
    used: set = dataclasses.field(default_factory=set)      # posições em uso, com título ou com valor
    fields: dict = dataclasses.field(default_factory=dict)  # `config.fields` com os títulos desta aba
    twice: dict = dataclasses.field(default_factory=dict)   # título repetido → o nome que a segunda coluna ganhou
    merges: list = dataclasses.field(default_factory=list)  # as áreas mescladas, como o Google as descreve


# Ler -----------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    """Lê a aba inteira antes de entregar: só então se sabe quais linhas de antes não estão mais lá.

    Estas saem do cursor ANTES de a primeira página sair. Se a entrega cair no meio e a pessoa desfizer o que mudou, a linha velha é novidade
    outra vez; sem isso, o destino ficaria para sempre com o valor desfeito.
    """
    fields, tab, old = _fields(ctx), _open(ctx), ctx.cursor or {}
    whole = ctx.config.get("every_row") and ctx.run is not None  # ao vivo o destino já tem o resto: só o que mudou dá a mesma tabela
    size, reading, known = old.get("size", 1), old.get("reading", 0) + 1, set() if whole else _unpack(old.get("rows", ""))
    mark = {} if whole else {"_reading": reading}  # uma linha que volta a ser como era antes também é novidade para o motor
    digests, bad, page, pages, here = {}, {}, [], [], {}
    for lines, name in _groups(_lines(ctx, tab, fields, digests), size):
        if name not in known:
            page += [{**row, **mark} for row in _typed(ctx, tab, lines, bad)]
        if not any(line["_row"] in bad for line in lines):
            here[name] = None
        if len(page) >= PAGE:
            pages.append((_folded(page), len(here)))
            page = []
    pages += [(_folded(page), len(here))] if page else []
    still, names = known & here.keys(), list(here)
    if pages and known - still:
        ctx.cursor = {**old, "rows": _pack(still)}
        yield {}
    for folded, upto in pages[:-1]:
        safe = size == 1 and not whole and len(still) + upto <= ROWS  # se a entrega cair no meio, o que já foi não vai de novo
        if safe:
            ctx.cursor = {**old, "size": 1, "rows": _pack(still.union(names[:upto]))}
        yield {"rows": _unfolded(folded)}
        if safe and ctx.hurry():
            return
    if not whole:  # sem novidade o cursor fica igual: um que muda sempre faria o motor ler a aba outra vez
        ctx.cursor = {"reading": reading if pages else reading - 1, **_remember(ctx, digests, bad, size)}
    yield {"rows": _unfolded(pages[-1][0]) if pages else []}
    _report(ctx, bad, len(digests))


def _folded(rows):
    """Uma aba grande tem centenas de milhares de linhas: guardadas assim, até poderem sair, ocupam umas vinte vezes menos."""
    return zlib.compress(values.dumps(values.encode(rows)).encode())


def _unfolded(data):
    return values.decode(json.loads(zlib.decompress(data)))


def _remember(ctx, digests, bad, before):
    """O resumo do que esta leitura entregou, em grupos do tamanho que couber."""
    size, names = before, _named(digests, bad, before)
    while len(names) > ROWS:
        size *= 2
        names = _named(digests, bad, size)
    if size > before:
        ctx.log(f"This tab has {len(digests):,} rows. When one changes, a few rows next to it are sent again with it.", "warn")
    return {"size": size, "rows": _pack(names)}


def _report(ctx, bad, total):
    """As outras linhas já foram entregues. O aviso que isto abre fecha sozinho na primeira leitura em que todas derem certo.

    Uma corrida só para quando nenhuma linha serviu: com a parada, as boas também não chegariam ao destino.
    """
    waiting, wrong = [str(number) for number, why in bad.items() if not why], [why for why in bad.values() if why]
    if waiting:
        ctx.log(f"{len(waiting)} rows have no {' or '.join(_identity(ctx.config))} yet and were left out: {', '.join(waiting[:10])}.")
    if wrong:
        more = f" {len(wrong) - 1} other rows have a problem too." if len(wrong) > 1 else ""
        said = f"{wrong[0]} This row waits until the cell is fixed.{more}"
        if ctx.run is None or total == len(bad):
            ctx.stop(said)
        ctx.log(said, "warn")


def learn(samples):
    """As colunas propostas a partir das primeiras linhas. Só roda no Mac, enquanto o pipeline é montado."""
    from racky.library.http_api import learn as columns
    return columns.learn([{name: value for name, value in row.items() if not name.startswith("_")} for row in samples])


def test(ctx):
    """Não existe um "quem sou eu" para planilhas. Um endereço inventado responde 404 a quem entrou e 401 a quem não entrou."""
    if ctx.config.get("sheet"):
        return {"account": _open(ctx).title}
    try:
        ctx.http.get(f"{API}/none", params={"fields": "spreadsheetId"})
    except HTTPError as error:
        if error.status != 404:
            _refused(ctx, error)
    return {"account": str(ctx.values.get("account") or "Google Sheets")}


def _fields(ctx):
    """O mapa de colunas, conferido antes de ler. Sem mapa as linhas vão como a pessoa as vê: é o que `learn` recebe."""
    fields = ctx.config.get("fields") or {}
    for column, field in fields.items():
        if not isinstance(field, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", column):
            ctx.stop(f'"{column}" is not right in "fields". Write it like "order_total": {{"from": "Order total", "type": "money"}}.')
    for path, message, hint in clean.problems(fields):
        ctx.stop(f'"fields" is not right at {path}: {message} {hint}')
    for name in _identity(ctx.config) if fields else ():
        if name not in fields:
            ctx.stop(f'"key" has "{name}", and "fields" has no such column.')
    return fields


def _identity(config):
    """As colunas que dizem de quem é a linha: uma lista, ou `"email, day"`."""
    key = config.get("key") or []
    return [name.strip() for name in key.split(",")] if isinstance(key, str) else key


def _settle(ctx, tab, fields):
    """`fields` com o título que cada coluna tem NESTA aba: maiúscula, acento e espaço não contam. Um título que sumiu para a leitura inteira,
    porque seguir sem ele deixaria a coluna vazia sem ninguém notar."""
    alike = {_slug(name): name for name in reversed(tab.where)}
    for column, field in fields.items():
        asked = [name.strip() for name in str(field.get("from") or column).split("|")]
        found = [name if name in tab.where else alike.get(_slug(name) or None) for name in asked]
        if not any(found):
            ctx.stop(f'There is no column "{asked[0]}" in "{tab.title}" now. The columns are: {", ".join(tab.where)[:300]}.')
        tab.fields[column] = {**field, "from": " | ".join(filter(None, found))}
    used = {title for field in tab.fields.values() for title in field["from"].split(" | ")}
    for title, second in tab.twice.items():
        if title in used and second not in used:  # a de antes pode ser qualquer uma delas: alguém pôs outra ao lado
            ctx.stop(f'"{tab.title}" has two columns called "{title}". Rename one of them, or add "{second}" to "fields" to read both.')


def _typed(ctx, tab, lines, bad):
    """As linhas com nome e tipo. A que não dá para ler vai para `bad`, pelo número, com o motivo: nada segue pela metade.

    Chave vazia não é erro, é alguém ainda digitando: o motivo fica vazio.
    """
    if not tab.fields:
        return lines
    rows, key = [], _identity(ctx.config)
    for line in lines:
        row, missing, _, unread = clean.item(line, tab.fields)
        wrong = [(column, f"could not be read: {why}") for column, why in unread]
        wrong += [(column, "is empty or shows an error, and this column is needed.") for column in missing if column not in key]
        if wrong:
            title = tab.fields[wrong[0][0]]["from"].split(" | ")[0]
            bad[line["_row"]] = f'Cell {_letters(tab.where[title])}{line["_row"]} of "{tab.title}" {wrong[0][1]}'
        elif any(row.get(name) is None for name in key):
            bad[line["_row"]] = ""
        else:
            rows.append({**row, "_row": line["_row"]})
    return rows


def _lines(ctx, tab, fields, digests):
    """(linha, resumo) de cada linha com algum valor. A segunda de duas linhas iguais tem outro resumo: também é novidade.

    O resumo é das células que `fields` usa e do jeito de ler cada uma: numa coluna que não é do pipeline a pessoa mexe à vontade.
    """
    grid, repeats, broken = _grid(ctx, tab), collections.Counter(), []
    names = _names(ctx, tab, next(grid, (0, []))[1])
    tab.where = {name: i for i, name in enumerate(names) if name}
    _settle(ctx, tab, fields)
    plan = []
    for column, field in sorted(tab.fields.items()):
        how = {name: value for name, value in field.items() if name != "from"}
        plan += [(column, i, how, title) for i, title in enumerate(field["from"].split(" | "))]
    ours = {title for *_, title in plan} or set(tab.where)
    for number, cells in _unmerged(tab, grid):
        row, errors = _row(tab, names, cells, ours)
        used = [[column, i, how, row[title]] for column, i, how, title in plan if row.get(title) is not None]
        used = used if plan else sorted([name, value] for name, value in row.items() if value is not None)
        if used:
            broken += [f"{_letters(tab.where[name])}{number}" for name in errors]
            digest = _digest(json.dumps([used, errors], sort_keys=True, ensure_ascii=False))
            repeats[digest] += 1
            digests[number] = digest if repeats[digest] == 1 else _digest(f"{digest.hex()} {repeats[digest]}")
            yield {**row, "_row": number}, digests[number]
    if broken:
        ctx.log(f"{len(broken)} cells show an error and were left out: {', '.join(broken[:10])}.", "warn")


def _unmerged(tab, grid):
    """Numa célula mesclada só a primeira linha tem o valor, mas a pessoa o vê em todas. Uma linha sem nada dela continua vazia: a área pode
    passar do fim da tabela."""
    starts, open = {one.get("startRowIndex", 0) + 1: [] for one in tab.merges}, {}  # coluna → (última linha, célula)
    for one in tab.merges:
        starts[one.get("startRowIndex", 0) + 1].append(one)
    for number, cells in grid:
        if open and any(cell.get("effectiveValue") for cell in cells):
            cells = [*cells, *({} for _ in range(max(open) + 1 - len(cells)))]
            for i, (last, cell) in open.items():
                if number <= last:
                    cells[i] = cell
        for one in starts.get(number, ()):
            i = one.get("startColumnIndex", 0)
            open[i] = one.get("endRowIndex", tab.rows), cells[i] if i < len(cells) else {}
        yield number, cells


def _row(tab, names, cells, ours):
    """Os valores por título, e os títulos cuja célula mostra um erro. Estes ficam FORA da linha: como vazio, apagariam o valor bom do destino."""
    row, errors = dict.fromkeys(tab.where), []
    for i, cell in enumerate(cells):
        value = _value(tab, cell)
        if value is not None:
            row[names[i] or f"Column {_letters(i)}"] = value
        elif names[i] in ours and "errorValue" in cell.get("effectiveValue", {}):
            del row[names[i]]
            errors.append(names[i])
    return row, errors


def _names(ctx, tab, cells):
    """O nome de cada coluna, sem repetir e sem o sinal que separa alternativas em `from`. Coluna sem título fica None."""
    names = []
    for i in range(tab.columns):
        value = _value(tab, cells[i]) if i < len(cells) else None
        name = " ".join(("" if value is None else str(value)).replace("|", " ").split())
        if name in names:
            name, first = next(f"{name} {n}" for n in itertools.count(2) if f"{name} {n}" not in names), name
            tab.twice.setdefault(first, name)
        names.append(name or None)
    if not any(names):
        ctx.stop(f'Row {tab.top} of "{tab.title}" is empty. Put the column names there, or say in "header_row" which row has them.')
    return names


def _groups(lines, size):
    """Linhas seguidas em grupos de `size` em média, cada grupo com um nome feito do conteúdo: ([linha, ...], nome).

    Com `size` 1 cada linha é um grupo, e é o caso de quase toda planilha. Nas enormes, onde o grupo termina também sai do conteúdo e não
    da contagem: uma linha inserida no meio muda só o grupo dela, não todos os de baixo.
    """
    group, total = [], hashlib.sha256()
    for line, digest in lines:
        group.append(line)
        total.update(digest)
        if int.from_bytes(digest) % size == 0:
            yield group, total.digest()[:6]
            group, total = [], hashlib.sha256()
    if group:
        yield group, total.digest()[:6]


def _named(digests, bad, size):
    return {name for numbers, name in _groups(digests.items(), size) if not any(number in bad for number in numbers)}


def _digest(text):
    return hashlib.sha256(text.encode()).digest()[:8]


def _pack(names):
    return base64.b64encode(b"".join(sorted(names))).decode()


def _unpack(text):
    data = base64.b64decode(text)
    return {data[i:i + 6] for i in range(0, len(data), 6)}


# Gravar --------------------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class Want:
    """Como uma linha tem que ficar. `anyway` e `beside` só servem para consertar uma linha que a gravação atropelou."""

    version: int
    cells: dict | None    # nome de coluna → valor no formato da API; None tira a linha
    anyway: bool = False  # grava mesmo que a versão da aba não seja mais velha
    beside: dict = dataclasses.field(default_factory=dict)  # o que havia ao lado, para achar a linha se a chave sumiu


@dataclasses.dataclass
class Plan:
    """Um pedido de gravação e o que ele supõe: qual chave está em qual linha."""

    requests: list
    puts: dict  # número da linha → chave gravada nela
    new: dict   # chave → células, das que vão para o fim
    gone: dict  # número da linha → chave que sai
    cut: list   # números das linhas que deixam de existir, em ordem


def prepare(ctx):
    """Cria a aba que falta e escreve o nome das colunas que faltam, depois da última em uso. As de controle ficam escondidas."""
    tab = _find(ctx)
    if tab is None and ctx.config.get("tab"):
        _send(ctx, [{"addSheet": {"properties": {"title": str(ctx.config["tab"]).strip()}}}])
    tab = _load(ctx, tab or _open(ctx))
    missing = [name for name in _ours(ctx) if name not in tab.where]
    if not missing:
        return
    requests, first = [], max(tab.used, default=-1) + 1
    last = first + len(missing)
    if last > tab.columns:
        requests.append({"appendDimension": {"sheetId": tab.id, "dimension": "COLUMNS", "length": last - tab.columns}})
    requests += _put(tab, tab.top, {i: {"stringValue": name} for i, name in enumerate(missing, first)})
    for i, name in enumerate(missing, first):
        if name.startswith("_"):
            hide = {"range": _range(tab, "COLUMNS", i), "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}
            requests.append({"updateDimensionProperties": hide})
    _send(ctx, requests)


def write(ctx, rows):
    """Sem chave, cada linha leva o `_id` que o motor deu a ela, sempre o mesmo: gravar de novo não põe nada duas vezes."""
    how, size = {"merge": _merge, "append": _append, "replace": _replace}[ctx.table["how"]], max(1, CELLS // len(_ours(ctx)))
    if how is not _merge:
        ids = ctx.table.get("ids") or map(values.dumps, rows)
        rows = [{**row, "_id": _digest(id).hex()} for row, id in zip(rows, ids, strict=True)]
    for i in range(0, max(1, len(rows)), size):
        how(ctx, rows[i:i + size])


def read(ctx, limit):
    tab = _find(ctx)
    lines = _load(ctx, tab).lines if tab else {}
    found = (_ours_in(ctx, tab, lines[number]) for number in sorted(lines, reverse=True))
    return list(itertools.islice((row for row in found if row), limit))


def count(ctx):
    tab = _find(ctx)
    return sum(1 for cells in _load(ctx, tab).lines.values() if _ours_in(ctx, tab, cells)) if tab else 0


def _merge(ctx, rows):
    tab, want = _ready(ctx), {}
    for row in rows:
        key = _key(ctx, tab, row)
        if key not in want or row["_v"] > want[key].version:
            want[key] = Want(row["_v"], None if row.get("_deleted") else _cells(ctx, tab, row))
    for _ in range(3):
        keys = _keys(ctx, tab)
        plan = _plan(ctx, tab, keys, want)
        if not plan.requests:
            return
        answer = _send(ctx, plan.requests, tab, [tab.where[name] for name in ctx.table["key"]])
        want = _misplaced(ctx, tab, keys, plan, _after(ctx, tab, answer), want)
        if not want:
            return
        ctx.log("Rows moved in this tab while Racky was writing. Racky is putting them right.", "warn")
        tab = _ready(ctx)
    ctx.retry("Rows keep moving in this tab while Racky writes.", 60)


def _plan(ctx, tab, keys, want):
    requests, new, puts, gone, places = [], {}, {}, {}, collections.defaultdict(list)
    for number, key in keys.items():
        places[key].append(number)
    for key, one in want.items():
        old = [number for number in places[key] if one.anyway or one.version > _version(tab, number)]
        if one.cells is None:
            gone |= dict.fromkeys(old, key)
        elif not places[key]:
            free = (n for n in tab.lines if one.beside and n not in keys and n not in puts and _beside(ctx, tab, n) == one.beside)
            if number := next(free, None):
                puts[number] = key
                requests += _put(tab, number, {tab.where[name]: cell for name, cell in one.cells.items()})
            else:
                new[key] = one.cells
        else:  # a chave já está lá e não é regravada: é por ela que se vê se a linha era mesmo esta
            puts |= dict.fromkeys(old, key)
            cells = {tab.where[name]: cell for name, cell in one.cells.items() if name not in ctx.table["key"]}
            requests += [request for number in old for request in _put(tab, number, cells)]
    if any(one.anyway for one in want.values()):  # um valor que caiu numa linha sem chave
        gone |= {number: None for number in tab.lines if number not in keys and number not in puts and _version(tab, number) >= 0}
    drops, cut = _drop(ctx, tab, gone)
    return Plan([*requests, *_add(tab, [*new.values()]), *drops], puts, new, gone, cut)


def _misplaced(ctx, tab, keys, plan, after, want):
    """O que gravar de novo porque as linhas andaram: o que caiu no lugar errado e o que estava embaixo. Vazio quando deu tudo certo."""
    found = {number: after.get(number - bisect.bisect(plan.cut, number)) for number in plan.puts}
    moved, there, out = {number for number, key in plan.puts.items() if found[number] != key}, set(after.values()), set(plan.gone.values())
    if not moved and not out & there:
        return {}
    hit = {found[number] for number in moved} | ({*keys.values(), *plan.new} - there - out if out & there else set())
    again = {plan.puts[number] for number in moved} | out & there | hit & {*plan.puts.values(), *plan.new, *out}
    first = {key: number for number, key in keys.items()}
    return {key: dataclasses.replace(want[key], anyway=True) for key in again} | {
        key: _as_it_was(ctx, tab, first[key]) for key in hit - again if key in first}


def _as_it_was(ctx, tab, number):
    """O que a linha tinha antes de a nossa gravação cair nela por engano."""
    cells = tab.lines[number]
    was = {name: cells[i].get("effectiveValue", {}) if (i := tab.where[name]) < len(cells) else {} for name in _ours(ctx)}
    return Want(_version(tab, number), was, anyway=True, beside=_beside(ctx, tab, number))


def _beside(ctx, tab, number):
    ours = {tab.where[name] for name in _ours(ctx)}
    return {i: cell["effectiveValue"] for i, cell in enumerate(tab.lines[number]) if i not in ours and cell.get("effectiveValue")}


def _drop(ctx, tab, numbers):
    """Tira linhas, de baixo para cima. Numa aba com colunas de outras pessoas a linha só fica vazia: apagá-la levaria a nota de alguém."""
    ours = {tab.where[name] for name in _ours(ctx)}
    if tab.used - ours:
        return [request for number in numbers for request in _put(tab, number, {i: {} for i in ours})], []
    requests = [{"deleteDimension": {"range": _range(tab, "ROWS", number - 1)}} for number in sorted(numbers, reverse=True)]
    if numbers and len(numbers) >= tab.rows - tab.top:  # o Google recusa apagar todas as linhas abaixo do cabeçalho
        requests.insert(0, {"appendDimension": {"sheetId": tab.id, "dimension": "ROWS", "length": 1}})
    return requests, sorted(numbers)


def _append(ctx, rows):
    tab = _ready(ctx)
    new = _unseen(ctx, tab, rows, tab.lines)
    if new:
        _send(ctx, _add(tab, new))


def _replace(ctx, rows):
    """As linhas desta corrida no lugar das de antes, a partir do cabeçalho: a fórmula que alguém pôs ao lado continua valendo.

    Uma corrida refeita tem os mesmos `_id` e outro `_v`: só as linhas com o `_v` dela contam como já gravadas.
    """
    tab = _ready(ctx)
    run = rows[0].get("_v") if rows else None
    mine = [number for number, cells in tab.lines.items() if run is not None and _at(tab, cells, "_v") == run]  # um pedaço que já chegou
    new, first = _unseen(ctx, tab, rows, mine), max(mine, default=tab.top) + 1
    last = max([first + len(new) - 1, *tab.lines])
    if last < first or mine and not new:
        return
    requests, ours = [], {tab.where[name]: name for name in _ours(ctx)}
    if last > tab.rows:
        requests.append({"appendDimension": {"sheetId": tab.id, "dimension": "ROWS", "length": last - tab.rows}})
    for places in _side_by_side(ours):
        area = {"sheetId": tab.id, "startRowIndex": first - 1, "endRowIndex": last,
                "startColumnIndex": places[0], "endColumnIndex": places[-1] + 1}
        lines = [{"values": [_styled(tab, i, cells[ours[i]]) for i in places]} for cells in new]
        requests.append({"updateCells": {"range": area, "rows": lines, "fields": "userEnteredValue,userEnteredFormat.numberFormat"}})
    _send(ctx, requests)


def _unseen(ctx, tab, rows, numbers):
    """As linhas cujo `_id` não está nestas linhas da aba, já em células."""
    there = {_at(tab, tab.lines[number], "_id") for number in numbers}
    return [_cells(ctx, tab, row) for row in rows if row["_id"] not in there]


# A aba ---------------------------------------------------------------------------------------------------------------------------
def _find(ctx):
    """A aba pedida em `tab`, senão a do endereço colado, senão a primeira. None quando ela não existe."""
    top = str(ctx.config.get("header_row") or 1)
    if not re.fullmatch(r"[1-9]\d{0,5}", top):
        ctx.stop('"header_row" must be the number of the row with the column names, like 1.')
    found = _ask(ctx, "GET", _address(ctx), params={"fields": BOOK})
    try:
        zone = zoneinfo.ZoneInfo(found["properties"]["timeZone"])
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        ctx.stop(f'Racky does not know the time zone of this spreadsheet, {found["properties"]["timeZone"]}. Change it in File, Settings.')
    wanted = str(ctx.config.get("tab") or "").strip().casefold()
    gid = re.search(r"[#?&]gid=(\d+)", str(ctx.config.get("sheet")))
    for sheet in found["sheets"]:
        one = sheet["properties"]
        id, size = one.get("sheetId", 0), one.get("gridProperties", {})
        right = one["title"].strip().casefold() == wanted if wanted else not gid or id == int(gid[1])
        if right and one.get("sheetType", "GRID") == "GRID":
            return Tab(id, one["title"], zone, size["rowCount"], size["columnCount"], int(top), merges=sheet.get("merges") or [])
    return None


def _open(ctx):
    tab = _find(ctx)
    if tab is None:
        wanted = ctx.config.get("tab")
        ctx.stop(f'There is no tab "{wanted}" in this spreadsheet.' if wanted else "There is no tab at this address.")
    return tab


def _ready(ctx):
    """A aba lida inteira, com todas as nossas colunas. Se alguém apagou uma, ela volta."""
    tab = _load(ctx, _open(ctx))
    if all(name in tab.where for name in _ours(ctx)):
        return tab
    prepare(ctx)
    return _load(ctx, _open(ctx))


def _load(ctx, tab):
    for number, cells in _grid(ctx, tab):
        used = [i for i, cell in enumerate(cells) if cell.get("effectiveValue")]
        tab.used |= set(used)
        if number == tab.top:
            for i in used:
                tab.where.setdefault(_slug(_value(tab, cells[i])), i)
            continue
        tab.styles |= {i: cell["effectiveFormat"]["numberFormat"] for i, cell in enumerate(cells) if cell.get("effectiveFormat")}
        if used:
            tab.lines[number] = cells
    return tab


def _grid(ctx, tab):
    """Cada linha da aba, do cabeçalho até o fim: (número, células). Um pedido traz até `CELLS` células, e mais quando só há vazio.

    Se alguém insere ou apaga uma linha entre dois pedidos, tudo abaixo anda. Por isso cada pedido relê a última linha do anterior.
    """
    base = step = max(2, CELLS // tab.columns)
    at, before = tab.top, None
    while at <= tab.rows:
        if ctx.hurry():
            ctx.stop('This tab is too large to read in one call. Set "runs": "job" on this node.')
        first, last = at if before is None else at - 1, min(tab.rows, at + step - 1)
        area = f"{_quoted(tab)}!A{first}:{_letters(tab.columns - 1)}{last}"
        found = _ask(ctx, "GET", _address(ctx), params={"ranges": area, "fields": GRID})
        lines = [line.get("values") or [] for line in found["sheets"][0]["data"][0].get("rowData") or ()]
        lines += [[] for _ in range(last - first + 1 - len(lines))]
        if before is not None and lines.pop(0) != before:
            ctx.retry("Rows moved in this tab while Racky was reading it.", 30)
        yield from enumerate(lines, at)
        full = any(cell.get("effectiveValue") for cells in lines for cell in cells)
        at, before, step = last + 1, lines[-1], base if full else min(step * 2, base * 8)


def _ours(ctx):
    return [*ctx.table["columns"], "_v", *(["_id"] if ctx.table["how"] != "merge" else [])]


def _ours_in(ctx, tab, cells):
    """O que há nas nossas colunas desta linha, com o tipo de cada uma. Vazio = a linha não é nossa."""
    row = {name: values.rich(_at(tab, cells, name), kind) for name, kind in ctx.table["columns"].items()}
    return row if any(value is not None for value in row.values()) else {}


def _at(tab, cells, name):
    i = tab.where.get(name, len(cells))
    return _value(tab, cells[i]) if i < len(cells) else None


def _key(ctx, tab, row):
    """A chave como a aba a devolve: hora arredondada como lá, 12 igual a "12"."""
    key = []
    for name in ctx.table["key"]:
        cell = _cell(tab, row.get(name))
        kind = {"numberFormat": {"type": cell.get("moment", "")}}
        key.append(_text(_value(tab, {"effectiveValue": _plain(cell), "effectiveFormat": kind})))
        if not key[-1]:
            ctx.stop(f'A row has no "{name}", and that column is the key of this tab.')
    return tuple(key)


def _keys(ctx, tab):
    """número da linha → chave, das linhas que têm uma."""
    keys = {number: tuple(_text(_at(tab, cells, name)) for name in ctx.table["key"]) for number, cells in tab.lines.items()}
    return {number: key for number, key in keys.items() if all(key)}


def _version(tab, number):
    """Uma linha que a pessoa digitou não tem versão: qualquer uma é mais nova."""
    version = _at(tab, tab.lines[number], "_v")
    return version if isinstance(version, int) else -1


def _after(ctx, tab, answer):
    """O mesmo que `_keys`, lido na resposta da gravação."""
    columns = {}
    for data in answer["updatedSpreadsheet"]["sheets"][0]["data"]:
        cells = [(line.get("values") or [{}])[0] for line in data.get("rowData") or ()]
        columns[data.get("startColumn", 0)] = [_text(_value(tab, cell)) for cell in cells]
    keys = enumerate(zip(*(columns[tab.where[name]] for name in ctx.table["key"])), tab.top + 1)
    return {number: key for number, key in keys if all(key)}


# Pedidos de gravação -------------------------------------------------------------------------------------------------------------
def _put(tab, number, cells):
    """Grava valores numa linha que já existe, um pedido por trecho de colunas vizinhas. O formato que a pessoa escolheu fica."""
    requests, old = [], tab.lines.get(number, [])
    for places in _side_by_side(cells):
        requests.append(_update(tab, number, places[0], [{"userEnteredValue": _plain(cells[i])} for i in places], "userEnteredValue"))
    for i, cell in cells.items():
        style = old[i].get("effectiveFormat", {}).get("numberFormat", {}) if i < len(old) else {}
        if cell.get("moment") and style.get("type") not in MOMENTS:  # sem formato de data a pessoa veria 46379.5
            requests.append(_update(tab, number, i, [_styled(tab, i, cell)], "userEnteredFormat.numberFormat"))
    return requests


def _update(tab, number, column, cells, fields):
    start = {"sheetId": tab.id, "rowIndex": number - 1, "columnIndex": column}
    return {"updateCells": {"start": start, "rows": [{"values": cells}], "fields": fields}}


def _add(tab, rows):
    """Linhas novas depois da última com dado, com o formato das de cima."""
    if not rows:
        return []
    lines, width = [], max(tab.where[name] for name in rows[0]) + 1
    for cells in rows:
        at = {tab.where[name]: cell for name, cell in cells.items()}
        lines.append({"values": [_styled(tab, i, at.get(i, {})) for i in range(width)]})
    return [{"appendCells": {"sheetId": tab.id, "rows": lines, "fields": "userEnteredValue,userEnteredFormat.numberFormat"}}]


def _styled(tab, i, cell):
    style = tab.styles.get(i, {})
    if cell.get("moment") and style.get("type") not in MOMENTS:
        style = {"type": cell["moment"]}
    return {"userEnteredValue": _plain(cell), **({"userEnteredFormat": {"numberFormat": style}} if style else {})}


def _plain(cell):
    return {name: value for name, value in cell.items() if name != "moment"}


def _side_by_side(places):
    """{0, 1, 2, 5, 6} → [[0, 1, 2], [5, 6]]"""
    return [[i for _, i in group] for _, group in itertools.groupby(enumerate(sorted(places)), key=lambda pair: pair[1] - pair[0])]


def _range(tab, dimension, index):
    return {"sheetId": tab.id, "dimension": dimension, "startIndex": index, "endIndex": index + 1}


# Valores -------------------------------------------------------------------------------------------------------------------------
def _value(tab, cell):
    """O valor como a pessoa o vê: data em ISO, porcentagem com %, erro de fórmula vazio."""
    found = cell.get("effectiveValue") or {}
    if "numberValue" not in found:
        return found.get("stringValue") or found.get("boolValue")
    number, kind = found["numberValue"], cell.get("effectiveFormat", {}).get("numberFormat", {}).get("type")
    if kind in MOMENTS:
        return _moment(number, kind, tab.zone)
    if kind == "PERCENT":
        return f"{_text(Decimal(repr(number)) * 100)}%"
    return int(number) if abs(number) < 2 ** 53 and number == int(number) else number


def _moment(serial, kind, zone):
    if kind == "TIME":  # hora do dia ou duração
        seconds = abs(round(serial * 86400))
        return f"{'-' if serial < 0 else ''}{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    try:
        at = EPOCH + dt.timedelta(milliseconds=round(serial * 86_400_000))
    except OverflowError:
        return serial
    return at.date().isoformat() if kind == "DATE" else values.plain(at.replace(tzinfo=zone))


def _cells(ctx, tab, row):
    long = [name for name in ctx.table["columns"] if isinstance(row.get(name), str) and len(row[name]) > TEXT]
    if long:
        ctx.log(f'"{long[0]}" has more than 50,000 characters, and a cell does not take more. The end was cut.', "warn")
    return {name: _cell(tab, row.get(name)) for name in _ours(ctx)}


def _cell(tab, value):
    """O valor no formato da API. Texto vai como texto: `=1+1` não vira fórmula. Inteiro longo demais também, senão a planilha arredonda."""
    if value is None or isinstance(value, Decimal) and not value.is_finite():
        return {}
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, dt.datetime):
        return {"numberValue": (value.astimezone(tab.zone).replace(tzinfo=None) - EPOCH) / dt.timedelta(days=1), "moment": "DATE_TIME"}
    if isinstance(value, dt.date):
        return {"numberValue": (value - EPOCH.date()).days, "moment": "DATE"}
    if isinstance(value, (float, Decimal)) or isinstance(value, int) and abs(value) < 2 ** 53:
        return {"numberValue": value if isinstance(value, int) else float(value)}
    text = value if isinstance(value, str) else values.dumps(value) if isinstance(value, (dict, list)) else str(values.plain(value))
    return {"stringValue": text[:TEXT]}


def _text(value):
    """Como comparar uma chave: 12, 12.0 e "12" são a mesma."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return format(Decimal(str(value)).normalize(), "f")
    return "" if value is None else str(value).strip()


def _slug(name):
    """`Order total` e `order_total` são a mesma coluna: a pessoa pode deixar o cabeçalho bonito. Só sai acento, nunca uma letra."""
    plain = "".join(one for one in unicodedata.normalize("NFKD", str(name)) if not unicodedata.combining(one)).casefold()
    return ("_" if plain.startswith("_") else "") + re.sub(r"[\W_]+", "_", plain).strip("_")


def _letters(i):
    """0 → A, 25 → Z, 26 → AA."""
    return (_letters(i // 26 - 1) if i > 25 else "") + chr(65 + i % 26)


def _quoted(tab):
    return "'" + tab.title.replace("'", "''") + "'"


# O Google ------------------------------------------------------------------------------------------------------------------------
def _address(ctx):
    sheet = str(ctx.config.get("sheet") or "").strip()
    found = re.search(r"/d/([\w-]{20,})", sheet) or re.fullmatch(r"([\w-]{20,})", sheet)
    if not found:
        ctx.stop('"sheet" must be the address of the spreadsheet, copied from the browser while you edit it.')
    return f"{API}/{found[1]}"


def _send(ctx, requests, tab=None, columns=()):
    """Um pedido só. Não repete sozinho: repetir às cegas um "apague a linha 7" apagaria outra. Quem chama lê a aba de novo."""
    body = {"requests": requests}
    if columns:
        areas = [f"{_quoted(tab)}!{_letters(i)}{tab.top + 1}:{_letters(i)}" for i in columns]
        body |= {"includeSpreadsheetInResponse": True, "responseIncludeGridData": True, "responseRanges": areas}
    fields = f"updatedSpreadsheet({GRID})" if columns else "spreadsheetId"
    return _ask(ctx, "POST", f"{_address(ctx)}:batchUpdate", json=body, params={"fields": fields}, tries=1)


def _ask(ctx, method, address, tries=9, **options):
    """O limite do Google é por minuto: nove tentativas esperam mais que isso."""
    try:
        return ctx.http.request(method, address, tries=tries, timeout=180, **options).json()
    except HTTPError as error:
        _refused(ctx, error)


def _refused(ctx, error):
    body = error.json()
    found = body.get("error") if isinstance(body, dict) else None
    found = found if isinstance(found, dict) else {}
    said = " ".join(str(found.get("message") or error).split())[:300]
    reasons = {one.get("reason") for one in found.get("details") or () if isinstance(one, dict)}
    if "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in reasons:
        ctx.sign_in("Google did not give Racky access to your spreadsheets. Sign in again and leave that box checked.")
    if "SERVICE_DISABLED" in reasons:
        ctx.stop("The Google Sheets API is off in the Google Cloud project of this sign-in. Turn it on there and try again.")
    if error.status == 403:
        ctx.stop("This Google account cannot open or edit the spreadsheet. Ask its owner to share it with you.")
    if error.status == 404:
        ctx.stop("There is no spreadsheet at this address, or it was deleted.")
    if "not supported for this document" in said:
        ctx.stop("This is an Excel file. Open it in Google Sheets, choose File, Save as Google Sheets, and use the new address.")
    if error.status == 400:
        ctx.stop(f"Google Sheets did not accept this: {said}")
    raise error
