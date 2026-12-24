"""Amazon S3: grava as linhas em arquivos CSV ou JSON Lines, e lê os arquivos novos de uma pasta.

Um arquivo do S3 não aceita acréscimo: muda inteiro ou não muda. Gravar é ler o arquivo do caminho, juntar as linhas no fim e trocá-lo, com
a condição de que ninguém mexeu nele no meio (`If-Match`). O que impede a mesma coisa de entrar duas vezes:
- em `append`, cada linha termina com o `_id` dela, e a que já está no arquivo não entra de novo, nem quando a corrida é refeita outro dia;
- em `replace`, o arquivo só tem as colunas da pessoa, e a nota que o Racky deixa nos metadados tem um resumo de cada lote desta corrida.
Arquivo sem a nota não é nosso: nunca é trocado.
"""

import base64
import collections
import dataclasses
import datetime as dt
import gzip
import hashlib
import html
import io
import itertools
import json
import os
import re
import time
import urllib.parse
import zlib
import zoneinfo
from decimal import Decimal
from xml.etree import ElementTree

from racky import values
from racky.connect import sheets
from racky.http import HTTPError, Request
from racky.places.aws import sign

MB = 1024 * 1024
MAX_FILE = 50 * MB   # o mesmo que `sheets` abre: o que gravamos aqui dá para ler aqui
MAX_WHOLE = 10 * MB  # um JSON que não vem em linhas
TRIES = 5            # vezes que se tenta trocar um arquivo que outro também está mudando
TIMEOUT = 120        # segundos parado no meio de um arquivo grande
PIECES = 240         # lotes de uma corrida em `replace`: 8 letras cada, e os metadados levam 2 KB
PAGE = 1_000         # linhas por página entregue
FILES = 30_000       # arquivos vistos que se guardam: 240 KB, o que cabe num documento de estado
LISTED = 200_000     # arquivos que se olham numa pasta: 200 pedidos
BAD = 50             # arquivos com defeito que se guardam
MARGIN = 2 * 86400   # a data de um arquivo grande é a de quando ele COMEÇOU a subir: ele aparece depois de outros mais novos
NOTE = "x-amz-meta-racky"
HOLES = {"{date}": ("%Y-%m-%d", r"\d{4}-\d\d-\d\d"), "{year}": ("%Y", r"\d{4}"), "{month}": ("%m", r"\d\d"), "{day}": ("%d", r"\d\d"),
         "{hour}": ("%H", r"\d\d"), "{run}": ("", r"\d+")}
TYPES = {".csv": "text/csv; charset=utf-8", ".jsonl": "application/x-ndjson"}
JSON = ("json", "jsonl", "ndjson")
SHEETS = ("csv", "tsv", "xlsx", "xlsm", "xls", "xlsb", "ods", "numbers")  # das quatro últimas o leitor só diz o que fazer
CELL = re.compile(r'(?:^|,)(?:"([^"]*(?:""[^"]*)*)"|([^,"]*))')
ID = re.compile(rb'([0-9a-f]{16})(?:"\})?\n')  # no fim de cada linha de `append`, nos dois formatos


@dataclasses.dataclass
class File:
    """Um arquivo nosso. `mark` é o ETag: muda quando o arquivo muda."""

    body: bytes
    mark: str
    note: dict


@dataclasses.dataclass
class Found:
    """Um arquivo de uma lista. `id` é desta versão dele: com outro conteúdo, o mesmo nome é outro."""

    key: str
    at: int
    size: int
    kept: str
    id: str


def test(ctx):
    next(_list(ctx, "", 1), None)
    return {"account": _bucket(ctx)[0]}


