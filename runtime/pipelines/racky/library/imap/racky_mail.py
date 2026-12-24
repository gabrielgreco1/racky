"""O que toda caixa de e-mail tem em comum: o filtro, a leitura do e-mail, as planilhas que viram linhas e a entrega, um e-mail por página.

O mesmo arquivo mora em gmail, outlook e imap, porque só a pasta do conector viaja com o pipeline. Um teste confere que são iguais.
Tudo num e-mail foi escrito por um estranho: aqui só vira coluna, nunca comando, caminho nem instrução.
"""

import codecs
import contextlib
import email
import email.header
import email.policy
import email.utils
import fnmatch
import hashlib
import html.parser
import io
import itertools
import os
import re
import zipfile

from racky import clean
from racky.connect import sheets
from racky.http import RETRY, HTTPError

DAY = 86400
PAGE = 10_000                     # linhas por página. Quase toda planilha vai inteira, junto com o e-mail, e entra inteira numa corrida
PAGE_SIZE = 4_000_000             # e letras: numa planilha feita para isso, um texto enorme se repete em cada linha
RECENT = 500                      # e-mails já entregues que a posição lembra
MAX_TEXT = 100_000                # bytes do texto de um e-mail: ele é uma coluna
MAX_HTML = 300_000
MAX_HEAD = 4_000                  # letras de um cabeçalho
MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 100                   # por e-mail
MAX_PARTS = 20_000                # que o Python separa; delas se olham as primeiras 500
MAX_WORK = 20_000_000             # linhas vezes partes: o Python compara cada linha de um e-mail com o fim de cada parte aberta
SHEETS = ("csv", "tsv", "xlsx", "xlsm", "xls", "xlsb", "ods", "numbers")  # das quatro últimas o leitor só diz o que fazer
NOT_LETTERS = ("punycode", "idna", "unicode-escape", "raw-unicode-escape")  # o Python aceita como charset; o 1º trava com texto longo


class Rules:
    """O que o `config` pede: que e-mails servem e onde está a tabela em cada planilha. O que a pessoa não escreveu não filtra."""

    def __init__(self, ctx):
        self.senders = [_sender_rule(ctx, one) for one in _several(ctx.config.get("from"))]
        self.subject, self.words = _folded(ctx.config.get("subject")), _folded(ctx.config.get("has"))
        self.files = {one.lstrip("*.") for one in _several(ctx.config.get("attachments"))}
        self.tab, self.header = ctx.config.get("tab") or None, _header_row(ctx)

    def head(self, mail):
        """O que já dá para saber antes de baixar o e-mail inteiro."""
        address = _small(mail["from_email"]) if mail["from_email"].count("@") == 1 else ""  # com duas, `*` engoliria a de verdade
        sent = not self.senders or any(fnmatch.fnmatchcase(address, one) for one in self.senders)
        return sent and self.subject in _folded(mail["subject"])

    def whole(self, mail, files):
        asked = not self.files or any(kind(name) in self.files for name, *_ in files)
        return asked and self.words in _folded(f"{mail['subject']} {mail['text']}")


def _sender_rule(ctx, one):
    if "@" not in one and "." not in one:
        ctx.stop(f'"from" has "{one[:60]}", which is not an address. Write billing@acme.com, or *@acme.com for everyone there.')
    return one if re.match("[^@]+@", one) else "*@" + one.lstrip("@")


def _header_row(ctx):
    value = ctx.config.get("header_row")
    text = str(1 if value in (None, "") else value).strip()
    if not re.fullmatch(r"\d{1,4}", text):
        ctx.stop('"header_row" is the number of a row, like 3.')
    return int(text)


def mail(id, name, address, subject, at):
    """A linha de `emails`, ainda sem o texto nem os arquivos."""
    return {"message_id": id, "from_email": address, "from_name": words(name)[:200], "subject": words(subject)[:1000], "received_at": at,
            "text": "", "attachments": []}


# Posição e entrega ---------------------------------------------------------------------------------------------------------------
def start(ctx, **position):
    """A primeira posição. E-mail velho não dispara nada, a não ser que `start_from` o peça."""
    asked, now = ctx.since(), int(ctx.now)  # na posição só número inteiro: o motor guarda número com vírgula como texto
    since = int(asked.timestamp()) if asked else None
    return {**position, "first": since or now, "since": since, "at": now, "recent": []}


