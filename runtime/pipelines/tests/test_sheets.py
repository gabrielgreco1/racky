"""O leitor de planilhas com arquivos escritos à mão aqui: CSV de todo jeito, XLSX peça por peça, e os feitos para derrubar quem lê."""

from __future__ import annotations

import codecs
import csv
import io
import json
import random
import shutil
import struct
import subprocess
import tempfile
import time
import tracemalloc
import unittest
import warnings
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock
from xml.sax.saxutils import escape, quoteattr

from racky import clean
from racky.connect import sheets

OPEN = "http://schemas.openxmlformats.org"
KIND = f"{OPEN}/officeDocument/2006/relationships"
TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
MAIN = f'xmlns="{OPEN}/spreadsheetml/2006/main"'
FORMATS = ("General", "dd/mm/yyyy", "dd/mm/yyyy hh:mm", "h:mm:ss", "0.0%", "[h]:mm:ss", '"R$" #,##0.00')  # os estilos 0 a 6 de `xlsx`

OPENPYXL = """
import datetime as dt, json, sys, openpyxl
folder, book = sys.argv[1], openpyxl.Workbook()
for row in (["name", "n", "day", "at", "ok", "price"],
            ["São Paulo", 5, dt.date(2026, 12, 23), dt.datetime(2026, 12, 23, 12, 4, 31), True, 249.9],
            ["  x ", -1.5, dt.date(1999, 1, 1), dt.datetime(2030, 2, 28, 23, 59, 59), False, None],
            [None, 10 ** 14, None, None, None, 1e-7]):
    book.active.append(row)
book.create_sheet("Second").append(["only here"])
book.create_sheet("Sums").append(["=1+1"])
book.save(folder + "/theirs.xlsx")
ours = openpyxl.load_workbook(folder + "/ours.xlsx").active
print(json.dumps([list(row) for row in ours.iter_rows(values_only=True)], default=str))
"""


def lines(*rows: Any) -> str:
    """O miolo de uma aba. `(valor, estilo)` é uma célula com formato, None não escreve nada, e um texto que começa com < vai como está."""
    done = ""
    for y, row in enumerate(rows, 1):
        done += f'<row r="{y}">'
        for x, value in enumerate(row):
            value, style = value if isinstance(value, tuple) else (value, 0)
            place = f'r="{sheets._letter(x)}{y}" s="{style}"'
            if isinstance(value, bool):
                done += f'<c {place} t="b"><v>{value:d}</v></c>'
            elif isinstance(value, (int, float)):
                done += f"<c {place}><v>{value!r}</v></c>"
            elif value is not None:
                done += value if value.startswith("<") else f'<c {place} t="inlineStr"><is><t>{escape(value)}</t></is></c>'
        done += "</row>"
    return done


def links(*targets: tuple[str, str]) -> str:
    each = "".join(f'<Relationship Id="rId{at}" Type="{KIND}/{kind}" Target="{to}"/>' for at, (kind, to) in enumerate(targets, 1))
    return f'<Relationships xmlns="{OPEN}/package/2006/relationships">{each}</Relationships>'


def zipped(parts: dict[str, Any], pack: int = zipfile.ZIP_DEFLATED) -> bytes:
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w", pack) as zip:
        for name, text in parts.items():
            if text is not None:
                zip.writestr(name, text)
    return file.getvalue()


