"""Notion: as páginas de um banco de dados (fonte) ou o banco onde as linhas chegam (destino).

As colunas são as propriedades do banco, com o tipo que têm lá: "Order total" vira order_total, 12% vira 12, uma pessoa vira o e-mail dela.
O Notion não grava por chave. Quem faz "mesma chave, uma página" é este arquivo: procura antes, e não repete às cegas o pedido que cria.
"""

import datetime as dt
import itertools
import re
import unicodedata

from racky import clean, values
from racky.http import HTTPError

API = "https://api.notion.com/v1"
VERSION = {"notion-version": "2026-12-01"}
OVERLAP = 300    # segundos relidos a cada vez: o Notion guarda a hora sem os segundos
PAGE = 100
LOOK = 50        # chaves procuradas por pedido
FIRST = 25       # de uma lista de pessoas ou de ligações, a página só traz as 25 primeiras
PIECE = 1000     # letras por pedaço de um texto longo: cabem 2.000, e um emoji pode contar por duas
OURS = ("page_id", "url", "created_at", "edited_at")
PLAIN = (None, "number", "number_with_commas")  # os outros formatos de número são moedas, menos a porcentagem
NEW = {"integer": "number", "decimal": "number", "boolean": "checkbox", "date": "date", "time": "date"}  # o resto é texto
KEYS = ("title", "rich_text", "number", "date", "email", "phone_number", "url")  # onde se procura um valor igual
WRITES = (*KEYS, "checkbox", "select", "status", "multi_select", "relation")
QUIET = {"notifications": {"mode": "silent"}}  # mil linhas não podem virar mil avisos no telefone de quem segue o banco


# Fonte ---------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    """Na ordem em que as páginas nasceram, que não muda. Na ordem da edição, uma página editada no meio da leitura sairia do lugar."""
    source = _source(ctx)
    columns, place = _columns(source, OURS), {"began": _minute(ctx.now - OVERLAP), **(ctx.cursor or {"since": _start(ctx)})}
    while True:
        answer = _query(ctx, source, columns, place)
        if answer is None:  # o Notion não guarda para sempre uma leitura parada no meio
            place = {**place, "from": place["last"], "next": None}
            continue
        following = _following(ctx, place, answer)
        ctx.cursor = following or {"since": place["began"]}
        yield {"pages": [_row(ctx, columns, page) for page in answer["results"]]}
        if not following or ctx.hurry():
            return
        place = following


def _following(ctx, place, answer):
    """De onde continuar, ou None no fim. Uma consulta para em 10.000 páginas e avisa: a próxima começa no minuto em que ela parou."""
    last = answer["results"][-1]["created_time"] if answer["results"] else place.get("last")
    cut = place.get("cut") or (answer.get("request_status") or {}).get("type") == "incomplete"
    if answer["has_more"]:
        return {**place, "next": answer["next_cursor"], "last": last, "cut": cut}
    if cut and last == place.get("from"):
        ctx.stop('Over 10,000 pages were created in the same minute, and Notion does not list them all. Use a later date in "start_from".')
    return {**place, "from": last, "next": None, "last": last, "cut": False} if cut else None


def rows(ctx, event):
    """O aviso diz só qual página mudou, e pode chegar fora de ordem: vale o que a página diz agora."""
    parent = (event.body.get("data") or {}).get("parent") or {}
    if not event.type.startswith("page.") or event.type != "page.moved" and not _ours(ctx, parent.get("id")):
        return {}  # a conexão avisa do que acontece em todos os lugares que ela vê
    id = event.body["entity"]["id"]
    gone = {"pages": [{"page_id": id, "_deleted": True}]}
    page = _ask(ctx, "GET", f"pages/{id}", none=(404,))
    if page is None or page["in_trash"] or not _ours(ctx, page["parent"].get("database_id")):
        return gone
    source = _ask(ctx, "GET", f"data_sources/{page['parent']['data_source_id']}")
    if ctx.config.get("source") not in (None, "", _told(source["title"])):  # é de outra fonte do mesmo banco
        return gone if event.type == "page.moved" else {}
    return {"pages": [_row(ctx, _columns(source, OURS), page)]}


def _ours(ctx, id):
    return (id or "").replace("-", "") == _database(ctx)


def _row(ctx, columns, page):
    times = {"created_at": clean.time(page["created_time"]), "edited_at": clean.time(page["last_edited_time"])}
    return {"page_id": page["id"], "url": page["url"], **times, **_cells(ctx, columns, page)}


