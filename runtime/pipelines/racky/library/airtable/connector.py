"""Airtable: os registros de uma tabela (fonte) ou a tabela onde as linhas chegam (destino).

As colunas são as da própria tabela, com o tipo que têm lá: "Order total" vira order_total, e dinheiro vira dinheiro. O Airtable não manda
célula vazia nem caixa desmarcada; aqui as duas vão assim mesmo, senão o valor antigo ficaria para sempre no destino.
"""

import datetime as dt
import re
import unicodedata
import urllib.parse

from racky import clean, values

API = "https://api.airtable.com/v0"
OVERLAP = 300      # segundos relidos a cada vez: o relógio do Airtable não é o nosso
PAGE = 100
LOOK = 50          # chaves procuradas por pedido
BATCH = 10         # o máximo que o Airtable grava por pedido
CHANGES = 50       # e o máximo de mudanças que ele lista
OURS = ("record_id", "created_at")
MOVED = "IF(LAST_MODIFIED_TIME(),LAST_MODIFIED_TIME(),CREATED_TIME())"  # um registro que nasceu vazio não tem hora de mudança
NEW = {            # tipo da nossa coluna → campo que se cria no Airtable
    "integer": {"type": "number", "options": {"precision": 0}},
    "decimal": {"type": "number", "options": {"precision": 2}},
    "boolean": {"type": "checkbox", "options": {"icon": "check", "color": "greenBright"}},
    "date": {"type": "date", "options": {"dateFormat": {"name": "iso"}}},
    "time": {"type": "dateTime", "options": {"dateFormat": {"name": "iso"}, "timeFormat": {"name": "24hour"}, "timeZone": "utc"}},
    "json": {"type": "multilineText"},
}
KEYS = ("singleLineText", "multilineText", "singleSelect", "number", "date")  # os únicos campos em que o Airtable aceita procurar
TEXT = ("singleLineText", "multilineText", "richText", "singleSelect", "email", "url", "phoneNumber")
CLOSED = "Airtable closed the list before the end."


# Fonte ---------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    """O Airtable não diz quando um registro mudou, mas filtra por isso. `began` é a hora em que esta leitura começou."""
    place = {"began": _written(ctx.now - OVERLAP), **(ctx.cursor or {"since": _start(ctx)})}
    columns = None
    while True:
        answer = _list(ctx, place)
        if answer is None:  # uma lista fica aberta poucos minutos: depois disso, continuar é começar de novo
            place.pop("offset", None)
            answer = _list(ctx, place) or ctx.retry(CLOSED)
        if answer["records"] and columns is None:  # sem novidade é um pedido só: o plano grátis tem 1.000 por mês
            columns = _columns(_table(ctx), OURS)
        rows = [{**_row(ctx, columns, record), **_again(record, place)} for record in answer["records"]]
        more = answer.get("offset")
        ctx.cursor = place = {**place, "offset": more} if more else {"since": place["began"]}
        yield {"records": rows}
        if not more or ctx.hurry():
            return


def rows(ctx, event):
    """O aviso só diz que algo mudou, e não em qual registro. O que mudou está na lista de mudanças do webhook."""
    table, alive = _table(ctx), {}  # registro → ainda existe?
    for change in _changes(ctx, event.body["webhook"]["id"], event.at - 2 * OVERLAP):
        what = change.get("changedTablesById", {}).get(table["id"], {})
        for id in what.get("destroyedRecordIds", ()):
            alive.setdefault(id, False)
        for id in (*what.get("createdRecordsById", ()), *what.get("changedRecordsById", ())):
            alive.setdefault(id, True)
    asked, columns = [f"RECORD_ID()={_quoted(id)}" for id, here in alive.items() if here], _columns(table, OURS)
    found = [_row(ctx, columns, record) for at in range(0, len(asked), PAGE) for record in _find(ctx, asked[at:at + PAGE])]
    return {"records": found + [{"record_id": id, "_deleted": True} for id, here in alive.items() if not here]}


def _changes(ctx, id, since):
    """As mudanças, da mais nova até `since`. A lista do Airtable só anda para a frente, então voltamos 50 por vez."""
    hooks = f"bases/{_base(ctx)}/webhooks"
    end = next((hook["cursorForNextPayload"] for hook in _ask(ctx, "GET", hooks)["webhooks"] if hook["id"] == id), 1)
    while end > 1:
        found, at = [], max(1, end - CHANGES)
        start = at
        while at < end:
            page = _ask(ctx, "GET", f"{hooks}/{id}/payloads", params={"cursor": at, "limit": end - at})
            found += page["payloads"]
            if page["cursor"] <= at or page["cursor"] > end:  # as de mais de uma semana já foram apagadas
                start = 1
                break
            at = page["cursor"]
        for change in reversed(found):
            if clean.time(change["timestamp"]).timestamp() < since:
                return
            yield change
        end = start


