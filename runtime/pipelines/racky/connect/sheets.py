"""Planilhas em linhas: CSV (e TSV) e XLSX, só com a biblioteca padrão.

    for line, row in sheets.read("stock.csv", data): ...   # com o número da linha no arquivo
    for row in sheets.rows(data, "stock.csv"): ...

O arquivo foi feito por um estranho. Por isso ele tem tamanho máximo fechado e aberto, nada vai para o disco, nenhum endereço de dentro dele
é seguido, e XML com DOCTYPE, de onde vêm as entidades, é recusado. Quem decide o formato é o conteúdo, não o nome.

- CSV não diz o tipo de nada: tudo sai como texto. Quem lê "1.234" ou "03/04/2026" é `clean`, com as opções da coluna.
- XLSX diz: número, booleano ou texto. Data sai como texto ISO ("2026-12-23 12:04:31"), sem fuso, porque a planilha não guarda um.
  Porcentagem sai como a pessoa vê ("12.5%").
- Toda linha tem todas as colunas do cabeçalho, com None quando vazia. Coluna sem nome aparece com a letra dela, só onde tem valor.

A mensagem de `Unreadable` continua o nome do arquivo: `f"{name} {error}"`.
"""

from __future__ import annotations

import codecs
import csv
import datetime as dt
import io
import itertools
import math
import posixpath
import re
import struct
import zipfile
import zlib
from collections.abc import Callable, Iterator
from typing import Any
from xml.parsers import expat

from racky import clean

MB = 1024 * 1024
MAX_FILE = 50 * MB       # o arquivo como chega
MAX_OPEN = 256 * MB      # uma aba depois de aberta, e a soma dos textos entregues: o mesmo texto pode se repetir em toda célula
MAX_TEXTS = 64 * MB      # a lista de textos de um XLSX, que fica inteira na memória
MAX_PART = 16 * MB       # cada outra parte dele: os formatos, os nomes das abas
MAX_PARTS = 10_000       # arquivos dentro do ZIP
MAX_DEPTH = 100          # uma tag dentro da outra; uma aba de verdade usa umas 10
MAX_TAGS = 20_000_000    # num XML. Sem isto, um arquivo de 250 KB cheio de <a/> prende o computador por um minuto
MAX_TOKEN = MB           # uma tag que não termina
MAX_LINE = 2_000_000     # letras numa linha. Sem isto, um XLSX de 300 KB enche 1 GB de memória com uma linha só
MAX_CELL = 128 * 1024    # letras numa célula; é também o limite do módulo csv
MAX_COLUMNS = 2_000      # com nome
MAX_ROWS = 200_000
MAX_BLANK = 1_000_000    # linhas de CSV sem nada: 25 MB delas prendem o computador por meio minuto
MAX_FORMAT = 1_000       # letras num formato de célula; o Excel aceita 255
CHUNK = 64 * 1024
SAMPLE = 100             # linhas de CSV que decidem o separador, até 1 MB delas

Lines = Iterator[tuple[int, dict[int, Any]]]  # número da linha, e só as células com valor: {posição: valor}


class Unreadable(ValueError):
    """O arquivo não serve. O texto pode ir para a tela, depois do nome dele."""


_DAMAGED = "is damaged and does not open."


def rows(data: bytes, name: str, sheet: str | None = None, header: int = 1, limit: int = MAX_ROWS) -> Iterator[dict[str, Any]]:
    """As linhas do arquivo, uma de cada vez. As opções são as de `read`."""
    return (row for _, row in read(name, data, sheet, header, limit))