def _cells(ctx, columns, page):
    """A propriedade que não veio, porque alguém trocou o nome dela agora mesmo, fica de fora: vazia, ela apagaria o que já foi gravado.
    E um valor que não dá para ler, como o ano 0026 de quem digitou 26, não pode parar o banco inteiro."""
    given, row = page["properties"], {}
    for column, property in columns.items():
        if property["name"] in given:
            try:
                row[column] = _value(property, _whole(ctx, page, given[property["name"]]))
            except clean.Unreadable as error:
                row[column] = None
                ctx.log(f"{column} of {page['url']} stays empty: {error}", "warn")
    return row


def _whole(ctx, page, given):
    """As ligações e as pessoas que passam das 25 primeiras vêm de outro endereço."""
    kind, items, at = given["type"], [], None
    if kind not in ("relation", "people") or len(given[kind]) < FIRST:
        return given
    while True:
        answer = _ask(ctx, "GET", f"pages/{page['id']}/properties/{given['id']}", params={"page_size": PAGE, "start_cursor": at})
        items += [item[kind] for item in answer["results"]]
        if not answer["has_more"]:
            return {**given, kind: items}
        at = answer["next_cursor"]


def _value(property, given):
    """O valor de uma propriedade, no tipo dela. O resultado de uma fórmula vem no mesmo formato, um nível abaixo."""
    kind = given["type"]
    value = given.get(kind)
    if value is None or kind == "unsupported":  # uma conta grande demais para o Notion fazer pela API
        return None
    match kind:
        case "formula" | "rollup":
            return _value(property, value)
        case "array":
            return [_value({}, one) for one in value] or None
        case "title" | "rich_text":
            return clean.text(_told(value))
        case "number":
            return _number((property.get("number") or {}).get("format"), value)
        case "date":
            return _moment(value[property.get("part", "start")], value.get("time_zone"))
        case "created_time" | "last_edited_time":
            return clean.time(value)
        case "select" | "status":
            return value["name"]
        case "multi_select" | "files":
            return [one["name"] for one in value] or None  # o endereço de cada arquivo vence em uma hora
        case "people":
            return [_person(one) for one in value] or None
        case "created_by" | "last_edited_by":
            return _person(value)
        case "relation":
            return [one["id"] for one in value] or None
        case "unique_id":
            return f"{value['prefix']}-{value['number']}" if value.get("prefix") else str(value["number"])
        case "verification":
            return value["state"]
        case "email" | "phone_number" | "url":
            return _typed(kind, value)
    return clean.text(value) if isinstance(value, str) else value


def _number(format, value):
    if format == "percent":
        return clean.percent(value, fraction=True)
    return clean.number(value) if format in PLAIN else clean.money(value)


def _moment(text, zone):
    """A mesma propriedade guarda um dia numa página e um dia com hora na outra."""
    return clean.time(text, zone=zone) if text and len(text) > 10 else clean.date(text)


def _typed(kind, value):
    """O Notion não confere o que a pessoa digita nestes campos. O que não dá para ler fica como ela escreveu."""
    try:
        return {"email": clean.email, "phone_number": clean.phone, "url": clean.url}[kind](value)
    except clean.Unreadable:
        return clean.text(value)


def _person(one):
    return (one.get("person") or {}).get("email") or one.get("name") or one["id"]


def _told(parts):
    return "".join(part["plain_text"] for part in parts)


def test(ctx):
    who = _ask(ctx, "GET", "users/me")
    return {"account": (who.get("bot") or {}).get("workspace_name") or who.get("name") or who["id"]}


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    _ready(ctx)


def write(ctx, rows):
    """Procura as chaves, pula o que não é mais novo do que está lá e grava uma página por pedido. Uma volta interrompida continua daí."""
    source, names, done = _ready(ctx), ctx.table["key"], False
    places = _places(source)
    key = [places[name] for name in names]
    for start in range(0, len(rows), LOOK):
        some = {tuple(_same(property, row[name]) for property, name in zip(key, names)): row for row in rows[start:start + LOOK]}
        stored = _stored(ctx, source, key, some)
        for name, row in some.items():
            version, id = stored.get(name, (-1, None))
            if row["_v"] <= version or row.get("_deleted") and not id:
                continue
            if done and ctx.hurry():
                ctx.retry("Notion takes one page at a time. The rest goes in the next turn.", 1)
            done = True
            if row.get("_deleted"):
                _ask(ctx, "PATCH", f"pages/{id}", json={"in_trash": True})
            elif id:
                _ask(ctx, "PATCH", f"pages/{id}", json={"properties": _fields(places, row), **QUIET})
            else:
                _create(ctx, source, name, _fields(places, row))