def xlsx(tabs: str | dict[str, str], strings: str = "", book: str = "", parts: dict[str, Any] | None = None,
         pack: int = zipfile.ZIP_DEFLATED) -> bytes:
    """Um .xlsx que o Excel abre. `tabs` é o miolo de uma aba, ou {nome: miolo}. `parts` troca uma peça, e com None ela não entra."""
    tabs = tabs if isinstance(tabs, dict) else {"Stock": tabs}
    names = {f"worksheets/sheet{at}.xml": name for at, name in enumerate(tabs, 1)}
    kinds = {**dict.fromkeys(names, "worksheet"), "sharedStrings.xml": "sharedStrings", "styles.xml": "styles"}
    types = "".join(f'<Override PartName="/xl/{part}" ContentType="{TYPE}.{kind}+xml"/>' for part, kind in kinds.items())
    formats = "".join(f'<numFmt numFmtId="{164 + at}" formatCode={quoteattr(code)}/>' for at, code in enumerate(FORMATS))
    styles = "".join(f'<xf numFmtId="{164 + at}" fontId="0" fillId="0" borderId="0" xfId="0"><alignment/></xf>'
                     for at in range(len(FORMATS)))
    return zipped({
        "[Content_Types].xml": f'<Types xmlns="{OPEN}/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/>'
                               '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               f'<Override PartName="/xl/workbook.xml" ContentType="{TYPE}.sheet.main+xml"/>{types}</Types>',
        "_rels/.rels": links(("officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": f'<workbook {MAIN} xmlns:r="{KIND}">{book}<sheets>' + "".join(
            f'<sheet name={quoteattr(name)} sheetId="{at}" r:id="rId{at}"/>' for at, name in enumerate(tabs, 1)) + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": links(*((kind, part) for part, kind in kinds.items())),
        "xl/sharedStrings.xml": f"<sst {MAIN}>{strings}</sst>",
        "xl/styles.xml": f'<styleSheet {MAIN}><numFmts count="{len(FORMATS)}">{formats}</numFmts><fonts count="1"><font/></fonts>'
                         '<fills count="1"><fill><patternFill patternType="none"/></fill></fills><borders count="1"><border/></borders>'
                         f'<cellStyleXfs count="1"><xf numFmtId="14"/></cellStyleXfs><cellXfs count="{len(FORMATS)}">{styles}</cellXfs>'
                         '<cellStyles count="1">'
                         '<cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>',
        **{f"xl/{part}": f"<worksheet {MAIN}><sheetData>{tabs[name]}</sheetData></worksheet>" for part, name in names.items()},
        **(parts or {})}, pack)


class Case(unittest.TestCase):
    def table(self, data: bytes, *expected: Any, name: str = "stock.csv", **options: Any) -> None:
        """As linhas, cada uma como a lista dos seus valores. A primeira esperada são os nomes das colunas."""
        found = list(sheets.rows(data, name, **options))
        self.assertEqual([list(row) for row in found], [list(expected[0])] * len(found))
        self.assertEqual([list(row.values()) for row in found], [list(row) for row in expected[1:]])

    def refuses(self, data: bytes, why: str, name: str = "stock.csv", **options: Any) -> None:
        with self.assertRaises(sheets.Unreadable) as caught:
            list(sheets.read(name, data, **options))
        self.assertEqual(str(caught.exception), why)


class TextTests(Case):
    def test_the_separator_is_found(self) -> None:
        for one in ";,\t|":
            with self.subTest(separator=one):
                self.table(f"sku{one}stock{one}where\nA-1{one}5{one}SP\n\nB-2{one}7{one}RJ".encode(),
                           ("sku", "stock", "where"), ("A-1", "5", "SP"), ("B-2", "7", "RJ"))

    def test_a_comma_in_a_number_or_a_text_is_not_the_separator(self) -> None:
        self.table(b"sku;price\nA;1,5\nB;2,75\n", ("sku", "price"), ("A", "1,5"), ("B", "2,75"))
        self.table(b"name;city, state;price\nAna;Rio, RJ;1,5\nRui;Santos, SP;2\n", ("name", "city, state", "price"),
                   ("Ana", "Rio, RJ", "1,5"), ("Rui", "Santos, SP", "2"))
        self.table(b"id,tags\n1,a;b\n2,c;d;e\n", ("id", "tags"), ("1", "a;b"), ("2", "c;d;e"))
        self.table(b'a,b\n"1,5","x;y"\n', ("a", "b"), ("1,5", "x;y"))
        self.table("Цена, руб.;Сумма, руб.\n1,50;3,00\n2,25;4,50\n".encode(), ("Цена, руб.", "Сумма, руб."), ("1,50", "3,00"),
                   ("2,25", "4,50"))
        self.table(b"id, name, price\n1,Ana,5\n2, Rui, 6\n", ("id", "name", "price"), ("1", "Ana", "5"), ("2", "Rui", "6"))
        self.table(b"a;b;c;d\n1;2\n3,5;4;5\n6;7\n", "abcd", ("1", "2", None, None), ("3,5", "4", "5", None), ("6", "7", None, None))
        self.table(b"last, first;n\nSouza, Ana;5;\nLima, Rui;6;\n", ("last, first", "n"), ("Souza, Ana", "5"), ("Lima, Rui", "6"))
        self.table(b"last, first;n;note\nSouza, Ana;5;\nLima, Rui;;\n", ("last, first", "n", "note"), ("Souza, Ana", "5", None),
                   ("Lima, Rui", None, None))

    def test_one_column_needs_no_separator(self) -> None:
        self.table(b"sku\nA-1\nB-2", ("sku",), ("A-1",), ("B-2",))
        self.table(b"name\nSouza, Ana\nLima, Rui\n", ("name",), ("Souza, Ana",), ("Lima, Rui",))
        self.table(b"price\n1,50\nR$ 2,75\n", ("price",), ("1,50",), ("R$ 2,75",))
        self.table(b"city, state\nRio\nSantos\n", ("city, state",), ("Rio",), ("Santos",))
        self.table(b"colors\nred, green, blue\nred, green, blue, white\n", ("colors",), ("red, green, blue",), ("red, green, blue, white",))
        self.table(b"sku,notes\nA-1\n\"x, y\"\n", ("sku", "notes"), ("A-1", None), ("x, y", None))

    def test_excel_says_the_separator_in_the_first_line(self) -> None:
        self.table(b"sep=|\r\na;b|c\r\n1;2|3\r\n", ("a;b", "c"), ("1;2", "3"))
        self.assertEqual(list(sheets.read("a.csv", b"sep=;\na;b\n1;2\n")), [(3, {"a": "1", "b": "2"})])

    def test_every_encoding(self) -> None:
        text, table = "cidade;preço\r\nSão Paulo;R$ 5 – “ação” €\r\n", (("cidade", "preço"), ("São Paulo", "R$ 5 – “ação” €"))
        for codec in ("utf-8", "utf-8-sig", "cp1252", "utf-16", "utf-16-le", "utf-16-be", "utf-32"):
            with self.subTest(codec=codec):
                self.table(text.encode(codec), *table)
        self.table(codecs.BOM_UTF16_BE + text.encode("utf-16-be"), *table)
        self.table("名;値\n東京;5\n".encode(), ("名", "値"), ("東京", "5"))

    def test_a_windows_line_pasted_in_a_utf8_file(self) -> None:
        good = "cidade;n\n" + "São João;1\n" * 5
        self.table(good.encode() + "Ribeirão Preto;2\n".encode("cp1252"), ("cidade", "n"), *[("São João", "1")] * 5,
                   ("Ribeirão Preto", "2"))
        self.table(codecs.BOM_UTF8 + good.encode() + "Ribeirão Preto;2\n".encode("cp1252"), ("cidade", "n"), *[("São João", "1")] * 5,
                   ("Ribeirão Preto", "2"))
        self.table(good.encode() + "Sã".encode()[:-1], ("cidade", "n"), *[("São João", "1")] * 5, ("SÃ", None))  # cortado no meio da letra
        self.table("a;b\n1;xy".encode("utf-16")[:-1], "ab", ("1", "x\ufffd"))
        self.table("a;b\n“CAFÉ”;1\nmaçã;2\n".encode("cp1252"), ("a", "b"), ("“CAFÉ”", "1"), ("maçã", "2"))  # aqui É” também é UTF-8

    def test_quotes(self) -> None:
        self.table(b'a;b\n"x;y";"say ""hi"""\n"two\nlines";""\n', ("a", "b"), ("x;y", 'say "hi"'), ("two\nlines", None))
        self.table(b"\n'a','b'\n'x, y','it''s'\n", ("a", "b"), ("x, y", "it's"))
        self.table(b'a, "b" ,c\n1, "x, y" ,3\n', ("a", "b", "c"), ("1", "x, y", "3"))
        self.assertEqual([line for line, _ in sheets.read("a.csv", b'a;b\n1;"x\ny\nz"\n\n2;w\n')], [2, 6])

    def test_a_whole_line_in_quotes(self) -> None:
        """O que sai do Excel em português quando a pessoa abre um CSV com vírgula e salva."""
        for header in (b"sku,name,n", b'"""sku"",""name"",n"'):
            self.table(header + b'\n"1,""x, y"",5"\n2,z,6\n"3,""two\nlines"",7"\n"4, ""w, z"", 8"\n', ("sku", "name", "n"),
                       ("1", "x, y", "5"), ("2", "z", "6"), ("3", "two\nlines", "7"), ("4", "w, z", "8"))
        self.table(b'sku,name\n"1,""x, y"""\n', ("sku", "name"), ("1", "x, y"))
        self.table(b'said,by\n"""Hi"", Ana",Rui\n"""Hi, Ana"""\n', ("said", "by"), ('"Hi", Ana', "Rui"), ('"Hi, Ana"', None))
        self.table(b'said\n"""Hi"", Ana"\n', ("said",), ('"Hi", Ana',))
        self.table(b'said,by\n"""Hi"" Ana, hello"\n', ("said", "by"), ('"Hi" Ana, hello', None))
        self.table(b'said,by,to\n"""Hi"", Ana"\n', ("said", "by", "to"), ('"Hi", Ana', None, None))

    def test_a_quote_nobody_escaped(self) -> None:
        self.table(b'a;b;c\n1;"TV 50" 4K";2\n3;"x "y; z" w";4\n5;"a ""b"" 9" c";6\n', ("a", "b", "c"), ("1", 'TV 50" 4K', "2"),
                   ("3", 'x "y; z" w', "4"), ("5", 'a "b" 9" c', "6"))
        self.table(b'a;b\n5" pipe;1\n', ("a", "b"), ('5" pipe', "1"))
        self.refuses(b'a;b;c\n1;"TV 50" 4K"\n', "has a quote out of place on line 2.")
        self.refuses(b'"a;b\n1;2\n', "has a quote out of place on line 1.")
        self.refuses(b'a;b\n1;"open\n2;x\n', "has a quote out of place on line 2.")
        self.refuses(b'a;b\n1;"open\n' + b"2;x\n" * 50_000, "has a quote out of place on line 2.")
        self.refuses(b'a;b;c\n1;"x"";2\n3;"y";4\n', "has a quote out of place on line 2.")  # a linha 3 já foi lida, e se perderia
        self.refuses(b'a;b;c\n1;"TV;5\n2;"Mouse";50\n', "has a quote out of place on line 2.")
        self.refuses(b'a;b\n1;"TV 50" 4K\nwide"\n', "has a quote out of place on line 2.")

    def test_a_value_in_the_wrong_column_stops_the_reading(self) -> None:
        self.refuses(b"name;street;n\nAna;Rua A;5\nRui;Rua B; fundos;7\n", "has 4 values on line 3, but 3 columns in the header.")
        self.refuses(b"a;b\n1;2;3\n4;5;6\n", "has 3 values on line 2, but 2 columns in the header.")
        self.table(b"a;b\n1;2;;\n3\n;4\n", ("a", "b"), ("1", "2"), ("3", None), (None, "4"))
        self.assertEqual(list(sheets.rows(b"1;2\n3;4;5\n", "a.csv", header=0)), [{"A": "1", "B": "2"}, {"A": "3", "B": "4", "C": "5"}])

    def test_the_header(self) -> None:
        self.table(b"\n;;\n sku ;Vl.  Total;sku;;\n1;2;3;;\n", ("sku", "Vl. Total", "sku 2"), ("1", "2", "3"))
        self.assertEqual(list(sheets.rows(b"a;;b\n1;x;2\n3;;4\n", "a.csv")), [{"a": "1", "B": "x", "b": "2"}, {"a": "3", "b": "4"}])
        self.table(b"Stock\nof today\na;b\n1;2\n", ("a", "b"), ("1", "2"), header=3)
        self.assertEqual(list(sheets.read("a.csv", b"1;2\n3;\n", header=0)), [(1, {"A": "1", "B": "2"}), (2, {"A": "3"})])
        self.assertEqual(list(sheets.rows(b"a;b\n", "a.csv")), [])
        self.assertEqual(list(sheets.rows(b"PK;name\n1;Ana\n", "a.csv")), [{"PK": "1", "name": "Ana"}])
        self.assertEqual(list(sheets.rows(b"<Ticker>,<Date>\nX,1\n", "a.csv")), [{"<Ticker>": "X", "<Date>": "1"}])
        self.table('\ufeff\ufeff"prec\u0327o\u200b";"sku\xa0"\n1;2\n'.encode(), ("preço", "sku"), ("1", "2"))

    def test_a_title_over_the_table_is_told_and_not_read_as_the_header(self) -> None:
        for one in ";,\t":
            data = f"Stock, today\n\nsku{one}name{one}n\n1{one}x{one}5\n2{one}y{one}6\n".encode()
            self.refuses(data, "has 3 values on line 3, but 1 column in the header." if one != "," else
                               "has 3 values on line 3, but 2 columns in the header.")
            self.table(data, ("sku", "name", "n"), ("1", "x", "5"), ("2", "y", "6"), header=2)
            self.refuses(f"Stock\nsku{one}n\nA{one}5\n".encode(), "has 2 values on line 2, but 1 column in the header.")
            self.refuses(f"Stock{one * 3}\nsku{one}name{one}n{one}\nA{one}x{one}5{one}\n".encode(),  # como o Excel salva
                         "has 3 values on line 2, but one column name. The names are on another line.")
        self.refuses(xlsx(lines(["Stock"], ["sku", "n"], [1, 2])),
                     "has 2 values on line 2, but one column name. The names are on another line.")
        self.refuses(xlsx(lines(["Stock", None, None, "2026"], ["sku", "name", "n", "x", "y"])),
                     "has 5 values on line 2, but 2 column names. The names are on another line.")

    def test_everything_stays_text(self) -> None:
        self.table(b'code;value;when\n00123; 1.234 ;03/04/2026\n="00124";"=""7""";N/A\n5;"=""7";-\n', ("code", "value", "when"),
                   ("00123", "1.234", "03/04/2026"), ("00124", "7", "N/A"), ("5", '="7', "-"))

    def test_what_old_systems_leave(self) -> None:
        self.table(b"a;b\r1;2\r3;4\r", ("a", "b"), ("1", "2"), ("3", "4"))
        self.table(b"a;b\r\r\n1;2\r\r\n", ("a", "b"), ("1", "2"))
        self.table(b"a;b\r\n1;2\r\n\x1a", ("a", "b"), ("1", "2"))
        self.table(b"a;b\n" + b"1;2\n" * 2_000 + b"3;4\0\0\n", ("a", "b"), *[("1", "2")] * 2_000, ("3", "4"))

    def test_any_table_written_by_a_csv_library_reads_back(self) -> None:
        dice = random.Random(1)
        pieces = ("a", "ção", "Ü", "5", " ", ",", ";", "\t", "|", '"', "'", "\n", "é", "“", "€", ".", "-")
        for _ in range(1_500):
            names = [f"{word} {at}" for at, word in enumerate(dice.choices(("nome", "preço", "Vl. Total", "dia"), k=dice.randint(1, 6)))]
            codec = dice.choice(("utf-8", "utf-8-sig", "cp1252", "utf-16"))
            known = pieces if codec != "cp1252" else [one for one in pieces if one not in "“€"]  # É” do Windows também é UTF-8
            table = [["".join(dice.choices(known, k=dice.randint(0, 6))) for _ in names] for _ in range(dice.randint(1, 8))]
            file = io.StringIO()
            write = csv.writer(file, delimiter=dice.choice(";,\t|"), quoting=dice.choice((csv.QUOTE_MINIMAL, csv.QUOTE_ALL)),
                               lineterminator=dice.choice(("\n", "\r\n")))
            write.writerows([names, *table])
            data = file.getvalue().encode(codec)
            expected = [[cell.strip() or None for cell in row] for row in table]
            with self.subTest(data=data, codec=codec):
                self.table(data, names, *(row for row in expected if any(row)))


class ExcelTests(Case):
    def test_every_kind_of_cell(self) -> None:
        strings = ("<si><t> Ana </t></si><si>\n<r><rPr><b/></rPr><t>São</t></r>\n<r><t xml:space='preserve'> Paulo</t></r>\n</si>"
                   "<si><t>東京</t><rPh sb='0' eb='2'><t>トウ</t><t>キョウ</t></rPh><t>都</t></si><si><t/></si>"
                   "<si><t>a_x000D__x000a_b _x005F_x0041_ _xD83D__xDE00_</t></si>")
        rows = lines(
            ["a", "b", "c", "d", "e"],
            ['<c r="A2" t="s"><v>0</v></c>', '<c r="B2" t="s"><v>1</v></c>', '<c r="C2" t="s"><v>2</v></c>', '<c r="D2" t="s"><v>3</v></c>',
             '<c r="E2" t="s"><v>4</v></c>'],
            ['<c r="A3" t="inlineStr"><is><r><t>x</t></r><r><t>y</t></r></is></c>', '<c r="B3" t="str"><f>A1&amp;"1"</f><v>a1</v></c>',
             '<c r="C3" t="e"><v>#N/A</v></c>', '<c r="D3" t="d"><v>2026-12-23T12:04:31</v></c>', '<c r="E3" t="str"><f>""</f><v></v></c>'],
            [True, False, 5, 249.9, '<c r="E4"><f>1+1</f><v>2</v></c>'],
            ['<c r="A5" t="s"/>', '<c r="B5" s="3"/>', '<c r="C5" t="b"/>', '<c r="D5" t="str"/>'], ["  ", "z"])
        self.table(xlsx(rows, strings), "abcde", ("Ana", "São Paulo", "東京都", None, "a\r\nb _x0041_ 😀"),
                   ("xy", "a1", "#N/A", "2026-12-23T12:04:31", None), (True, False, 5, 249.9, 2), (None, "z", None, None, None))

    def test_numbers(self) -> None:
        written = {"1249.9000000000001": 1249.9, "0.30000000000000004": 0.3, "0.15000000000873115": 0.15,  # =100000,10-99999,95
                   "0.33333333333333331": 1 / 3, "1.23456789012345E+14": 123456789012345, "1.5E+3": 1500, "-7": -7, "5.0": 5, "0": 0,
                   "007": 7, "123456789012345": 123456789012345, "1234567890123456": 1234567890123456,
                   "120210123456789012": 120210123456789012, "1E-7": 1e-7, "abc": "abc",
                   "NaN": "NaN"}
        for text, number in written.items():
            with self.subTest(text=text):
                [row] = sheets.rows(xlsx(lines(["n"], [f'<c r="A2"><v>{text}</v></c>'])), "a.xlsx")
                self.assertEqual((row["n"], type(row["n"])), (number, type(number)))
                json.dumps(row, allow_nan=False)

    def test_an_id_that_excel_rounded_is_not_taken_for_whole(self) -> None:
        for text in ("1234567890123450", "1.23456789012345E+19", "3.5170812345678E+43"):
            [row] = sheets.rows(xlsx(lines(["id"], [f'<c r="A2"><v>{text}</v></c>'])), "a.xlsx")
            for type in ("id", "integer"):
                with self.subTest(text=text, type=type), self.assertRaisesRegex(clean.Unreadable, "was rounded on the way and lost digits"):
                    clean.value(type, row["id"])

    def test_dates_come_from_the_format(self) -> None:
        for raw, style, expected in (
            (46379, 1, "2026-12-23"), (46379.50313657407, 1, "2026-12-23 12:04:31"), (46379, 2, "2026-12-23 00:00:00"), (46379, 0, 46379),
            (46379.50313657407, 2, "2026-12-23 12:04:31"), (46379.5031394676, 2, "2026-12-23 12:04:31.250"), (0.50313657407, 3, "12:04:31"),
            (46379.5, 3, "2026-12-23 12:00:00"), (0, 3, "00:00:00"), (0, 1, None), (1, 1, "1900-01-01"), (59, 1, "1900-02-28"),
            (61, 1, "1900-03-01"), (2958465, 1, "9999-12-31"), (2958466, 1, 2958466), (-1, 1, -1), (1.5, 5, "36:00:00"),
            (0.125, 4, "12.5%"), (1, 4, "100%"), (0.07, 4, "7%"), (0, 4, "0%"), (249.9, 6, 249.9)):
            with self.subTest(raw=raw, style=style):
                self.table(xlsx(lines(["a"], [(raw, style)])), "a", *([(expected,)] if expected is not None else []))

    def test_clean_reads_what_comes_out(self) -> None:
        [row] = sheets.rows(xlsx(lines(["day", "at", "off", "total"], [(46379, 1), (46379.50313657407, 2), (0.125, 4), (249.9, 6)])),
                            "a.xlsx")
        fields = {"day": {"type": "date"}, "at": {"type": "time", "zone": "America/Sao_Paulo"}, "off": {"type": "percent"},
                  "total": {"type": "money"}}
        found, *_, problems = clean.item(row, fields)
        self.assertEqual(problems, [])
        self.assertEqual({name: clean.show(value) for name, value in found.items()},
                         {"day": "2026-12-23", "at": "2026-12-23 15:04", "off": "12.5", "total": "249.90"})

    def test_formats(self) -> None:
        for codes, shape in {
            ("General", "0", "0.00", "#,##0.00", "@", "0.00E+00", '"R$" #,##0.00', "[$R$-416] #,##0.00", "#,##0.00 USD", "[Red]-0", "# ?/?",
             "", '0" dias"', r"0\d", "_-* #,##0.00_-;-* #,##0.00_-;_-* \"-\"??_-;_-@_-", "[Magenta]General"): None,
            ("0%", "0.0%", "0.00%;[Red]-0.00%"): "percent",
            ("dd/mm/yyyy", "yyyy-mm-dd", "mmm/yy", "d-mmm", "mmmm", "yyyy", "dddd", "[$-416]d-mmm-yy;@",
             '[$-F800]dddd\\,\\ mmmm\\ dd\\,\\ yyyy',
             'yyyy"年"m"月"d"日"', "[$-411]ge.m.d;@", '"às" dd/mm'): "date",
            ("h:mm", "hh:mm:ss", "h:mm AM/PM", "[$-F400]h:mm:ss\\ AM/PM", "mm:ss", "mm:ss.0", 'h"h"mm'): "clock",
            ("dd/mm/yyyy hh:mm", "dddd h:mm", "yyyy h:mm", "m/d/yy h:mm", "yyyy\\-mm\\-dd\\ hh:mm:ss.000"): "both",
            ("[h]:mm:ss", "[mm]:ss", "[hh]:mm"): "length",
        }.items():
            for code in codes:
                with self.subTest(code=code):
                    self.assertEqual(sheets._shape(code), shape)

    def test_formats_known_only_by_number(self) -> None:
        """Como 46379 e zero aparecem em cada formato que o padrão do Excel numera e o arquivo não descreve."""
        known = {(46379, 0): (0, 1, 2, 3, 4, 11, 12, 13, 26, 37, 38, 39, 40, 41, 44, 48, 49, 59), ("4637900%", "0%"): (9, 10),
                 ("2026-12-23", None): (14, 15, 16, 17, *range(27, 32), 36, *range(50, 59)), ("2026-12-23 00:00:00", None): (22,),
                 ("2026-12-23 00:00:00", "00:00:00"): (18, 19, 20, 21, *range(32, 36), 45, 47), ("1113096:00:00", "00:00:00"): (46,)}
        expected = [(number, *shown) for shown, numbers in known.items() for number in numbers]
        styles = "".join(f'<xf numFmtId="{number}"/>' for number, *_ in expected)
        self.table(xlsx(lines("nab", *([number, (46379, at), (0, at)] for at, (number, *_) in enumerate(expected))),
                        parts={"xl/styles.xml": f"<styleSheet {MAIN}><cellXfs>{styles}</cellXfs></styleSheet>"}), "nab", *expected)

    def test_days_of_an_old_mac(self) -> None:
        self.table(xlsx(lines("a", [(44917, 1)], [(1, 1)]), book='<workbookPr date1904="1"/>'), "a", ("2026-12-23",), ("1904-01-02",))

    def test_sheets_by_name(self) -> None:
        data = xlsx({"Capa": lines("a", [1]), "Preços & Cia": lines("b", [2])})
        self.table(data, "a", (1,))
        for name in ("Preços & Cia", " preços & cia "):
            self.table(data, "b", (2,), sheet=name)
        self.refuses(data, 'has no sheet "Stock". It has: Capa, Preços & Cia.', sheet="Stock")
        self.table(b"a;b\n1;2\n", "ab", "12", sheet="Stock")

    def test_the_first_sheet_is_the_first_one_a_person_sees(self) -> None:
        kinds = (("chartsheet", "chart.xml"), ("worksheet", "worksheets/sheet1.xml"), ("worksheet", "/xl/worksheets/sheet2.xml"))
        book = "".join(f'<sheet name="{name}" sheetId="{at}" state="{state}" r:id="rId{at}"/>'
                       for at, (name, state) in enumerate((("Chart", "visible"), ("Lists", "veryHidden"), ("Data", "visible")), 1))
        data = xlsx({"Lists": lines("a", [1]), "Data": lines("b", [2])}, parts={
            "xl/workbook.xml": f'<workbook {MAIN} xmlns:r="{KIND}"><sheets>{book}</sheets></workbook>',
            "xl/_rels/workbook.xml.rels": links(*kinds)})
        self.table(data, "b", (2,))
        self.table(data, "a", (1,), sheet="Lists")

    def test_other_programs_write_the_same_thing_in_other_ways(self) -> None:
        bare = ('<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row><row/>'
                '<row><c><v>1</v></c><c><v>2</v></c></row>')
        self.assertEqual(list(sheets.read("a.xlsx", xlsx(bare))), [(3, {"a": 1, "b": 2})])
        self.assertEqual(list(sheets.rows(xlsx(bare), "a.xlsx", header=0)), [{"A": "a", "B": "b"}, {"A": 1, "B": 2}])
        inside = lines("ab", [1, 2])
        prefixed = f"<x:worksheet xmlns:x='http://purl.oclc.org/ooxml/spreadsheetml/main'><x:sheetData>{inside}</x:sheetData></x:worksheet>"
        for tag in ("row", "c", "v", "is", "t"):
            prefixed = prefixed.replace(f"<{tag}", f"<x:{tag}").replace(f"</{tag}>", f"</x:{tag}>")
        for part in (prefixed, ('<?xml version="1.0" encoding="UTF-16"?>' + prefixed).encode("utf-16"),
                     codecs.BOM_UTF8 + prefixed.encode()):
            self.table(xlsx("", parts={"xl/worksheets/sheet1.xml": part}), "ab", (1, 2))
        file = zipfile.ZipFile(io.BytesIO(xlsx(inside)))
        self.table(zipped({name.replace("/", "\\").upper(): file.read(name) for name in file.namelist()}), "ab", (1, 2))
        self.table(xlsx(inside, pack=zipfile.ZIP_STORED), "ab", (1, 2))
        main = links(("extended-properties", "docProps/app.xml"), ("officeDocument", "xl/workbook.xml"))
        self.table(xlsx(inside, parts={"_rels/.rels": main}), "ab", (1, 2))
        self.table(xlsx(inside, parts={"_rels/.rels": None, "xl/styles.xml": None, "xl/sharedStrings.xml": None,
                                       "xl/_rels/workbook.xml.rels": links(("worksheet", "worksheets/sheet1.xml"))}), "ab", (1, 2))

    def test_the_shape_of_the_table(self) -> None:
        self.assertEqual(list(sheets.read("a.xlsx", xlsx(lines([], ["sku", None, "n"], ["A", None, 1], [], ["B", 7, None],
                                                               [None, None, 2, None, "ok?"])))),
                         [(3, {"sku": "A", "n": 1}), (5, {"sku": "B", "n": None, "B": 7}), (6, {"sku": None, "n": 2, "E": "ok?"})])
        self.table(xlsx(lines([2024, (46379, 1), True], [1, 2, 3])), ("2024", "2026-12-23", "true"), (1, 2, 3))
        self.table(xlsx(lines(["Title"], [], ["a", "b", "c"], [1, 2, 3])), "abc", (1, 2, 3), header=2)
        self.assertEqual(list(sheets.rows(xlsx(lines([1, None, 3])), "a.xlsx", header=0)), [{"A": 1, "C": 3}])
        far = "".join(f'<c r="{place}1"><v>{at}</v></c>' for at, place in enumerate(("Z", "AA", "AZ", "BA", "ZZ", "AAA", "XFD")))
        self.assertEqual(list(sheets.rows(xlsx(f'<row r="1">{far}</row>'), "a.xlsx", header=0)),
                         [{"Z": 0, "AA": 1, "AZ": 2, "BA": 3, "ZZ": 4, "AAA": 5, "XFD": 6}])

    def test_a_button_on_the_sheet_is_not_a_row(self) -> None:
        """O lugar de um botão também é escrito com `row`, depois das células. A última linha já saiu uma vez a mais por causa dele."""
        place = '<xdr:col xmlns:xdr="x">1</xdr:col><xdr:row xmlns:xdr="x">3</xdr:row>'
        button = f'<controls><control name="b"><anchor><from>{place}</from><to>{place}</to></anchor></control></controls>'
        cells = lines("ab", [1, 2]) + '<row r="1048576"><c r="A1048576"><v>3</v></c></row>'
        data = xlsx("", parts={"xl/worksheets/sheet1.xml": f"<worksheet {MAIN}>{button}<sheetData>{cells}</sheetData>{button}</worksheet>"})
        self.assertEqual(list(sheets.read("a.xlsx", data)), [(2, {"a": 1, "b": 2}), (1_048_576, {"a": 3, "b": None})])

    def test_a_formula_nobody_calculated(self) -> None:
        later, why = '<calcPr calcId="124519" fullCalcOnLoad="1"/>', "Open it in Excel and save it again."
        for cell in ('<c r="B2"><f>A2*2</f></c>', '<c r="B2"><f>A2*2</f><v/></c>', '<c r="B2" t="b"><f>A2=1</f><v></v></c>'):
            self.refuses(xlsx(lines("ab", [1, cell])), f"has a formula without its result in B2. {why}")
        zero = '<c><f>A2*2</f><v>0</v></c>'  # todas em zero: foi um programa que escreveu, e pediu para o Excel fazer a conta depois
        self.refuses(xlsx(lines("ab", [5, zero], [6, zero]), book=later), f"has formulas without their results. {why}")
        self.table(xlsx(lines("ab", [5, zero], [6, zero])), "ab", (5, 0), (6, 0))
        self.table(xlsx(lines("ab", [0, zero], [6, "<c><f>A3*2</f><v>12</v></c>"]), book=later), "ab", (0, 0), (6, 12))
        self.table(xlsx(lines("ab", [5, '<c t="b"><f>A2=6</f><v>0</v></c>'], [6, '<c t="str"><f>""</f><v/></c>'], [0, 0]),
                        book=later), "ab", (5, False), (6, None), (0, 0))

    def test_a_sheet_that_ends_too_soon(self) -> None:
        self.refuses(xlsx("", parts={"xl/worksheets/sheet1.xml": f"<worksheet {MAIN}><sheetData>{lines('a', [1], [2])}"}),
                     "is damaged and does not open.")

    def test_rows_come_out_before_the_file_ends(self) -> None:
        found = sheets.rows(xlsx(lines("a", *([at] for at in range(50_000))) + "</broken>"), "a.xlsx")
        self.assertEqual([next(found)["a"] for _ in range(1_000)], list(range(1_000)))
        with self.assertRaisesRegex(sheets.Unreadable, "is damaged and does not open."):
            list(found)

    def test_the_same_as_openpyxl(self) -> None:
        """Os dois lados: ele abre o arquivo escrito à mão aqui, e o leitor daqui lê o que ele escreve. Sem ele neste computador, pula."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "ours.xlsx").write_bytes(xlsx(lines("abc", ["é", 1.5, (46379, 1)], [True, (0.5, 4), (46379.5, 2)])))
        uvx = shutil.which("uvx")
        done = uvx and subprocess.run([uvx, "--offline", "--with", "openpyxl", "python", "-c", OPENPYXL, str(folder)], capture_output=True,
                                      text=True, timeout=50)
        if not done or "No solution found" in done.stderr or "offline" in done.stderr:
            self.skipTest("openpyxl is not on this computer")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout), [["a", "b", "c"], ["é", 1.5, "2026-12-23 00:00:00"], [True, 0.5, "2026-12-23 12:00:00"]])
        theirs = (folder / "theirs.xlsx").read_bytes()
        self.table(theirs, ("name", "n", "day", "at", "ok", "price"), ("São Paulo", 5, "2026-12-23", "2026-12-23 12:04:31", True, 249.9),
                   ("x", -1.5, "1999-01-01", "2030-02-28 23:59:59", False, None), (None, 10 ** 14, None, None, None, 1e-7))
        self.assertEqual(list(sheets.rows(theirs, "a.xlsx", sheet="second", header=0)), [{"A": "only here"}])
        self.refuses(theirs, "has a formula without its result in A1. Open it in Excel and save it again.", sheet="Sums", header=0)


class StrangerTests(Case):
    """Arquivos feitos para derrubar quem lê, ou para tirar alguma coisa deste computador."""

    def test_entities_never_open(self) -> None:
        laughs = "".join(f'<!ENTITY l{at} "{f"&l{at - 1};" * 10}">' for at in range(1, 10))
        for doctype in (f'<!DOCTYPE x [<!ENTITY l0 "ha">{laughs}]>', '<!DOCTYPE x [<!ENTITY l9 SYSTEM "file:///etc/hosts">]>',
                        '<!DOCTYPE x SYSTEM "http://127.0.0.1:9/x.dtd">', '<!DOCTYPE x [<!ENTITY % p SYSTEM "file:///etc/hosts"> %p;]>'):
            for part, inside in (("xl/worksheets/sheet1.xml",
                                  f"<worksheet {MAIN}><sheetData>{lines(['a'], ['&l9;'])}</sheetData></worksheet>"),
                                 ("xl/sharedStrings.xml", f"<sst {MAIN}><si><t>&l9;</t></si></sst>"),
                                 ("xl/workbook.xml", "<workbook>&l9;</workbook>")):
                with self.subTest(part=part, doctype=doctype[:40]):
                    self.refuses(xlsx(lines(["a"]), parts={part: doctype + inside}),
                                 "has a DOCTYPE inside, which Excel never writes. Racky does not open it.")

    def test_a_small_file_that_opens_huge(self) -> None:
        big = {"xl/worksheets/sheet1.xml": f"<worksheet {MAIN}>" + " " * 20_000_000 + "</worksheet>"}
        data = xlsx("", parts=big)
        self.assertLess(len(data), 30_000)
        with mock.patch.object(sheets, "MAX_OPEN", sheets.MB):
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
            self.refuses(data, "is larger than 1 MB when open.")
            self.assertLess(tracemalloc.get_traced_memory()[1], 4 * sheets.MB)
        for limit, part in (("MAX_TEXTS", "xl/sharedStrings.xml"), ("MAX_PART", "xl/styles.xml"), ("MAX_PART", "xl/workbook.xml"),
                            ("MAX_PART", "_rels/.rels"), ("MAX_PART", "xl/_rels/workbook.xml.rels")):
            with self.subTest(part=part), mock.patch.object(sheets, limit, sheets.MB):
                self.refuses(xlsx("", parts={part: big["xl/worksheets/sheet1.xml"]}), "is larger than 1 MB when open.")

    def test_the_size_the_zip_says_is_not_trusted(self) -> None:
        data = xlsx(lines("a", *([at] for at in range(9_000))))
        size = struct.pack("<I", len(f"<worksheet {MAIN}><sheetData>{lines('a', *([at] for at in range(9_000)))}</sheetData></worksheet>"))
        self.assertEqual(data.count(size), 2)
        self.refuses(data.replace(size, struct.pack("<I", 70_000)), "is damaged and does not open.")

    def test_one_text_repeated_in_every_cell(self) -> None:
        same = '<c t="s"><v>0</v></c>' * 10
        data = xlsx(lines("abcdefghij") + f"<row>{same}</row>" * 500, f"<si><t>{'x' * 1_000}</t></si>")
        self.assertEqual(sum(1 for _ in sheets.rows(data, "a.xlsx")), 500)
        with mock.patch.object(sheets, "MAX_OPEN", sheets.MB):
            self.refuses(data, "is larger than 1 MB when open.")

    def test_xml_made_to_hurt(self) -> None:
        for inside, why in (("<a>" * 200 + "</a>" * 200, "is damaged and does not open."),
                            (f'<a b="{"x" * 3_000_000}"/>', "is damaged and does not open."),
                            (f"<!--{'x' * 3_000_000}-->", "is damaged and does not open."),
                            (lines(["a"], ["x" * 200_000]), "has a cell with more than 131,072 letters."),
                            ('<row r="1"><c r="ZZZZ1"><v>1</v></c></row>', "is damaged and does not open."),
                            ('<row r="x"/>', "is damaged and does not open."), ('<row r="1048577"/>', "is damaged and does not open."),
                            ("<row>" + "<c/>" * 16_385 + "</row>", "is damaged and does not open."),
                            ('<row><c t="s"><v>9</v></c></row>', "is damaged and does not open."),
                            ('<row><c t="s"><v>x</v></c></row>', "is damaged and does not open."),
                            ("<row><c><v>1", "is damaged and does not open.")):
            with self.subTest(inside=inside[:20]):
                self.refuses(xlsx(inside), why)

    def test_too_much_of_anything(self) -> None:
        self.refuses(b"a;b\n1;2\n3;4\n", "has more than 1 rows.", limit=1)
        self.refuses(xlsx(lines("a", [1], [2], [3])), "has more than 2 rows.", limit=2)
        self.table(b"a;b\n1;2\n3;4\n", "ab", "12", "34", limit=2)
        self.refuses(b";".join([b"a"] * 2_001) + b"\n1;2\n", "has more than 2,000 columns.")
        self.assertEqual(len(next(sheets.rows(b";".join([b"a"] * 2_000) + b"\n1;2\n", "a.csv"))), 2_000)
        self.refuses(b"a;b\n1;" + b"x" * 200_000, "has a cell with more than 131,072 letters on line 2.")
        with mock.patch.object(sheets, "MAX_LINE", 100):
            for data in (b"a;b\n1;2\n" + b"1;" * 200, b'a;b\n1;2\n"x\n' + b'";"\n' * 50 + b'"\n',
                         xlsx(lines("ab", "12", ["x" * 60, "y" * 60])),
                         xlsx(lines("ab", "12", ['<c t="s"><v>0</v></c>'] * 2), f"<si><t>{'x' * 60}</t></si>")):
                self.refuses(data, "has more than 100 letters on line 3.")
        with mock.patch.object(sheets, "MAX_PARTS", 5):
            self.refuses(xlsx(lines("a")), "has too many files inside.")
        with mock.patch.object(sheets, "MAX_TAGS", 50):
            self.refuses(xlsx(lines("a", *([1] for _ in range(50)))), "is damaged and does not open.")
        with mock.patch.object(sheets, "MAX_FILE", 10):
            self.refuses(b"a;b\n1;2\n3;4\n", "is larger than 0 MB.")

    def test_small_files_that_take_forever(self) -> None:
        code = f'<styleSheet {MAIN}><numFmts><numFmt numFmtId="200" formatCode="{"[" * 900_000}"/></numFmts></styleSheet>'
        started = time.monotonic()
        self.table(xlsx(lines("a", [1]), parts={"xl/styles.xml": code}), "a", [1], name="a.xlsx")
        self.assertLess(time.monotonic() - started, 5)  # eram minutos
        self.refuses(b"a," * 3_000 + b"\n", "has more than 2,000 columns.", header=0)
        with mock.patch.object(sheets, "MAX_BLANK", 100):
            self.refuses(b"a;b\n1;2\n" + b"\n" * 101, "has more than 100 empty lines.")
            self.table(b"a;b\n1;2\n" + b";\n" * 100, "ab", "12")

    def test_nothing_outside_the_file_is_read(self) -> None:
        for target, why in (("../../../etc/hosts", "is damaged: a part of it is missing."),
                            ("file:///etc/hosts", "is damaged: a part of it is missing.")):
            self.refuses(xlsx(lines("a"), parts={"xl/_rels/workbook.xml.rels": links(("worksheet", target))}), why)
        outside = links(("worksheet", "http://127.0.0.1:9/sheet.xml")).replace("Target=", 'TargetMode="External" Target=')
        self.refuses(xlsx(lines("a"), parts={"xl/_rels/workbook.xml.rels": outside}), "has no sheet with cells.")

    def test_other_files(self) -> None:
        old, locked = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600), "EncryptedPackage".encode("utf-16-le")
        for data, why in (
            (b"", "is empty."), (b"\n;;\n", "is empty."), (old, "is an old Excel file. Save it as .xlsx or .csv."),
            (old + locked, "has a password. Send a copy without one."), (b"%PDF-1.7\n", "is a PDF, not a spreadsheet."),
            (b"\xef\xbb\xbf\n<div><table><tr><td>1</td>", "is a web page or XML, not a spreadsheet. Save it as .xlsx or .csv."),
            (b'<?xml version="1.0"?><Workbook>', "is a web page or XML, not a spreadsheet. Save it as .xlsx or .csv."),
            (b"<!DOCTYPE html>\n<html>", "is a web page or XML, not a spreadsheet. Save it as .xlsx or .csv."),
            (b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", "is not a spreadsheet."), (b"GIF89a\1\0\1\2\3\4", "is not a spreadsheet."),
            (bytes(100), "is not a spreadsheet."), (zipped({"a.txt": "x"}), "is a ZIP file, not a spreadsheet."),
            (zipped({"content.xml": "x"}), "is an OpenDocument file. Save it as .xlsx or .csv."),
            (zipped({"Index/Document.iwa": "x"}), "is a Numbers file. Export it as .xlsx or .csv."),
            (zipped({"xl/workbook.bin": "x", "_rels/.rels": links(("officeDocument", "xl/workbook.bin"))}),
             "is a binary Excel file. Save it as .xlsx or .csv."),
            (xlsx(lines("a", [1]), pack=zipfile.ZIP_LZMA), "is packed in a way Racky does not read. Save it again in Excel."),
            (xlsx(""), "is empty."), (xlsx({}), "has no sheet with cells."),
            (xlsx("", parts={"xl/worksheets/sheet1.xml": None}), "is damaged: a part of it is missing.")):
            with self.subTest(data=data[:20], why=why):
                self.refuses(data, why)
        self.refuses(b"a;b\n1;2\n", "is not a real Excel file.", name="stock.XLSX")
        self.refuses(b"", "is empty.", name="stock.xlsx")
        self.table(b"a\tb\n1\t2\n", "ab", "12", name="stock.xls")  # um sistema que exporta texto com nome de Excel
        self.table(xlsx(lines("a", [1])), "a", (1,), name="stock.csv")
        locked = bytearray(xlsx(lines("a", [1])))
        at = -1
        while (at := locked.find(b"PK\x01\x02", at + 1)) >= 0:
            locked[at + 8] |= 1
        self.refuses(bytes(locked), "has a password. Send a copy without one.")

    def test_a_broken_file_is_a_clear_error_and_never_a_crash(self) -> None:
        self.enterContext(warnings.catch_warnings())
        warnings.simplefilter("ignore", UserWarning)  # `zipfile` avisa de duas peças no mesmo lugar; os limites valem igual
        dice = random.Random(2)
        rows = lines("abc", *([at, f"São {at}", (46379.5, 2)] for at in range(20)), ['<c r="A22" t="s"><v>0</v></c>'])
        whole = {".xlsx": xlsx(rows, "<si><t>x</t></si>"), "stored.xlsx": xlsx(rows, "<si><t>x</t></si>", pack=zipfile.ZIP_STORED),
                 ".csv": 'a;b\n1;"x;y"\nSão;3\n'.encode() * 5}
        good = bad = 0
        for _ in range(6_000):
            name, data = dice.choice(list(whole.items()))
            data = bytearray(data)
            for _ in range(dice.randint(1, 4)):
                at = dice.randrange(len(data))
                if dice.random() < 0.2:
                    del data[at:at + dice.choice((1, 50, 100_000))]
                    data = data or bytearray(b"x")
                else:
                    data[at] = dice.choice((dice.randrange(256), 0, 255, 60, 34))
            try:
                for row in sheets.rows(bytes(data), name):
                    json.dumps(row, allow_nan=False)
                good += 1
            except sheets.Unreadable:
                bad += 1
        self.assertGreater(min(good, bad), 300)


if __name__ == "__main__":
    unittest.main()