def read(name: str, data: bytes, sheet: str | None = None, header: int = 1, limit: int = MAX_ROWS) -> Iterator[tuple[int, dict[str, Any]]]:
    """`(número da linha no arquivo, {coluna: valor})`, uma de cada vez.

    `sheet` é o nome da aba de um XLSX; sem ele vale a primeira que aparece. O cabeçalho é a primeira linha com valor a partir de `header`;
    com `header=0` não há cabeçalho, e as colunas são A, B, C. Linha em branco não conta, e passar de `limit` é erro, não corte.
    Um defeito pode estar no fim do arquivo: leia até o fim uma vez antes de usar a primeira linha.
    """
    if len(data) > MAX_FILE:
        raise Unreadable(f"is larger than {MAX_FILE // MB} MB.")
    _refuse(name, data)
    names: dict[int, str] = {}  # as colunas do cabeçalho
    extra: dict[int, str] = {}  # as sem nome, pela letra
    taken: dict[str, int] = {}
    empty: dict[str, None] | None = None if header else {}
    many = letters = 0
    for number, cells in _book(data, sheet) if data.startswith(_ZIP) else _text(data, header):
        if number < header or not cells:
            continue
        if len(cells) > MAX_COLUMNS:
            raise Unreadable(f"has more than {MAX_COLUMNS:,} columns.")
        if empty is None:
            names = {at: _free(" ".join(name.split()), taken) for at, value in cells.items() if (name := clean.text(value))}
            empty = dict.fromkeys(names.values())
            continue
        others = cells.keys() - names.keys()
        if header and len(others) >= len(names):  # o que parecia o cabeçalho é um título em cima da tabela
            above = "one column name" if len(names) == 1 else f"{len(names)} column names"
            raise Unreadable(f"has {len(cells)} values on line {number}, but {above}. The names are on another line.")
        many += 1
        letters += sum(len(value) for value in cells.values() if isinstance(value, str))
        if many > limit:
            raise Unreadable(f"has more than {limit:,} rows.")
        if letters > MAX_OPEN:
            raise Unreadable(f"is larger than {MAX_OPEN // MB} MB when open.")
        for at in others - extra.keys():
            extra[at] = _free(_letter(at), taken)
        yield number, empty | {names.get(at) or extra[at]: value for at, value in cells.items()}
    if empty is None:
        raise Unreadable("is empty.")


def _free(wanted: str, taken: dict[str, int]) -> str:
    """Duas colunas "price" viram "price" e "price 2"."""
    name = wanted
    while name in taken:
        taken[wanted] += 1
        name = f"{wanted} {taken[wanted]}"
    taken[name] = 1
    return name


def _long(number: int) -> Unreadable:
    return Unreadable(f"has more than {MAX_LINE:,} letters on line {number}.")


def _letter(at: int) -> str:
    text, at = "", at + 1
    while at:
        at, rest = divmod(at - 1, 26)
        text = chr(65 + rest) + text
    return text


_ZIP, _OLD = b"PK\x03\x04", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # só "PK" pode ser o nome da primeira coluna de um CSV


def _refuse(name: str, data: bytes) -> None:
    """O que chega com nome de planilha e é outra coisa. A mensagem diz o que é, porque quem resolve é a pessoa, salvando de novo."""
    head = data[:CHUNK].removeprefix(codecs.BOM_UTF8).lstrip()
    if data.startswith(_OLD):
        if "EncryptedPackage".encode("utf-16-le") in data:
            raise Unreadable("has a password. Send a copy without one.")
        raise Unreadable("is an old Excel file. Save it as .xlsx or .csv.")
    if head.startswith(b"%PDF"):
        raise Unreadable("is a PDF, not a spreadsheet.")
    if head.startswith((b"<?xml", b"<!")) or head.startswith(b"<") and b"</" in head:  # "<Ticker>,<Date>" é um cabeçalho de CSV
        raise Unreadable("is a web page or XML, not a spreadsheet. Save it as .xlsx or .csv.")
    if data and name.lower().endswith((".xlsx", ".xlsm")) and not data.startswith(_ZIP):
        raise Unreadable("is not a real Excel file.")


def _tidy(text: str) -> str | None:
    text = text.strip()
    if text.startswith('="') and text.endswith('"'):
        text = text[2:-1].strip()  # ="00123" é como um sistema pede ao Excel para não mexer no número
    return text or None