def _create(ctx, source, name, fields):
    """Repetir faria duas páginas. Se a resposta se perder, a próxima volta procura pela chave e acha a que foi criada."""
    title = next(property["name"] for property in source["properties"].values() if property["type"] == "title")
    named = {title: {"title": _cell({"type": "title"}, " ".join(name))}, **fields}  # sem título ela apareceria como "New page"
    parent = {"type": "data_source_id", "data_source_id": source["id"]}
    _ask(ctx, "POST", "pages", json={"parent": parent, "properties": named, **QUIET}, tries=1)


def read(ctx, limit):
    source = _source(ctx)
    columns, newest = _columns(source), {"property": "_v"} if "_v" in source["properties"] else {"timestamp": "last_edited_time"}
    pages = _pages(ctx, source, _names(columns), sorts=[{**newest, "direction": "descending"}])
    return [_cells(ctx, columns, page) for page in itertools.islice(pages, limit)]


def count(ctx):
    ctx.stop("Notion does not say how many pages a database has.")


def _ready(ctx):
    """A fonte de dados com uma propriedade para cada coluna. Cria a que falta, até uma que alguém apagou à mão; o resto fica como está."""
    source, key = _source(ctx), ctx.table["key"]
    kinds = {**ctx.table["columns"], "_v": "integer"}
    missing = {name: {_new(kind, name in key): {}} for name, kind in kinds.items() if name not in _places(source)}
    if missing:
        source = _ask(ctx, "PATCH", f"data_sources/{source['id']}", json={"properties": missing})
    places = _places(source)
    for name, kind in kinds.items():
        type = places[name]["type"]
        if name in key and (type not in KEYS or type == "date" and kind == "time"):
            ctx.stop(f'Notion cannot find a page by "{name}". Change that property to text, or choose another key.')
        if type not in WRITES or name == "_v" and type != "number":
            ctx.stop(f'Notion does not let Racky fill "{places[name]["name"]}". Rename that property, or leave the column "{name}" out.')
    return source


def _new(kind, key):
    type = NEW.get(kind, "rich_text")
    return "rich_text" if key and kind in ("boolean", "time") else type


def _stored(ctx, source, key, some):
    """Chave → (_v, página) do que já está lá. Se alguém duplicou uma página à mão, vale a que tem o maior _v."""
    asked, found = {"or": [_is(key, name) for name in some]}, {}
    for page in _pages(ctx, source, [*(property["name"] for property in key), "_v"], filter=asked):
        cells = page["properties"]
        name = tuple(_same(property, _plain(cells[property["name"]])) for property in key)
        found[name] = max(found.get(name, (-1, "")), (cells["_v"]["number"] or 0, page["id"]))
    return found


def _plain(given):
    """O que está escrito na propriedade, sem limpar: é assim que duas chaves se comparam."""
    value = given[given["type"]]
    if given["type"] in ("title", "rich_text"):
        return _told(value)
    return value["start"] if value and given["type"] == "date" else value


def _same(property, value):
    """O valor de uma chave escrito sempre igual, como a propriedade o guarda: num número, 5 e 5.00 são um só."""
    if property["type"] == "number":
        return format(clean.number(value).normalize(), "f")
    return clean.date(value).isoformat() if property["type"] == "date" else _text(value)


def _is(key, name):
    tests = [{"property": property["name"], property["type"]: {"equals": float(value) if property["type"] == "number" else value}}
             for property, value in zip(key, name)]
    return tests[0] if len(tests) == 1 else {"and": tests}


def _fields(places, row):
    return {places[name]["name"]: {places[name]["type"]: _cell(places[name], value)} for name, value in row.items()}


def _cell(property, value):
    """Um valor nosso no formato da propriedade. Para apagar, o Notion quer uma lista vazia onde cabem vários valores, e null nas outras."""
    kind = property["type"]
    some = [one for one in (value if isinstance(value, list) else [value]) if one is not None]
    match kind:
        case "checkbox":
            return bool(value)
        case "multi_select":
            return [{"name": str(one)} for one in some]
        case "relation":
            return [{"id": str(one)} for one in some]
        case "title" | "rich_text":
            text = _text(value) if some else ""
            return [{"type": "text", "text": {"content": text[at:at + PIECE]}} for at in range(0, len(text), PIECE)]
    if value is None:
        return None
    match kind:
        case "number":
            return float(clean.number(value)) / (100 if (property.get("number") or {}).get("format") == "percent" else 1)
        case "date":
            return {"start": _text(value)}
        case "select" | "status":
            return {"name": _text(value)}
    return _text(value)