# Ler -----------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    """Do arquivo mais antigo ao mais novo. A posição diz até quando tudo já foi visto, e quais já foram dos últimos dois dias."""
    cursor = ctx.cursor = {"from": 0, **(ctx.cursor or {})}
    there, done = _there(ctx, cursor)
    bad, page, left, opened = cursor["bad"], [], [], 0
    for one in there:
        if one.id in done or one.key in bad:
            continue
        if _kind(one.key) not in (*SHEETS, *JSON) or one.kept in ("GLACIER", "DEEP_ARCHIVE") or not one.size:
            left += [one.key] if one.size else []
            done.add(one.id)
            continue
        part, last = cursor.get("part") or ("", 0)
        try:
            for line, data in _rows(ctx, one, last if part == one.id else 0):
                page.append({"file": one.key, "line": line, "data": data})
                if len(page) == PAGE:
                    cursor["part"] = [one.id, line]
                    _remember(cursor, there, done, one.at)
                    yield {"rows": page}
                    page = []
                    if ctx.hurry():
                        return
        except sheets.Unreadable as error:
            _broken(ctx, cursor, done, one, str(error))
        else:
            done.add(one.id)
            _told(ctx, cursor, "good")
        if (cursor.get("part") or [""])[0] == one.id:
            del cursor["part"]
        opened += 1
        if opened % 100 == 0:  # muitos arquivos pequenos: não perde o que já andou
            _remember(cursor, there, done, one.at)
            yield {"rows": page}
            page = []
            if ctx.hurry():
                return
    if left:
        more = f" and {len(left) - 1} more" if len(left) > 1 else ""
        ctx.log(f"Racky reads CSV, Excel and JSON files that are not archived. Left out: {left[0]}{more}.")
    _remember(cursor, there, done, there[-1].at if there else 0)
    yield {"rows": page}
    if bad:
        _report(ctx, cursor)


def _there(ctx, cursor):
    """Os arquivos que ainda contam, do mais antigo ao mais novo, e quais deles já foram. Sai de `bad` o que foi trocado ou apagado."""
    since, bad, folder = _since(ctx), cursor.get("bad") or {}, str(ctx.config.get("folder") or "").strip().lstrip("/")
    cursor["from"] = max(cursor["from"], since)
    there = [one for one in _list(ctx, folder) if one.at >= cursor["from"] or one.key in bad and one.at >= since]
    there.sort(key=lambda one: (one.at, one.key))
    if not there and "seen" not in cursor:
        ctx.log(f'No file begins with "{folder}" yet.', "warn")
    cursor["bad"] = {one.key: bad[one.key] for one in there if one.key in bad and bad[one.key][0] == one.id}
    seen = _unpacked(cursor.get("seen", ""))
    return there, {one.id for one in there if one.id in seen}


def _broken(ctx, cursor, done, one, why):
    bad = cursor["bad"]
    bad[one.key] = [one.id, why]
    if len(bad) > BAD:
        done.add(bad.pop(next(iter(bad)))[0])
    _told(ctx, cursor, "bad")


def _told(ctx, cursor, how):
    """Em que corrida apareceu, por último, um arquivo bom e um com defeito: uma corrida pode levar várias chamadas."""
    if ctx.run is not None:
        cursor["told"] = {**cursor.get("told", {}), how: ctx.run}


def _report(ctx, cursor):
    """Ao vivo isto vira um aviso que fecha sozinho. Uma corrida parada não levaria os arquivos bons ao destino: ela só para quando nada do que
    apareceu nela serviu."""
    bad, told = cursor["bad"], cursor.get("told", {})
    key, (_, why) = next(iter(bad.items()))
    more = f" {len(bad) - 1} more could not be read." if len(bad) > 1 else ""
    said = f'"{key}" {why}{more} Replace it or delete it. The other files were read.'
    if ctx.run is None or told.get("good") != ctx.run and told.get("bad") == ctx.run:
        ctx.stop(said)
    ctx.log(said, "warn")


def _remember(cursor, there, done, at):
    """Tudo antes de `at` já foi visto. Os arquivos que não estão mais na pasta são esquecidos."""
    kept = [one for one in there if one.id in done]
    full = kept[-FILES - 1].at + 1 if len(kept) > FILES else 0
    cursor["from"] = max(cursor["from"], at - MARGIN, full)
    ids = "".join(one.id for one in kept if one.at >= cursor["from"])
    cursor["seen"] = base64.b64encode(bytes.fromhex(ids)).decode()


def _unpacked(text):
    ids = base64.b64decode(text).hex()
    return {ids[i:i + 16] for i in range(0, len(ids), 16)}


def _since(ctx):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return int(dt.datetime.fromisoformat(f"{asked}T00:00:00+00:00").timestamp()) if asked else 0
    except ValueError:
        ctx.stop('"start_from" must be a date like 2026-01-01.')


def _kind(key):
    end = key.lower().removesuffix(".gz").rpartition("/")[2]
    return end.rpartition(".")[2] if "." in end else ""