def _again(record, place):
    """Um registro antigo pode ter voltado a ser como já foi um dia. Sem esta marca, o motor acharia que ele não traz novidade."""
    old = place["since"] and record["createdTime"].replace("T", " ") < place["since"]
    return {"_read": place["began"]} if old else {}


def _row(ctx, columns, record):
    return {"record_id": record["id"], "created_at": clean.time(record["createdTime"]), **_cells(ctx, columns, record)}


def _cells(ctx, columns, record):
    """Um valor que não dá para ler, como o ano 0026 de quem digitou 26, não pode parar a tabela inteira."""
    row = {}
    for column, field in columns.items():
        try:
            row[column] = _value(field, record["fields"].get(field["id"]))
        except clean.Unreadable as error:
            row[column] = None
            ctx.log(f"{column} of {record['id']} stays empty: {error}", "warn")
    return row


def _value(field, cell):
    """O valor de uma célula, no tipo do campo dela."""
    kind, options = field["type"], field.get("options") or {}
    if options.get("result") and kind != "multipleLookupValues":  # calculado: vale o tipo do resultado
        return _value(options["result"], cell)
    if kind == "checkbox":
        return bool(cell)
    if cell is None or isinstance(cell, dict) and cell.keys() & {"error", "specialValue"}:  # uma conta que não deu certo
        return None
    match kind:
        case "currency":
            return clean.money(cell)
        case "percent":
            return clean.percent(cell, fraction=True)
        case "number" | "count" | "rating" | "duration" | "autoNumber":
            return clean.integer(cell) if cell == int(cell) and not options.get("precision") else clean.number(cell)
        case "date":
            return clean.date(cell)
        case "dateTime" | "createdTime" | "lastModifiedTime":
            return clean.time(cell)
        case "singleCollaborator" | "createdBy" | "lastModifiedBy":
            return _person(cell)
        case "multipleCollaborators":
            return [_person(one) for one in cell]
        case "multipleAttachments":
            return [file["filename"] for file in cell]  # o endereço de cada arquivo vence em duas horas
        case "barcode" | "aiText":
            return cell.get("text") or cell.get("value")
        case "email" | "phoneNumber" | "url":
            return _typed(kind, cell)
    return clean.text(cell) if isinstance(cell, str) else cell


def _typed(kind, cell):
    """O Airtable não confere o que a pessoa digita nestes campos. O que não dá para ler fica como ela escreveu."""
    try:
        return {"email": clean.email, "phoneNumber": clean.phone, "url": clean.url}[kind](cell)
    except clean.Unreadable:
        return clean.text(cell)


def _person(cell):
    return cell.get("email") or cell.get("name") or cell["id"]


# Webhook -------------------------------------------------------------------------------------------------------------------------
def register(ctx, address):
    """O segredo só aparece na criação: se já existe um webhook com este endereço, sai o velho e entra um novo. Ele vive 7 dias."""
    hooks = f"bases/{_base(ctx)}/webhooks"
    for hook in _ask(ctx, "GET", hooks)["webhooks"]:
        if hook["notificationUrl"] == address:
            unregister(ctx, hook)
    watch = {"filters": {"dataTypes": ["tableData"], "recordChangeScope": _table(ctx)["id"]}}
    made = _ask(ctx, "POST", hooks, json={"notificationUrl": address, "specification": {"options": watch}})
    until = clean.time(made.get("expirationTime"))
    return {"id": made["id"], "secret": made["macSecretBase64"], "expires_at": until and int(until.timestamp())}


def unregister(ctx, registered):
    """Pergunta antes se ele ainda existe: ele vence sozinho, e para o que não existe o Airtable responde 403, como para o que é proibido."""
    hooks = f"bases/{_base(ctx)}/webhooks"
    if any(hook["id"] == registered["id"] for hook in _ask(ctx, "GET", hooks)["webhooks"]):
        ctx.http.delete(f"{API}/{hooks}/{registered['id']}", ok=(200, 204, 404))


def test(ctx):
    who = _ask(ctx, "GET", "meta/whoami")
    return {"account": who.get("email") or who["id"]}


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    _ready(ctx)