# CSV -----------------------------------------------------------------------------------------------------------------------------
_MARKS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
          (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))  # a de UTF-32 começa com a de UTF-16
_JUNK = {0: None, 26: None, 0xFEFF: None}  # zeros de um sistema antigo, o Ctrl+Z com que o DOS termina um arquivo, e outra marca de UTF-8


def _text(data: bytes, header: int) -> Lines:
    lines = _physical(data)
    first = next(lines, "")
    asked = re.fullmatch(r"sep=(.)\s*", first, re.IGNORECASE)  # um recado para o Excel, em cima da tabela
    start = max(header, 2 if asked else 1)
    rest = itertools.islice(lines if asked else itertools.chain([first], lines), start - (2 if asked else 1), None)
    sample: list[str] = []
    while len(sample) < SAMPLE and sum(map(len, sample)) < MB and (line := next(rest, None)) is not None:
        sample.append(line)
    top = next((line.strip() for line in sample if line.strip()), "")
    quote = "'" if re.fullmatch("'.*'", top) else '"'
    delimiter = asked[1] if asked else _delimiter(sample, top, quote)
    fed: list[str] = []  # o que já foi lido da linha de agora, que com aspas pode ocupar várias do arquivo

    def feed() -> Iterator[str]:
        nonlocal letters
        for line in itertools.chain(sample, rest):
            fed.append(line)
            letters += len(line)
            if letters > MAX_LINE:
                raise _long(number)
            yield line

    reader = csv.reader(feed(), delimiter=delimiter, quotechar=quote, skipinitialspace=True, strict=True)
    width = blank = 0  # quantas colunas tem a primeira linha, e quantas linhas não têm nada
    while True:
        number, letters = start + reader.line_num, 0
        fed.clear()
        try:
            cells = next(reader)
        except StopIteration:
            return
        except csv.Error as error:
            alone = len(fed) == 1  # aspas que não fecham juntam várias linhas do arquivo numa célula
            if alone and "limit" in str(error):
                raise Unreadable(f"has a cell with more than {MAX_CELL:,} letters on line {number}.") from error
            cells = _mend(fed[0], delimiter, quote) if alone else []
            if not cells or len(cells) != (width or len(cells)):
                raise Unreadable(f"has a quote out of place on line {number}.") from error
        cells = _unwrapped(cells, delimiter, quote, width)
        if not (found := {at: value for at, cell in enumerate(cells) if (value := _tidy(cell)) is not None}):
            blank += 1
            if blank > MAX_BLANK:
                raise Unreadable(f"has more than {MAX_BLANK:,} empty lines.")
            continue
        width = width or len(cells)
        if header and max(found) >= width:  # um separador solto no meio empurra os valores para a coluna errada
            raise Unreadable(f"has {max(found) + 1} values on line {number}, but {width} column{'s' * (width > 1)} in the header.")
        yield number, found


def _physical(data: bytes) -> Iterator[str]:
    stream = io.TextIOWrapper(io.BytesIO(data), *_encoding(data), newline="")
    while line := stream.readline(MAX_LINE + 1):  # a que não couber passa do limite em `_text`, que sabe o número dela
        yield line.translate(_JUNK)


def _encoding(data: bytes) -> tuple[str, str]:
    """A codificação, e o que fazer com o que não couber nela."""
    for mark, codec in _MARKS:
        if data.startswith(mark):
            return codec, "racky.windows" if codec == "utf-8-sig" else "replace"
    head = data[:4096]
    if 0 in head:  # em UTF-16 sem marca, quase toda letra ocidental tem um zero, sempre do mesmo lado
        for codec, zeros, others in (("utf-16-le", head[1::2], head[::2]), ("utf-16-be", head[::2], head[1::2])):
            if zeros.count(0) > len(zeros) * 0.6 and 0 not in others:
                return codec, "replace"
        raise Unreadable("is not a spreadsheet.")
    accents = broken = 0
    for text in codecs.iterdecode((data[at:at + CHUNK] for at in range(0, len(data), CHUNK)), "utf-8", "replace"):
        broken += text.count("\ufffd")
        accents += len(text) - len(text.encode("ascii", "ignore"))
    # Num arquivo do Windows quase nenhum acento forma UTF-8. Se a maioria forma, o arquivo é UTF-8 com um pedaço colado do Windows.
    return ("cp1252", "replace") if broken * 2 > accents else ("utf-8", "racky.windows")