def _rows(ctx, one, after):
    """As linhas de um arquivo depois da `after`. Ele é lido inteiro uma vez antes: com um defeito no fim, nem o começo dele segue."""
    if one.size > MAX_FILE:
        raise sheets.Unreadable(f"is larger than {MAX_FILE // MB} MB.")
    data = _download(ctx, one.key)
    if data is None:
        return  # apagado depois da lista
    name, read = one.key.removesuffix(".gz"), _objects if _kind(one.key) in JSON else sheets.read
    for _ in read(name, data):
        pass
    yield from ((line, row) for line, row in read(name, data) if line > after)


def _download(ctx, key):
    """Sem o cabeçalho que faria o arquivo se abrir sozinho: um .gz pequeno pode esconder gigabytes, e aqui ele tem limite."""
    try:
        answer = _ask(ctx, "GET", key, {"response-content-encoding": "identity"}, ok=(200, 404))
    except _Archived:
        raise sheets.Unreadable("is archived, and S3 does not open it.") from None
    if answer.status == 404:
        return None
    data = answer.body
    if data.startswith(b"\x1f\x8b"):
        try:
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_FILE + 1)
        except (OSError, EOFError, zlib.error):
            raise sheets.Unreadable("is damaged and does not open.") from None
        if len(data) > MAX_FILE:
            raise sheets.Unreadable(f"is larger than {MAX_FILE // MB} MB when open.")
    return data


def _objects(name, data):
    """Um objeto por linha, uma lista de objetos, ou um objeto só. O número é o da linha, ou o do lugar na lista. O que não vem em linhas
    tem que ser aberto inteiro, e ocupa umas dez vezes o tamanho do arquivo."""
    first = next((line for line in io.BytesIO(data) if line.strip()), b"")
    if isinstance(_parsed(first[:MAX_WHOLE]), dict):
        what, found = "line", ((number, _parsed(line)) for number, line in enumerate(io.BytesIO(data), 1) if line.strip())
    elif len(data) > MAX_WHOLE:
        raise sheets.Unreadable(f"is larger than {MAX_WHOLE // MB} MB. Save it with one JSON object per line.")
    else:
        whole = _parsed(data)
        what, found = "item", enumerate(whole if isinstance(whole, list) else [whole], 1)
    for number, item in found:
        if not isinstance(item, dict):
            raise sheets.Unreadable(f"has something that is not a JSON object at {what} {number}.")
        yield number, item


def _parsed(text):
    try:
        return json.loads(text, parse_float=Decimal)
    except (ValueError, RecursionError):
        return None


# Gravar --------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    _file(ctx, _path(ctx), ctx.now)


def write(ctx, rows):
    """`_v` é a hora dos dados: o arquivo é o do dia deles, mesmo quando a corrida atravessa a meia-noite ou é refeita dias depois."""
    path, replace = _path(ctx), ctx.table["how"] == "replace"
    if ctx.run is None and replace:
        ctx.stop('"replace" needs a pipeline that runs on a schedule. In a live one, use "append".')
    if ctx.run is None and "{run}" in path:
        ctx.stop('{run} in "path" needs a pipeline that runs on a schedule. In a live one, use {date} or {hour}.')
    files = {_file(ctx, path, ctx.now): []} if replace and not rows else {}
    for row, id in zip(rows, ctx.table.get("ids") or map(values.dumps, rows), strict=True):
        if not row.get("_deleted"):  # um arquivo de registro não perde linha
            files.setdefault(_file(ctx, path, row["_v"] / 1000), []).append((row, hashlib.sha256(id.encode()).hexdigest()[:16]))
    for key, lines in files.items():
        _add(ctx, key, lines)


def read(ctx, limit):
    """As últimas linhas do arquivo mais novo, da mais nova para a mais velha."""
    found, types = _newest(ctx), ctx.table["columns"]
    file = found and _open(ctx, found.key)
    if not file:
        return []
    if found.key.endswith(".csv"):
        records = _records(file.body)
        names = _cells(next(records, b"").decode())
        rows = [{name: _value(cell, types.get(name)) for name, cell in zip(names, _cells(one.decode()))}
                for one in collections.deque(records, limit)]
    else:
        rows = [json.loads(line, parse_float=Decimal) for line in collections.deque(io.BytesIO(file.body), limit)]
    return [{name: values.rich(value, types.get(name)) for name, value in row.items() if name != "_id"} for row in reversed(rows)]