def again(ctx):
    """O app esqueceu a posição: desde quando procurar por data. O dia a mais é folga; `recent` tira o que já foi entregue."""
    return ctx.cursor["since"] or max(ctx.cursor["first"], ctx.cursor["at"] - DAY)


def deliver(ctx, rules, found):
    """Um e-mail por página, com a posição logo depois dele: parar em qualquer ponto não perde nem repete.

    `found` dá `(posição, id, ler)`, do mais velho ao mais novo. `ler()` devolve `(e-mail, arquivos)`, ou None quando ele não serve.
    """
    cursor = ctx.cursor
    for position, id, read in found:
        mark = hashlib.sha256(str(id).encode()).hexdigest()[:12]  # a posição é gravada a cada e-mail: guarda só o resumo do id
        if mark in cursor["recent"]:
            cursor.update(position)
            continue
        mail, files = (read() if id else None) or (None, [])
        files = list(itertools.islice(_unfold(ctx, files), MAX_FILES + 1))
        if len(files) > MAX_FILES:
            files.pop()
            ctx.log(f"An e-mail has more than {MAX_FILES} files. Only the first {MAX_FILES} were read.", "warn")
        if mail and rules.whole(mail, files):
            _check_sender(mail)
            part, sent = cursor.pop("part", None) or ("", 0)
            sent = sent if part == mark else 0  # a última visita parou no meio desta planilha
            lines = itertools.islice(_lines(ctx, rules, mail, files), sent, None)
            page, more = _page(lines)
            while more:
                sent += len(page)
                cursor["part"] = [mark, sent]
                yield {"attachments": page}
                if ctx.hurry():
                    return
                page, more = _page(lines)
            cursor.pop("part", None)
            cursor.update(position, recent=[*cursor["recent"], mark][-RECENT:])
            given = {"emails": [mail], "attachments": page}
            yield {table: given[table] for table in ctx.tables}
        cursor.update(position)
        if ctx.hurry():
            break
    else:
        cursor["at"] = int(ctx.now)
    yield {}


def _page(lines):
    """`(linhas, se vem mais uma página)`. A última, às vezes vazia, vai junto com o e-mail."""
    page, size = [], 0
    for line in lines:
        page.append(line)
        size += len(str(line["data"]))
        if len(page) == PAGE or size > PAGE_SIZE:
            return page, True
    return page, False


def _check_sender(mail):
    """`root@localhost` e o endereço interno do Exchange não são e-mail de verdade. Vão para o nome, para ainda se ver quem mandou."""
    try:
        good = clean.email(mail["from_email"])
    except clean.Unreadable:
        good = None
    if not good:
        mail.update(from_email="", from_name=mail["from_name"] or mail["from_email"][:200])


# Arquivos ------------------------------------------------------------------------------------------------------------------------
# Um arquivo é `(nome, tamanho, ler)`. No lugar de `ler` pode vir um texto: o motivo de não dar para ler.

def kind(name):
    return name.lower().rpartition(".")[2]


def _lines(ctx, rules, mail, files):
    """As linhas das planilhas, uma de cada vez. Arquivo ruim vira aviso em `attachments`: não segura o e-mail nem os próximos."""
    mark = {name: mail[name] for name in ("message_id", "from_email", "received_at")}
    taken, room, space = set(), iter(range(sheets.MAX_ROWS)), sheets.MAX_OPEN  # do leitor, por arquivo; aqui valem para o e-mail inteiro
    for name, size, read in files:
        about = {"file": _free(name, taken), "size": size}
        mail["attachments"].append(about)
        if "attachments" not in ctx.tables or kind(name) not in SHEETS or (rules.files and kind(name) not in rules.files):
            continue  # quem só quer os e-mails não baixa os arquivos
        try:
            data = _content(size, read)
            if (opened := _opened(data)) > space:
                raise sheets.Unreadable(f"does not fit. The files of one e-mail can have {sheets.MAX_OPEN >> 20} MB together when open.")
            space -= opened
            about["rows"] = _count(sheets.read(name, data, rules.tab, rules.header), room)
        except sheets.Unreadable as error:
            about |= {"rows": 0, "problem": str(error)}
            ctx.log(f"{about['file']} {error}", "warn")
            continue
        for line, row in sheets.read(name, data, rules.tab, rules.header):
            yield {**mark, "file": about["file"], "line": line, "data": row}