def _windows(error: UnicodeError) -> tuple[str, int]:
    """Num arquivo UTF-8, o byte que não é UTF-8 veio de um pedaço colado do Windows."""
    if not isinstance(error, UnicodeDecodeError):
        raise error
    return error.object[error.start:error.end].decode("cp1252", "replace"), error.end


codecs.register_error("racky.windows", _windows)


def _delimiter(sample: list[str], top: str, quote: str) -> str:
    """O separador que dá o cabeçalho mais largo com linhas do tamanho dele. Vírgula é a última porque aparece em texto e em número."""
    tables = {one: _split(sample, one, quote) for one in "\t;|,"}
    fits = {one: _fit(table) for one, table in tables.items()}
    if ", " in top:  # "Preço, R$;Custo, R$" tem uma vírgula por coluna, e "1,50;2,75" também
        fits[","] /= 2
    best = max(fits, key=fits.__getitem__)
    if fits[best]:
        return best
    whole = "".join(sample)
    return next((one for one, table in tables.items() if _apart(one, table, top, whole)), "\x1f")


def _apart(one: str, table: list[list[str]], top: str, whole: str) -> bool:
    """Se é um separador, quando nenhum combina o cabeçalho com as linhas. Se nenhum for, o arquivo tem uma coluna só.

    Um título em cima da tabela parece um cabeçalho de uma coluna, e sem isto a tabela inteira sairia nela. Com o separador das outras
    linhas, quem lê reclama e diz a linha. Dois pedaços também podem ser um texto ("Souza, Ana") ou um número ("1,50").
    """
    if not table or len(table[0]) > 1 and f"{one} " not in top:  # só há separadores, ou só o cabeçalho tem
        return True
    sizes = {len(cells) for cells in table[1:]}
    if len(table) < 3 or len(sizes) > 1:
        return False
    return min(sizes) > 2 or min(sizes) == 2 and f"{one} " not in whole and not table[1][1][:1].isdigit()


def _split(sample: list[str], delimiter: str, quote: str) -> list[list[str]]:
    """As linhas que não estão em branco, como este separador as cortaria."""
    try:
        cut = [_unwrapped(cells, delimiter, quote)
               for cells in csv.reader(sample, delimiter=delimiter, quotechar=quote, skipinitialspace=True)]
    except csv.Error:  # célula grande demais: quem reclama, com o número da linha, é `_text`
        return [sample[:1]]
    return [cells for cells in cut if any(map(str.strip, cells))]


def _unwrapped(cells: list[str], delimiter: str, quote: str, width: int = 0) -> list[str]:
    """`"1,""x, y"",5"`: um CSV com vírgula, aberto e salvo no Excel em português, volta com as linhas que tinham aspas numa célula só."""
    if len(cells) > 1 or not re.search(rf"(^|{re.escape(delimiter)})\s*{quote}[^{quote}]", "".join(cells)):
        return cells
    try:
        inside = next(csv.reader(cells, delimiter=delimiter, quotechar=quote, skipinitialspace=True, strict=True))
    except csv.Error:  # era mesmo um texto com aspas
        return cells
    return inside if len(inside) > 1 and width in (0, len(inside)) else cells


def _fit(table: list[list[str]]) -> float:
    """As colunas a mais que o cabeçalho tem, na proporção das linhas que têm o tamanho dele."""
    if not table:
        return 0
    used = [max(at for at, cell in enumerate(cells, 1) if cell.strip()) for cells in table]  # sem contar os separadores que sobram no fim
    same = [len(cells) == len(table[0]) or width == used[0] for cells, width in zip(table[1:], used[1:], strict=True)] or [True]
    return (used[0] - 1) * sum(same) / len(same)