def count(ctx):
    ctx.stop("S3 does not say how many rows its files have.")


def _add(ctx, key, lines):
    """Põe as linhas no fim do arquivo. Se alguém o mudou (ou apagou: 404) depois que ele foi lido, o S3 recusa e a conta é refeita."""
    for _ in range(TRIES):
        old = _open(ctx, key)
        new = _joined(ctx, old, lines)
        if new is None:
            return
        body, note = new
        if len(body) > MAX_FILE:
            hole = "{hour}" if ctx.run is None else "{hour} or {run}"
            ctx.stop(f'"{key}" would be larger than {MAX_FILE // MB} MB, the most for one file. Put {hole} in "path" to split it.')
        same, again = ({"if-match": old.mark}, (404, 409, 412)) if old else ({"if-none-match": "*"}, (409, 412))
        check = base64.b64encode(hashlib.sha256(body).digest()).decode()  # um bucket com Object Lock só aceita o arquivo com a conferência
        headers = {**same, "content-type": TYPES[_end(key)], "x-amz-checksum-sha256": check, NOTE: values.dumps(note)}
        if _ask(ctx, "PUT", key, headers=headers, body=body, ok=(200, *again)).status == 200:
            return
    ctx.retry(f'Something else keeps changing "{key}".', 60)


def _joined(ctx, old, lines):
    """O arquivo com estas linhas no fim, e a nota dele. None quando elas já estavam lá."""
    if ctx.table["how"] == "append":
        ids = {id.encode() for _, id in lines}
        there = {one[1] for one in ID.finditer(old.body) if one[1] in ids} if old else ()
        lines = [(row, id) for row, id in lines if id.encode() not in there]
        return (_text(ctx, old.body if old else b"", lines), {"how": "append"}) if lines else None
    same = old and old.note.get("run") == ctx.run  # senão o que está lá é de outra corrida, e sai
    done = old.note["done"] if same else ""
    mark = base64.urlsafe_b64encode(hashlib.sha256(" ".join(id for _, id in lines).encode()).digest()[:6]).decode()
    if mark in (done[i:i + 8] for i in range(0, len(done), 8)):
        return None
    if len(done) >= 8 * PIECES:
        ctx.stop(f"This run came in more than {PIECES} batches, the most for one file. Filter the rows in a step before this one.")
    return _text(ctx, old.body if same else b"", lines), {"run": ctx.run, "done": done + mark}


# O texto do arquivo --------------------------------------------------------------------------------------------------------------
def _text(ctx, body, lines):
    columns, marked = ctx.table["columns"], ctx.table["how"] == "append"
    if _end(_path(ctx)) == ".csv":
        return _csv(body, columns, lines, marked)
    ends = ({"_id": id} if marked else {} for _, id in lines)
    return body + "".join(_object({name: row.get(name) for name in columns} | end) + "\n" for (row, _), end in zip(lines, ends)).encode()


def _csv(body, columns, lines, marked):
    """Quando surge uma coluna, ela entra vazia nas linhas de antes: todas ficam do tamanho do cabeçalho."""
    records = _records(body)
    before = _cells(next(records).decode()) if body else []
    old = [name for name in before if name != "_id"]
    names = [*old, *(name for name in columns if name not in old)]
    head = [*names, *(["_id"] if marked else [])]
    if head != before:
        more = b"," * (len(names) - len(old))
        body = b"".join([_record(head), *(one + b"\n" for one in _wider(records, more, "_id" in before, marked))])
    ends = ([id] if marked else [] for _, id in lines)
    return body + b"".join(_record([*(_cell(row.get(name)) for name in names), *end]) for (row, _), end in zip(lines, ends))


def _wider(records, more, had, has):
    for one in records:
        start, comma, end = one.rpartition(b",") if had else (one, b"," if has else b"", b"")
        yield start + more + comma + end


def _record(cells):
    line = ",".join('"' + one.replace('"', '""') + '"' if re.search(r'[",\r\n]|^\s|\s$', one) else one for one in cells)
    return (line or '""').encode() + b"\n"  # uma linha em branco não conta como linha