def _count(rows, room):
    """Lê a planilha até o fim antes de entregar a primeira linha: um arquivo estragado no meio não entra pela metade."""
    count = 0
    for line, row in rows:
        if len(str(row)) > PAGE_SIZE:
            raise sheets.Unreadable(f"has too much text on line {line}.")
        if next(room, None) is None:
            raise sheets.Unreadable(f"does not fit. The files of one e-mail can have {sheets.MAX_ROWS:,} rows together.")
        count += 1
    return count


def _opened(data):
    """Um XLSX é um ZIP: 70 KB podem virar 250 MB. Conta a maior parte dele, que é a aba. O que nem abre, o leitor recusa depois."""
    with contextlib.suppress(Exception):
        if data.count(b"PK\1\2") <= sheets.MAX_PARTS:  # antes de abrir: o `zipfile` guarda a lista inteira na memória
            return max(one.file_size for one in zipfile.ZipFile(io.BytesIO(data)).infolist())
    return len(data)


def _content(size, read):
    if isinstance(read, str):
        raise sheets.Unreadable(read)
    if size > MAX_FILE:
        raise sheets.Unreadable(f"is larger than {MAX_FILE // 1048576} MB.")
    try:
        return read()
    except HTTPError as error:
        if error.status in (401, 403, *RETRY):
            raise
        why = "was deleted before Racky could read it." if error.status == 404 else "could not be downloaded."
        raise sheets.Unreadable(why) from None


def _unfold(ctx, files, depth=3):
    """Os arquivos, com nome seguro. Um e-mail encaminhado como anexo (.eml) é aberto: as planilhas de dentro dele também contam."""
    for name, size, read in files:
        name = tidy(name)
        yield name, size, read
        if kind(name) == "eml" and depth:
            with contextlib.suppress(sheets.Unreadable):
                yield from _unfold(ctx, open_mime(ctx, _content(size, read))[1], depth - 1)


def tidy(name):
    """O nome é de quem mandou: fica o último pedaço, só com letra visível. `../../x.csv` é `x.csv`."""
    last = re.split(r"[/\\]", words(name))[-1]
    return " ".join("".join(one if one.isprintable() else " " for one in last).split()).strip(". ")[-120:] or "file"


def _free(name, taken):
    """Dois arquivos com o mesmo nome viram `stock.csv` e `stock (2).csv`: o nome faz parte da chave das linhas."""
    stem, end = os.path.splitext(name)
    names = itertools.chain([name], (f"{stem} ({number}){end}" for number in itertools.count(2)))
    taken.add(free := next(one for one in names if one not in taken))
    return free


# Leitura -------------------------------------------------------------------------------------------------------------------------
class _Raw(email.policy.Compat32):
    """Muito programa escreve `Relatório` no cabeçalho sem o código que o padrão pede. O leitor novo do Python entende, mas leva horas
    num cabeçalho cheio de `;`, e um e-mail desses não pode parar a fila. Este é o antigo, com as letras lidas como as do texto."""

    def header_fetch_parse(self, name, value):
        return decode(value[:MAX_HEAD].encode("ascii", "surrogateescape"))


def parse(raw):
    return email.message_from_bytes(raw, policy=_Raw())


def open_mime(ctx, raw):
    """`(texto, arquivos)` de um e-mail como ele viajou."""
    try:
        if raw.count(b"\n--") > MAX_PARTS or raw.count(b"\n") * raw.lower().count(b"multipart/") > MAX_WORK:
            raise ValueError("too many parts")
        return _parts(parse(raw))
    except Exception as error:  # um e-mail torto, por engano ou de propósito, não pode segurar os próximos
        ctx.log(f"An e-mail is malformed ({type(error).__name__}). Its text and files were left out.", "warn")
        return "", []


def _parts(message):
    texts, files, inside = {"text/plain": [], "text/html": []}, [], set()
    for part in itertools.islice(message.walk(), 500):
        type, name, loose = part.get_content_type(), part.get_filename(), part.get_content_disposition() != "attachment"
        if type == "message/rfc822" and part.is_multipart():  # encaminhado como anexo: o texto dele não é o deste
            files.append((forwarded(name), None, "is an e-mail, not a sheet."))
            inside.update(map(id, part.walk()))
        elif part.is_multipart() or (loose and type.startswith("image/")):
            continue  # imagem solta no texto é enfeite: o logo, a assinatura
        elif name or not loose or type == "text/csv":
            data = part.get_payload(decode=True) or b""
            files.append((named(name, type), len(data), lambda data=data: data))
        elif type in texts and id(part) not in inside:
            texts[type].append(decode(part.get_payload(decode=True) or b"", part.get_content_charset()))
    return written(texts["text/plain"], texts["text/html"]), files