def _mend(line: str, delimiter: str, quote: str) -> list[str]:
    """`"TV 50" 4K"`: quem exportou não dobrou as aspas de dentro. Aqui só fecha a célula a aspa que vem antes do separador ou do fim."""
    edge = rf"({re.escape(delimiter)}|$)"
    quoted = rf"{quote}((?:[^{quote}]|{quote}(?!\s*{edge}))*){quote}\s*"
    cell = re.compile(rf"\s*+(?:{quoted}|((?!{quote})[^{re.escape(delimiter)}]*)){edge}")
    line, at, cells = line.rstrip("\r\n"), 0, []
    while found := cell.match(line, at):
        inside, _, plain, last = found.groups()
        cells.append(plain if inside is None else inside.replace(quote * 2, quote))
        if not last:
            return cells
        at = found.end()
    return []


# XLSX ----------------------------------------------------------------------------------------------------------------------------
class _Zip:
    """O ZIP de um .xlsx. Só `feed` lê o que tem dentro, e é lá que estão os limites."""

    def __init__(self, data: bytes):
        if data.count(b"PK\x01\x02") > MAX_PARTS:  # antes de abrir, porque `zipfile` guarda a lista inteira na memória
            raise Unreadable("has too many files inside.")
        self.zip = zipfile.ZipFile(io.BytesIO(data))
        self.parts = {info.filename.replace("\\", "/").lstrip("/").lower(): info for info in self.zip.infolist()}

    def feed(self, part: str, most: int, start: Callable[[str, dict[str, str]], None], end: Callable[[str], None] | None = None,
             text: Callable[[str], None] | None = None) -> Iterator[None]:
        """Passa um XML pelas funções, aos pedaços. Devolve o controle a cada pedaço, para quem lê entregar o que já tem."""
        info = self.parts.get(part.lower())
        if info is None:
            raise Unreadable("is damaged: a part of it is missing.")
        if info.flag_bits & 1:
            raise Unreadable("has a password. Send a copy without one.")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Unreadable("is packed in a way Racky does not read. Save it again in Excel.")
        depth = seen = tags = 0

        def opened(name: str, given: dict[str, str]) -> None:
            nonlocal depth, tags
            depth += 1
            tags += 1
            if depth > MAX_DEPTH or tags > MAX_TAGS:
                raise Unreadable(_DAMAGED)
            start(name.rpartition(":")[2], given)

        def closed(name: str) -> None:
            nonlocal depth
            depth -= 1
            if end:
                end(name.rpartition(":")[2])

        def refused(*_: Any) -> None:
            raise Unreadable("has a DOCTYPE inside, which Excel never writes. Racky does not open it.")

        parser = expat.ParserCreate()
        parser.buffer_text = True
        parser.StartElementHandler, parser.EndElementHandler, parser.StartDoctypeDeclHandler = opened, closed, refused
        parser.CharacterDataHandler = text
        with self.zip.open(info) as file:
            while chunk := file.read(CHUNK):
                seen += len(chunk)  # o que saiu de verdade, não o tamanho que o ZIP diz
                if seen > most:
                    raise Unreadable(f"is larger than {most // MB} MB when open.")
                parser.Parse(chunk)
                if seen - parser.CurrentByteIndex > MAX_TOKEN:
                    raise Unreadable(_DAMAGED)
                yield
        parser.Parse(b"", True)
        yield

    def links(self, part: str) -> dict[str, tuple[str, str]]:
        """Para onde um XML aponta dentro do arquivo: `{id: (tipo, parte)}`. Endereço de fora não entra."""
        folder, _, name = part.rpartition("/")
        found = {}

        def start(tag: str, given: dict[str, str]) -> None:
            if tag == "Relationship" and given.get("TargetMode") != "External":
                path = posixpath.normpath(posixpath.join("/", folder, given.get("Target", ""))).lstrip("/")
                found[given.get("Id", "")] = given.get("Type", "").rpartition("/")[2], path

        rels = posixpath.join(folder, "_rels", f"{name}.rels")
        if rels.lower() in self.parts:
            _all(self.feed(rels, MAX_PART, start))
        return found