def _records(body):
    """Uma linha do CSV ocupa várias do arquivo quando um valor tem quebra de linha: as aspas dizem onde ela acaba. O módulo `csv` não
    serve aqui porque recusa uma célula com mais de 128 KB, e uma linha nossa pode ter 256."""
    parts, inside = [], False
    for line in io.BytesIO(body):
        parts.append(line)
        inside ^= line.count(b'"') % 2 == 1
        if not inside:
            yield b"".join(parts)[:-1]
            parts = []


def _cells(record):
    return [found[2] if found[1] is None else found[1].replace('""', '"') for found in CELL.finditer(record)]


def _cell(value):
    value = values.plain(value)
    return "" if value is None else value if isinstance(value, str) else values.dumps(value)


def _value(text, type):
    """O contrário de `_cell`. Data e número com vírgula ficam para `values.rich`."""
    if type in ("integer", "boolean", "json"):
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text  # a coluna já foi de outro tipo
    return text or None


def _object(row):
    """Número com vírgula vai como número, com todas as casas: `values.dumps` o escreveria como texto."""
    parts = (f"{values.dumps(name)}:{format(value, 'f') if isinstance(value, Decimal) and value.is_finite() else values.dumps(value)}"
             for name, value in row.items())
    return "{" + ",".join(parts) + "}"


# O caminho -----------------------------------------------------------------------------------------------------------------------
def _path(ctx):
    path = str(ctx.config.get("path") or "").strip().lstrip("/")
    if _end(path) not in TYPES:
        ctx.stop('"path" must end in .csv or .jsonl, like hotels/{date}.csv.')
    fixed = re.sub("|".join(map(re.escape, HOLES)), "0", path)
    if "{" in fixed or "}" in fixed:
        ctx.stop('"path" has a name Racky does not know. Use {date}, {year}, {month}, {day}, {hour} or {run}.')
    if not all(part.strip(". ") for part in fixed.split("/")) or not fixed.isprintable() or len(fixed.encode()) > 900:
        ctx.stop('"path" is not a valid file name.')
    return path


def _end(path):
    return "." + path.rpartition(".")[2]


def _file(ctx, path, at):
    moment = dt.datetime.fromtimestamp(at, _zone(ctx))
    return re.sub(r"\{\w+\}", lambda hole: str(ctx.run) if hole[0] == "{run}" else moment.strftime(HOLES[hole[0]][0]), path)


def _zone(ctx):
    name = str(ctx.config.get("zone") or "UTC").strip()
    try:
        return dt.timezone.utc if name == "UTC" else zoneinfo.ZoneInfo(name)  # UTC não depende de haver uma lista de fusos na máquina
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        ctx.stop(f'"{name}" is not a time zone. Use a name like America/Sao_Paulo.')


def _newest(ctx):
    """Procura primeiro os arquivos desta hora e deste dia: o bucket pode guardar anos deles."""
    path = _path(ctx)
    parts = re.split(r"(\{\w+\})", path)
    ours = re.compile("".join(HOLES[part][1] if part in HOLES else re.escape(part) for part in parts))
    end = parts.index("{run}") if "{run}" in parts else len(parts)
    for size in [end, *(i for i in range(end - 1, 0, -1) if parts[i] in HOLES)]:
        found = [one for one in _list(ctx, _file(ctx, "".join(parts[:size]), ctx.now)) if ours.fullmatch(one.key)]
        if found:
            return max(found, key=lambda one: (one.at, one.key))
    return None


# A AWS ---------------------------------------------------------------------------------------------------------------------------
class _Archived(Exception):
    """O arquivo está no Glacier, e só volta quando a pessoa pede."""


def _bucket(ctx):
    known = {**ctx.config, **ctx.values}  # a mesma ordem em que o motor preenche `hosts`
    bucket, region = (str(known[name]).strip().lower() for name in ("bucket", "region"))
    if not re.fullmatch(r"[a-z]{2,}(-[a-z]+)+-\d+", region):
        ctx.stop('"region" must be the code of a region, like us-east-1.')
    return bucket, region