def write(ctx, rows):
    """Procura as chaves, fica com o que é mais novo do que está lá e grava de 10 em 10. Uma volta interrompida continua daí."""
    places, names = _places(_ready(ctx)), ctx.table["key"]
    key = [places[name] for name in names]
    for start in range(0, len(rows), LOOK):
        some = {tuple(_same(field, row[name]) for field, name in zip(key, names)): row for row in rows[start:start + LOOK]}
        stored = _stored(ctx, key, places["_v"], some)
        due = {name: row for name, row in some.items() if row["_v"] > stored.get(name, (-1, ""))[0]}
        gone = [stored[name][1] for name, row in due.items() if row.get("_deleted") and name in stored]
        for at in range(0, len(gone), BATCH):
            _ask(ctx, "DELETE", _path(ctx), params={"records[]": gone[at:at + BATCH]})
        records = [{**({"id": stored[name][1]} if name in stored else {}), "fields": _fields(places, row)}
                   for name, row in due.items() if not row.get("_deleted")]
        merge = {"performUpsert": {"fieldsToMergeOn": [field["id"] for field in key]}, "typecast": True}
        for at in range(0, len(records), BATCH):  # pela chave, repetir um pedido que ficou sem resposta não cria outro registro
            _ask(ctx, "PATCH", _path(ctx), json={**merge, "records": records[at:at + BATCH]}, repeat=True)
        if due and ctx.hurry() and start + LOOK < len(rows):  # sem `due`, uma volta curta nunca passaria do que já gravou
            ctx.retry("Airtable takes 10 rows at a time. The rest goes in the next turn.", 1)


def read(ctx, limit):
    table = _table(ctx)
    newest = {"sort": [{"field": "_v", "direction": "desc"}]} if "_v" in _places(table) else {}
    return [_cells(ctx, _columns(table), record) for record in _find(ctx, None, maxRecords=limit, **newest)]


def count(ctx):
    ctx.stop("Airtable does not say how many records a table has, and counting them would spend the requests of the month.")


def _ready(ctx):
    """A tabela com um campo para cada coluna. Cria o que falta, até um campo que alguém apagou à mão; o resto da tabela fica como está."""
    key, table, address = ctx.table["key"], _table(ctx, new=True), f"meta/bases/{_base(ctx)}/tables"
    if not 1 <= len(key) <= 3:
        ctx.stop("Airtable finds a record by 1 to 3 columns. Choose them in the key.")
    kinds = {**dict.fromkeys(key), **ctx.table["columns"], "_v": "integer"}  # a chave primeiro: ela é o título de cada registro
    fields = [{"name": name, **_new(kind, name in key)} for name, kind in kinds.items() if table is None or name not in _places(table)]
    if table is None:
        return _ask(ctx, "POST", address, json={"name": _named(ctx), "fields": fields})
    table["fields"] += [_ask(ctx, "POST", f"{address}/{table['id']}/fields", json=field) for field in fields]
    for name in key:
        type = _places(table)[name]["type"]
        if type not in KEYS or type == "date" and kinds[name] == "time":  # duas horas do mesmo dia seriam uma linha só
            ctx.stop(f'Airtable cannot find a record by "{name}". Change that field to single line text, or choose another key.')
    return table


def _new(kind, key):
    field = NEW.get(kind, {"type": "singleLineText"})
    return field if not key or field["type"] in KEYS else {"type": "singleLineText"}


def _stored(ctx, key, stamp, some):
    """Chave → (_v, registro) do que já está na tabela. Se alguém copiou um registro à mão, vale o que tem o maior _v."""
    found = {}
    for record in _find(ctx, [f"AND({','.join(map(_is, key, name))})" for name in some], fields=[field["id"] for field in (*key, stamp)]):
        cells = record["fields"]
        name = tuple(_same(field, cells[field["id"]]) for field in key)
        found[name] = max(found.get(name, (-1, "")), (cells.get(stamp["id"]) or 0, record["id"]))
    return found


def _same(field, value):
    """O valor de uma chave escrito sempre igual, como o campo o guarda: num campo de número, 5 e 5.00 são um só."""
    if field["type"] == "number":
        return format(clean.number(value).normalize(), "f")
    return clean.date(value).isoformat() if field["type"] == "date" else str(values.plain(value))


def _is(field, value):
    """A condição da fórmula. O texto vai entre aspas porque vem de fora: solto, ele poderia escolher outros registros."""
    what = f"{{{field['id']}}}"
    if field["type"] == "number":
        return f"{what}={value}"  # `_same` já garantiu que são só algarismos
    return f'DATETIME_FORMAT({what},"YYYY-MM-DD")={_quoted(value)}' if field["type"] == "date" else f'({what}&"")={_quoted(value)}'