def _all(feed: Iterator[None]) -> None:
    for _ in feed:
        pass


def _book(data: bytes, sheet: str | None) -> Lines:
    try:
        yield from _sheet(_Zip(data), sheet)
    except Unreadable:
        raise
    except (zipfile.BadZipFile, zlib.error, struct.error, expat.ExpatError, EOFError, NotImplementedError, OverflowError, LookupError,
            ValueError) as error:
        raise Unreadable(_DAMAGED) from error


def _sheet(book: _Zip, wanted: str | None) -> Lines:
    main = next((path for kind, path in book.links("").values() if kind == "officeDocument"), "xl/workbook.xml")
    if main.lower() not in book.parts or main.lower().endswith(".bin"):
        raise Unreadable(_what(book))
    links = book.links(main)
    sheets: list[tuple[str, bool, str]] = []  # nome, se aparece, onde está
    epoch = dt.datetime(1899, 12, 30)         # de onde o Excel conta os dias
    later = False                             # se quem criou o arquivo deixou as contas para o Excel fazer

    def start(tag: str, given: dict[str, str]) -> None:
        nonlocal epoch, later
        if tag == "sheet":
            link = next((value for name, value in given.items() if name.rpartition(":")[2] == "id"), "")
            kind, path = links.get(link, ("", ""))
            if kind == "worksheet":  # uma aba também pode ser só um gráfico
                sheets.append((given.get("name", ""), given.get("state", "visible") == "visible", path))
        elif tag == "workbookPr" and given.get("date1904") in ("1", "true"):  # os do Mac antigo
            epoch = dt.datetime(1904, 1, 1)
        elif tag == "calcPr":
            later = given.get("fullCalcOnLoad") in ("1", "true")

    _all(book.feed(main, MAX_PART, start))
    path, parts = _pick(sheets, wanted), dict(links.values())
    cells = _Cells(_strings(book, parts.get("sharedStrings")), _formats(book, parts.get("styles")), epoch)
    for _ in book.feed(path, MAX_OPEN, cells.start, cells.end, cells.text):
        yield from cells.lines
        cells.lines.clear()
    if later and cells.results == {False}:  # o XlsxWriter escreve zero no resultado de toda fórmula
        raise Unreadable("has formulas without their results. Open it in Excel and save it again.")


def _what(book: _Zip) -> str:
    """Um ZIP que não é XLSX."""
    if "xl/workbook.bin" in book.parts:
        return "is a binary Excel file. Save it as .xlsx or .csv."
    if "content.xml" in book.parts:
        return "is an OpenDocument file. Save it as .xlsx or .csv."
    if "index/document.iwa" in book.parts:
        return "is a Numbers file. Export it as .xlsx or .csv."
    return "is a ZIP file, not a spreadsheet."


def _pick(sheets: list[tuple[str, bool, str]], wanted: str | None) -> str:
    if not sheets:
        raise Unreadable("has no sheet with cells.")
    if wanted is None:
        return next((path for _, seen, path in sheets if seen), sheets[0][2])
    for same in (str, lambda name: name.strip().casefold()):
        for name, _, path in sheets:
            if same(name) == same(wanted):
                return path
    raise Unreadable(f'has no sheet "{wanted}". It has: {", ".join(name[:40] for name, *_ in sheets[:20])}.')


class _Words:
    """O texto de uma célula. Pode vir em vários `<t>`, um por pedaço com cor própria. `<rPh>` é a pronúncia em japonês, não o texto."""

    def __init__(self) -> None:
        self.pieces: list[str] = []
        self.size = 0
        self.reading = self.spoken = False

    def start(self, tag: str, given: dict[str, str]) -> None:
        self.reading = tag in ("t", "v") and not self.spoken
        self.spoken = self.spoken or tag == "rPh"

    def end(self, tag: str) -> None:
        self.reading = False
        self.spoken = self.spoken and tag != "rPh"

    def text(self, data: str) -> None:
        if self.reading:
            self.size += len(data)
            if self.size > MAX_CELL:
                raise Unreadable(f"has a cell with more than {MAX_CELL:,} letters.")
            self.pieces.append(data)

    def take(self) -> str:
        text = "".join(self.pieces)
        self.pieces.clear()
        self.size = 0
        return text