def named(name, type):
    """Programa que manda relatório às vezes esquece o nome do arquivo."""
    return name or ("file.csv" if type == "text/csv" else "file")


def forwarded(name):
    """Um e-mail dentro de outro costuma vir sem nome de arquivo, ou com o assunto no lugar."""
    return (name or "forwarded").removesuffix(".eml") + ".eml"


def written(plain, html):
    """O texto de um e-mail: a parte simples ou, se ela não veio, o HTML sem as marcas."""
    return _safe("\n".join(plain).strip() or _without_marks("\n".join(html)[:MAX_HTML]))


class _Marks(html.parser.HTMLParser):
    """Uma linha por bloco, células separadas por tabulação e o endereço depois do texto do link."""
    HIDDEN = ("script", "style", "title")
    BLOCKS = ("br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4")

    def __init__(self):
        super().__init__()
        self.text, self.hidden, self.link = [], 0, ""

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in self.HIDDEN
        self.link = dict(attrs).get("href") or "" if tag == "a" else self.link
        self.text.append("\n" if tag in self.BLOCKS else "\t" if tag in ("td", "th") else "")

    def handle_endtag(self, tag):
        self.hidden -= tag in self.HIDDEN and self.hidden > 0
        self.text.append("\n" if tag in self.BLOCKS else f" <{self.link}>" if tag == "a" and self.link.startswith("http") else "")

    def handle_data(self, data):
        self.text.append("" if self.hidden else re.sub(r"\s+", " ", data))


def _without_marks(source):
    page = _Marks()
    with contextlib.suppress(Exception):  # HTML estragado: fica o que deu para ler até ali
        page.feed(source)
        page.close()
    lines = (line.strip() for line in "".join(page.text).splitlines())
    return "\n".join(line for line in lines if line)


def decode(data, *charsets):
    """O conjunto de letras declarado às vezes não existe ou é mentira: o que não dá certo passa a vez."""
    for charset in (*charsets, "utf-8"):
        with contextlib.suppress(LookupError, ValueError):
            if codecs.lookup(charset or "utf-8").name not in NOT_LETTERS:
                return data.decode(charset or "utf-8")
    return data.decode("cp1252", "replace")


def words(text):
    """`=?utf-8?q?Relat=C3=B3rio?=` vira `Relatório`, numa linha só. Pedaço estragado fica como veio."""
    text = (text or "")[:MAX_HEAD]
    with contextlib.suppress(Exception):
        text = "".join(one if isinstance(one, str) else decode(one, charset) for one, charset in email.header.decode_header(text))
    return " ".join(_safe(text).split())


def sender(text):
    """`(nome, endereço)`. O endereço é o que está em `<>` no fim. Antes dele o nome é livre: pode ter vírgula, ou o endereço de outro."""
    text = (text or "")[:MAX_HEAD]
    found = re.fullmatch(r"(.*)<([^<>]+)>\s*", text, re.DOTALL)
    if found and re.search(r"<[^<>]*@[^<>]*>\s*,", found[1]):  # dois remetentes: escolher um seria acreditar em quem escreveu
        return words(text), ""
    name, address = (email.utils.unquote(found[1].strip()), found[2]) if found else email.utils.parseaddr(text)
    return (words(name), " ".join(_safe(address).split())) if "@" in address else (words(text), "")  # cifrado, o endereço não vale: fica como veio


# Miudezas ------------------------------------------------------------------------------------------------------------------------
def _safe(text):
    """O que cabe numa coluna: sem letra pela metade, só com espaço, linha e tabulação de espaço em branco, e com limite."""
    return re.sub(r"[^\S\n\t ]", " ", text.replace("\r\n", "\n")).encode("utf-8", "replace")[:MAX_TEXT].decode("utf-8", "ignore")


def _several(value):
    """`"a, b"` ou `["a", "b"]`, em minúsculas."""
    return [one for one in map(_small, value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))) if one]


def _small(value):
    """Para endereço e nome de arquivo. `casefold` faria de `straße.example` o `strasse.example`, que é de outra pessoa."""
    return " ".join(str(value or "").split()).lower()


def _folded(value):
    return " ".join(str(value or "").split()).casefold()