def _text(value):
    return values.dumps(value) if isinstance(value, (dict, list)) else str(values.plain(value))


# O Notion ------------------------------------------------------------------------------------------------------------------------
def _ask(ctx, method, path, none=(), **request):
    """O corpo da resposta, ou None nos estados em `none`. Todo pedido pode ser repetido, menos o que cria uma página, que usa `tries=1`."""
    try:
        return ctx.http.request(method, f"{API}/{path}", headers=VERSION, repeat=True, **request).json()
    except HTTPError as error:
        if error.status in none:
            return None
        said = error.json() if isinstance(error.json(), dict) else {}
        why = f"{said.get('code')}: {said.get('message')}"
        if error.status in (409, 529):  # outra pessoa mexeu na mesma coisa agora, ou o Notion está cheio
            ctx.retry(f"Notion could not do it now. {why}", error.retry_after)
        if error.status in (403, 404):
            ctx.stop(f"Notion did not allow this. Check the address and, in the menu of the database, add your connection to it. {why}")
        if error.status == 400:
            ctx.stop(f"Notion refused: {why}")
        raise


def _query(ctx, source, columns, place):
    """Uma parte do que mudou desde `since` e nasceu desde `from`, ou None quando a leitura que estava no meio não vale mais."""
    after = {"last_edited_time": place["since"], "created_time": place.get("from")}
    asked = {"sorts": [{"timestamp": "created_time", "direction": "ascending"}]}
    if any(after.values()):
        asked["filter"] = {"and": [{"timestamp": name, name: {"on_or_after": at}} for name, at in after.items() if at]}
    if place.get("next"):
        asked["start_cursor"] = place["next"]
    return _list(ctx, source, _names(columns), asked, none=(400,) if place.get("next") else ())


def _pages(ctx, source, names, **asked):
    """Todas as páginas de uma consulta."""
    while True:
        answer = _list(ctx, source, names, asked)
        yield from answer["results"]
        if not answer["has_more"]:
            return
        asked["start_cursor"] = answer["next_cursor"]


def _list(ctx, source, names, asked, none=()):
    """Sem dizer quais propriedades queremos, viria só o título."""
    return _ask(ctx, "POST", f"data_sources/{source['id']}/query", none, params={"filter_properties": names},
                json={"page_size": PAGE, "result_type": "page", **asked})


def _names(columns):
    return list(dict.fromkeys(property["name"] for property in columns.values()))


def _database(ctx):
    """O id são os últimos 32 algarismos antes do `?`. O que vem depois é o da vista."""
    path = str(ctx.config.get("database") or "").partition("?")[0].partition("#")[0]
    found = re.search(r"[0-9a-f]{32}$", path.strip("/ ").replace("-", "").lower())
    return found[0] if found else ctx.stop('"database" must be the address of the database, like https://app.notion.com/p/Orders-1a44...')


def _source(ctx):
    """Um banco do Notion guarda uma ou mais fontes de dados, e são elas que têm propriedades e páginas."""
    asked, found = str(ctx.config.get("source") or "").strip(), _ask(ctx, "GET", f"databases/{_database(ctx)}")["data_sources"]
    some = [one["id"] for one in found if asked in ("", one["name"])]
    if len(some) != 1:
        ctx.stop(f'Which data source? This database has {", ".join(one["name"] for one in found)[:200] or "none"}. Write one in "source".')
    return _ask(ctx, "GET", f"data_sources/{some[0]}")


def _columns(source, taken=()):
    """Coluna → propriedade. "Order total (R$)" vira order_total_r, e a segunda que daria no mesmo nome ganha _2. Uma data dá duas."""
    found = {}
    for property in sorted(source["properties"].values(), key=lambda one: (one["type"] != "title", one["name"])):  # a ordem deles varia
        if property["type"] == "button" or property["name"] == "_v":
            continue
        name = _slug(property["name"]) or _slug(property["id"])
        name = f"column_{name}" if name[0].isdigit() else name
        free, n = name, 1
        while free in found or free in taken:
            n += 1
            free = f"{name}_{n}"
        found[free] = property
        if property["type"] == "date":
            found[f"{free}_end"] = {**property, "part": "end"}
    return found


def _slug(text):
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace("e-mail", "email")
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:50]


def _places(source):
    """Onde entra cada coluna nossa: na propriedade com o nome igual ou, sem ela, na que daria aquele nome."""
    alike = {column: property for column, property in _columns(source).items() if "part" not in property}
    return {**alike, **source["properties"]}


def _start(ctx):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return f"{dt.date.fromisoformat(asked)}T00:00:00Z" if asked else None
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')


def _minute(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:00Z")