def _written(text: str) -> str | None:
    """O Excel escreve `_x000D_` no lugar de uma letra que o XML não aceita."""
    if "_x" in text:
        text = re.sub("_x([0-9A-Fa-f]{4})_", lambda found: chr(int(found[1], 16)), text)
        text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").translate(_JUNK)
    return _tidy(text)


def _strings(book: _Zip, part: str | None) -> list[str | None]:
    """Os textos do arquivo. A célula guarda só a posição do dela nesta lista."""
    found: list[str | None] = []
    words = _Words()

    def end(tag: str) -> None:
        words.end(tag)
        if tag == "si":
            found.append(_written(words.take()))

    if part:
        _all(book.feed(part, MAX_TEXTS, words.start, end, words.text))
    return found


class _Cells(_Words):
    """As células de uma aba, na ordem em que o XML conta. Cada linha completa vai para `lines`."""

    def __init__(self, strings: list[str | None], formats: dict[str, str], epoch: dt.datetime):
        super().__init__()
        self.strings, self.formats, self.epoch = strings, formats, epoch
        self.lines: list[tuple[int, dict[int, Any]]] = []
        self.cells: dict[int, Any] = {}
        self.results: set[bool] = set()  # das fórmulas: False se alguma deu zero, True se alguma deu outra coisa
        self.number, self.at, self.letters = 0, -1, 0
        self.kind = self.style = ""
        self.inside = self.formula = False

    def start(self, tag: str, given: dict[str, str]) -> None:
        if not self.inside:  # fora daqui, o lugar de um botão na aba também se chama `row`
            self.inside = tag == "sheetData"
        elif tag == "c":
            self.at = _COLUMNS[given["r"].rstrip("0123456789")] if "r" in given else self.at + 1
            self.kind, self.style, self.formula = given.get("t", "n"), given.get("s", "0"), False
        elif tag == "row":
            self.number, self.at, self.letters, self.cells = int(given.get("r", self.number + 1)), -1, 0, {}
            if not 0 < self.number <= 1_048_576:  # a última do Excel
                raise Unreadable(_DAMAGED)
        else:
            self.formula = self.formula or tag == "f"
            super().start(tag, given)

    def end(self, tag: str) -> None:
        super().end(tag)
        if not self.inside:
            return
        if tag == "c":
            if self.at >= len(_COLUMNS):
                raise Unreadable(_DAMAGED)
            text = self.take()
            if self.formula:
                if not text and self.kind != "str":  # vazio só é resultado quando ele é um texto
                    place = f"{_letter(self.at)}{self.number}"
                    raise Unreadable(f"has a formula without its result in {place}. Open it in Excel and save it again.")
                self.results.add(self.kind != "n" or bool(text.strip("0.")))
            if (value := self.value(text)) is not None:
                self.cells[self.at] = value
                self.letters += len(value) if isinstance(value, str) else 0
                if self.letters > MAX_LINE:
                    raise _long(self.number)
        elif tag == "row":
            self.lines.append((self.number, self.cells))
        elif tag == "sheetData":
            self.inside = False

    def value(self, text: str) -> Any:
        if self.kind == "n":
            return _number(text.strip(), self.formats.get(self.style), self.epoch)
        if self.kind == "s" and text:
            return self.strings[int(text)]
        if self.kind == "b" and text:
            return text.strip() in ("1", "true")
        return _written(text)  # texto na própria célula, o texto de uma fórmula, uma data já escrita ou um erro como #N/A


_COLUMNS = {_letter(at): at for at in range(16_384)}  # a última do Excel é XFD