def _keys(ctx):
    """A chave da conexão. Sem ela, só dentro da AWS, com o papel que o pipeline recebeu: a conta aberta neste Mac nunca é usada sem a
    pessoa escolher."""
    if ctx.values.get("secret_access_key"):
        return sign.Keys(ctx.values.get("access_key_id", ""), ctx.values["secret_access_key"])
    if os.environ.get("RACKY_PLACE") == "aws":
        return sign.inside().keys()
    ctx.stop("This needs a connection with an AWS key. Only a pipeline that runs in AWS can go without one.")


def _open(ctx, key):
    answer = _ask(ctx, "GET", key, ok=(200, 404))
    if answer.status == 404:
        return None
    if NOTE not in answer.headers:
        ctx.stop(f'"{key}" already exists and Racky did not write it. Choose another "path", or delete that file.')
    return File(answer.body, answer.headers["etag"], json.loads(answer.headers[NOTE]))


def _list(ctx, prefix, most=LISTED):
    """Os arquivos que começam com `prefix`. O nome vem codificado: XML não carrega todos os caracteres que o S3 aceita num nome."""
    query = {"list-type": 2, "encoding-type": "url", "max-keys": min(most, 1000), "prefix": prefix}
    for number in itertools.count(1):
        page = ElementTree.fromstring(_ask(ctx, "GET", query=query).body)
        for one in page.iterfind("{*}Contents"):
            key, stamp, mark = (one.findtext(f"{{*}}{name}") or "" for name in ("Key", "LastModified", "ETag"))
            at, key = int(dt.datetime.fromisoformat(stamp).timestamp()), urllib.parse.unquote_plus(key)
            id = hashlib.sha256(f"{key}\n{mark}".encode()).hexdigest()[:16]
            yield Found(key, at, int(one.findtext("{*}Size") or 0), one.findtext("{*}StorageClass") or "", id)
        token = page.findtext("{*}NextContinuationToken")
        if not token or most < 1000:
            return
        if number * 1000 >= most:
            ctx.stop(f'"{prefix}" has more than {most:,} files. Choose a narrower folder.')
        query["continuation-token"] = token


def _ask(ctx, method, key="", query=None, *, headers=None, body=b"", ok=(200,)):
    """Todo pedido ao S3 passa por aqui, e só aqui ele é assinado. A assinatura vale 15 minutos, o bastante para as novas tentativas."""
    bucket, region = _bucket(ctx)
    address = f"https://{bucket}.s3.{region}.amazonaws.com/{urllib.parse.quote(key, safe='/-_.~')}"
    if query:
        address += "?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    request = Request(method, address, dict(headers or {}), body)
    sign.sign(request, _keys(ctx), "s3", region, time.time())
    try:
        return ctx.http.request(method, address, headers=request.headers, data=body or None, ok=ok, timeout=TIMEOUT)
    except HTTPError as error:
        _refused(ctx, error, bucket, region)
        raise


def _refused(ctx, error, bucket, region):
    """O que cada recusa pede da pessoa. O resto (429, 5xx) o motor já sabe tentar de novo."""
    code, message = _said(error.body, "Code"), _said(error.body, "Message")
    real = error.headers.get("x-amz-bucket-region") or _said(error.body, "Region")
    if real and real != region:
        ctx.stop(f'The bucket "{bucket}" is in {real}, not in {region}. Change the region.')
    if code == "NoSuchBucket":
        ctx.stop(f'S3 has no bucket called "{bucket}". Check its name.')
    if code == "InvalidObjectState":
        raise _Archived
    if code in ("InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken", "InvalidToken"):
        ctx.sign_in("AWS did not accept this key. Create another one and sign in again.")
    if code == "RequestTimeTooSkewed":
        ctx.retry("The clock here is wrong, so AWS refused. Set the date and time.")
    if code == "AccessDenied":
        ctx.stop(f"AWS did not allow it: {message.rstrip('.')}. The key needs s3:ListBucket on the bucket, s3:GetObject on its files and, "
                 "to write, s3:PutObject.")
    if 400 <= error.status < 500 and error.status not in (408, 429):
        ctx.stop(f"S3 refused: {message or f'status {error.status}'}")


def _said(body, name):
    """Um pedaço da recusa, que é um XML pequeno. O texto vai para a tela: numa linha só e com um tamanho."""
    found = re.search(rf"<{name}>([^<]*)</{name}>".encode(), body)
    return " ".join(html.unescape(found[1].decode("utf-8", "replace")).split())[:300] if found else ""