def _quoted(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _fields(places, row):
    return {places[name]["id"]: _cell(places[name]["type"], value) for name, value in row.items()}


def _cell(kind, value):
    """Um valor nosso no formato que o campo aceita."""
    if value is None:
        return None
    if kind in ("number", "currency", "duration", "rating", "percent"):
        return float(clean.number(value)) / (100 if kind == "percent" else 1)
    if isinstance(value, (dict, list)):
        return value if kind == "multipleSelects" else values.dumps(value)
    return str(values.plain(value)) if kind in TEXT else values.plain(value)


# O Airtable ----------------------------------------------------------------------------------------------------------------------
def _ask(ctx, method, path, **request):
    """O corpo da resposta, ou None quando o Airtable já fechou a lista que estava no meio."""
    answer = ctx.http.request(method, f"{API}/{path}", ok=(200, 403, 404, 422, 429), **request)
    if answer.status == 200:
        return answer.json()
    if answer.status == 429:  # insistir antes de 30 segundos não adianta
        ctx.retry("Airtable asked to wait. A Free workspace stops after 1,000 requests a month.", 30)
    error = answer.json()["error"]
    why = f"{error['type']}: {error.get('message')}" if isinstance(error, dict) else error
    if "LIST_RECORDS_ITERATOR_NOT_AVAILABLE" in why:
        return None
    if answer.status == 422:
        ctx.stop(f"Airtable refused: {why}")
    ctx.stop(f"Airtable did not allow this. Check the address, your role in the base and if the token has {_scope(method, path)}. {why}")


def _scope(method, path):
    if "/webhooks" in path:
        return "webhook:manage"
    if path.startswith("meta/"):
        return "schema.bases:read" if method == "GET" else "schema.bases:write"
    return "data.records:read" if path.endswith("/listRecords") else "data.records:write"


def _list(ctx, place):
    """Uma página do que mudou desde `since`, ou None quando a lista que estava no meio já fechou."""
    asked = {"pageSize": PAGE, "returnFieldsByFieldId": True, "offset": place.get("offset")}
    if place["since"]:
        asked["filterByFormula"] = f'IS_AFTER({MOVED},DATETIME_PARSE("{place["since"]}","YYYY-MM-DD HH:mm:ss"))'
    return _ask(ctx, "POST", f"{_path(ctx)}/listRecords", json={name: value for name, value in asked.items() if value}, repeat=True)


def _find(ctx, any_of, **asked):
    """Todos os registros que passam em uma das condições. Por POST, porque 50 delas não cabem num endereço."""
    asked = {"returnFieldsByFieldId": True, **({"filterByFormula": f"OR({','.join(any_of)})"} if any_of else {}), **asked}
    while True:
        answer = _ask(ctx, "POST", f"{_path(ctx)}/listRecords", json=asked, repeat=True) or ctx.retry(CLOSED)
        yield from answer["records"]
        if not answer.get("offset"):
            return
        asked["offset"] = answer["offset"]


def _base(ctx):
    found = re.search(r"\bapp[A-Za-z0-9]{10,}", str(ctx.config.get("base") or ""))
    return found[0] if found else ctx.stop('"base" must be the address of the table, like https://airtable.com/app.../tbl...')


def _named(ctx):
    """O nome da tabela ou, sem ele, o id que está no endereço."""
    found = re.search(r"/(tbl[A-Za-z0-9]{10,})", str(ctx.config.get("base") or ""))
    name = str(ctx.config.get("table") or "").strip() or (found and found[1])
    return name or ctx.stop('Which table? Open it in Airtable and copy the address again, or write its name in "table".')


def _path(ctx):
    return f"{_base(ctx)}/{urllib.parse.quote(_named(ctx), safe='')}"


def _table(ctx, new=False):
    """A tabela com os campos dela. `new`: se ela não existe e a pessoa deu um nome, devolve None para quem vai criá-la."""
    name = _named(ctx)
    for table in _ask(ctx, "GET", f"meta/bases/{_base(ctx)}/tables")["tables"]:
        if name in (table["id"], table["name"]):
            return table
    return None if new and ctx.config.get("table") else ctx.stop(f'There is no table "{name[:60]}" in this base.')


def _columns(table, taken=()):
    """Coluna → campo. "Order total (R$)" vira order_total_r. O segundo que daria no mesmo nome ganha _2."""
    found = {}
    for field in table["fields"]:
        if field["type"] == "button" or field["name"] == "_v":
            continue
        name = _slug(field["name"]) or _slug(field["id"])
        name = f"column_{name}" if name[0].isdigit() else name
        free, n = name, 1
        while free in found or free in taken:
            n += 1
            free = f"{name}_{n}"
        found[free] = field
    return found


def _slug(text):
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace("e-mail", "email")
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:50]


def _places(table):
    """Onde entra cada coluna nossa: no campo com o nome igual ou, sem ele, no que daria aquele nome."""
    return {**_columns(table), **{field["name"]: field for field in table["fields"]}}


def _start(ctx):
    since = ctx.since()
    return since and _written(since.timestamp())


def _written(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