# Números e formatos --------------------------------------------------------------------------------------------------------------
_NOISE = re.compile(r'"[^"]*"|\\.|[_*].|\[(?![hms]+\])[^\]]*\]|am/pm|a/p|general|(?<=s)[.,]0+', re.IGNORECASE)
_KNOWN = {  # os formatos que o arquivo usa só pelo número. De 27 a 36 e de 50 a 58 são os da China, do Japão e da Coreia
    **dict.fromkeys((9, 10), "percent"), **dict.fromkeys((14, 15, 16, 17, *range(27, 32), 36, *range(50, 59)), "date"),
    **dict.fromkeys((18, 19, 20, 21, 32, 33, 34, 35, 45, 47), "clock"), 22: "both", 46: "length"}


def _formats(book: _Zip, part: str | None) -> dict[str, str]:
    """O que cada estilo de célula mostra, como `{"3": "date"}`. Só isso separa o número 46379 do dia 23/12/2026."""
    shapes: dict[int, str | None] = dict(_KNOWN)
    found: dict[str, str] = {}
    inside, many = False, 0

    def start(tag: str, given: dict[str, str]) -> None:
        nonlocal inside, many
        if tag == "numFmt":
            shapes[int(given["numFmtId"])] = _shape(given.get("formatCode", ""))
        elif tag == "cellXfs":  # antes dele vem "cellStyleXfs", o dos estilos com nome
            inside = True
        elif tag == "xf" and inside:
            if shape := shapes.get(int(given.get("numFmtId", 0))):
                found[str(many)] = shape
            many += 1

    if part:
        _all(book.feed(part, MAX_PART, start))
    return found


def _shape(code: str) -> str | None:
    """O que um formato mostra: "percent", "date", "clock", "both" (dia e hora), "length" (36:00:00), ou None para um número comum."""
    code = _NOISE.sub("", code[:MAX_FORMAT]).split(";")[0].lower()
    if re.search("[0#?]", code):
        return "percent" if "%" in code else None
    if "[" in code:
        return "length"
    clock = "h" in code or "s" in code
    day = "y" in code or "d" in code or "m" in code and not clock  # junto de uma hora, "m" é minuto
    return "both" if day and clock else "date" if day else "clock" if clock else None


def _number(text: str, shape: str | None, epoch: dt.datetime) -> Any:
    try:
        number = float(text)
    except ValueError:
        return _tidy(text)  # quem escreveu não avisou que era texto
    if not math.isfinite(number):
        return text
    if shape == "percent":
        return f"{(clean.exact(number) * 100).normalize():f}%"
    if shape and 0 <= number < 2_958_466:  # 31/12/9999; fora disso o Excel mostra ####
        return _moment(number, shape, epoch)
    digits = re.fullmatch("-?([0-9]{1,38})", text)
    if digits and digits[1][15:].strip("0"):
        return int(text)
    # O Excel troca por zero o que passa de 15 algarismos. Um número desses sai como float, e `clean.id` recusa em vez de usar um id errado.
    if number.is_integer() and abs(number) < 1e15:
        return int(number)
    return float(clean.exact(number))  # a conta =0,1+0,2 fica no arquivo como 0.30000000000000004, e a tela mostra 0,3


def _moment(serial: float, shape: str, epoch: dt.datetime) -> str | None:
    """O dia e a hora que um número guarda. Dia zero é data vazia; se só há a fração, é só uma hora."""
    if shape == "length":
        seconds = round(serial * 86400)
        return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    if not serial and shape != "clock":
        return None
    lost = serial < 60 and epoch.year == 1899  # para o Excel 1900 teve 29 de fevereiro
    moment = epoch + dt.timedelta(days=lost, milliseconds=round(serial * 86_400_000))
    clock = moment.time().isoformat("milliseconds" if moment.microsecond else "seconds")
    if serial < 1:
        return clock
    return f"{moment.date()}" if shape == "date" and moment.time() == dt.time() else f"{moment.date()} {clock}"
