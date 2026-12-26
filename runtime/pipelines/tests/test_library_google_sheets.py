"""Google Sheets contra uma planilha de mentira que faz o que a documentação diz: aplica um pedido inteiro ou não aplica, grava só os campos
de `fields`, põe linha nova depois da última com dado, e deixa uma pessoa mexer na aba entre a leitura e a gravação."""
from __future__ import annotations

import copy
import datetime as dt
import random
import re
import unittest
from decimal import Decimal
from unittest import mock

from racky import values
from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase
from tests.test_library_http_api import undone

BOOK = "1aBcD_efGhIjKlMnOpQrStUvWxYz0123456789-abcd"
ADDRESS = f"https://docs.google.com/spreadsheets/d/{BOOK}/edit?gid=0#gid=0"
DATE, MOMENT = {"type": "DATE", "pattern": "dd/mm/yyyy"}, {"type": "DATE_TIME"}
UTC = dt.timezone.utc


def cell(value, format=None):
    kind = "boolValue" if isinstance(value, bool) else "numberValue" if isinstance(value, (int, float)) else "stringValue"
    return ({} if value is None else {"value": value if isinstance(value, dict) else {kind: value}}) | ({"format": format} if format else {})


def number(letters: str) -> int:
    total = 0
    for letter in letters:
        total = total * 26 + ord(letter) - 64
    return total - 1


class Sheet:
    """Uma aba: `cells[linha][coluna]`, contando do zero."""

    def __init__(self, id: int, title: str, rows=(), size=(1000, 26)):
        self.id, self.title, self.rows, self.columns, self.hidden = id, title, *size, set()
        self.merges = []  # (linha, linha depois da última, coluna, coluna depois da última), contando do zero, como na API
        self.cells = [[one if isinstance(one, dict) else cell(one) for one in row] for row in rows]
        self.fit()

    def fit(self):
        self.cells += [[] for _ in range(self.rows - len(self.cells))]
        for row in self.cells:
            row += [{} for _ in range(self.columns - len(row))]

    def used(self) -> int:
        """Quantas linhas até a última com dado."""
        return max((i + 1 for i, row in enumerate(self.cells) if any("value" in one for one in row)), default=0)

    def show(self) -> list[list]:
        """Os valores, sem o que é só vazio: o que a pessoa vê."""
        rows = [[next(iter(one.get("value", {None: None}).values())) for one in row] for row in self.cells[: self.used()]]
        return [row[: max((i + 1 for i, value in enumerate(row) if value is not None), default=0)] for row in rows]


class Google:
    """O serviço. `between` roda uma vez, logo antes de aplicar a próxima gravação: é a pessoa mexendo na aba."""

    def __init__(self, *sheets: Sheet, zone="America/Sao_Paulo"):
        self.sheets, self.zone, self.between, self.refuse = list(sheets), zone, None, None

    def answer(self, seen: Seen) -> tuple:
        if self.refuse:
            return self.refuse
        if seen.path == f"/v4/spreadsheets/{BOOK}:batchUpdate" and seen.method == "POST":
            return self.change(seen)
        if seen.path != f"/v4/spreadsheets/{BOOK}":
            return 404, {"error": {"code": 404, "message": "Requested entity was not found.", "status": "NOT_FOUND"}}
        if "ranges" in seen.query:
            assert seen.query["fields"] == "sheets(data(startColumn,rowData(values(effectiveValue,effectiveFormat(numberFormat)))))"
            return 200, {"sheets": [{"data": [self.data(seen.query["ranges"])]}]}
        return 200, {"properties": {"timeZone": self.zone}, "sheets": [{"properties": {
            "sheetId": one.id, "title": one.title, "sheetType": "GRID", "gridProperties": {"rowCount": one.rows, "columnCount": one.columns}},
            **({"merges": [dict(zip(("startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"), merge)) for merge in one.merges]}
               if one.merges and "merges" in seen.query["fields"] else {})} for one in self.sheets]}

    def data(self, area: str) -> dict:
        title, first, top, last, bottom = re.fullmatch(r"'(.+)'!([A-Z]+)(\d+):([A-Z]+)(\d*)", area).groups()
        sheet = next(one for one in self.sheets if one.title == title.replace("''", "'"))
        lines = []
        for row in sheet.cells[int(top) - 1: int(bottom or sheet.rows)]:
            found = [({"effectiveValue": one["value"]} if "value" in one else {})
                     | ({"effectiveFormat": {"numberFormat": one["format"]}} if "format" in one else {}) for one in row[number(first): number(last) + 1]]
            while found and not found[-1]:
                found.pop()
            lines.append({"values": found} if found else {})
        while lines and not lines[-1]:
            lines.pop()
        return ({"startColumn": number(first)} if number(first) else {}) | ({"rowData": lines} if lines else {})

    def change(self, seen: Seen) -> tuple:
        if self.between:
            person, self.between = self.between, None
            person(self.sheets[0])
        body, sheets = seen.json(), copy.deepcopy(self.sheets)
        assert set(body) <= {"requests", "includeSpreadsheetInResponse", "responseIncludeGridData", "responseRanges"}, body.keys()
        assert body["requests"], "Must specify at least one request."
        for one in body["requests"]:
            (what, how), = one.items()
            try:
                getattr(self, what)(sheets, how)
            except ValueError as error:
                return 400, {"error": {"code": 400, "message": f"Invalid requests: {error}", "status": "INVALID_ARGUMENT"}}
        self.sheets = sheets
        if not body.get("includeSpreadsheetInResponse"):
            return 200, {"spreadsheetId": BOOK}
        return 200, {"updatedSpreadsheet": {"sheets": [{"data": [self.data(area) for area in body["responseRanges"]]}]}}

    # Os pedidos de :batchUpdate -----------------------------------------------------------------------------------------------------
    def sheet(self, sheets, id: int) -> Sheet:
        return next(one for one in sheets if one.id == id)

    def addSheet(self, sheets, how):
        if how["properties"]["title"] in [one.title for one in sheets]:
            raise ValueError("A sheet with this name already exists.")
        sheets.append(Sheet(777, how["properties"]["title"]))

    def appendDimension(self, sheets, how):
        sheet = self.sheet(sheets, how["sheetId"])
        if how["dimension"] == "ROWS":
            sheet.rows += how["length"]
        else:
            sheet.columns += how["length"]
        sheet.fit()

    def updateDimensionProperties(self, sheets, how):
        assert how["range"]["dimension"] == "COLUMNS" and how["fields"] == "hiddenByUser" and how["properties"] == {"hiddenByUser": True}
        self.sheet(sheets, how["range"]["sheetId"]).hidden |= set(range(how["range"]["startIndex"], how["range"]["endIndex"]))

    def deleteDimension(self, sheets, how):
        sheet, place = self.sheet(sheets, how["range"]["sheetId"]), how["range"]
        assert place["dimension"] == "ROWS"
        del sheet.cells[place["startIndex"]: place["endIndex"]]
        sheet.rows = len(sheet.cells)
        if sheet.rows <= 1:
            raise ValueError("Sorry, it is not possible to delete all non-frozen rows.")

    def updateCells(self, sheets, how):
        place = how.get("range") or how["start"]
        sheet = self.sheet(sheets, place["sheetId"])
        top, left = (place["startRowIndex"], place["startColumnIndex"]) if "range" in how else (place["rowIndex"], place["columnIndex"])
        if "range" in how:
            for row in sheet.cells[top: place["endRowIndex"]]:
                for i in range(left, place["endColumnIndex"]):
                    self.put(row, i, {}, how["fields"])
        for at, row in enumerate(how["rows"], top):
            for i, one in enumerate(row["values"], left):
                if at >= sheet.rows or i >= sheet.columns:
                    raise ValueError("Attempting to write beyond the grid.")
                self.put(sheet.cells[at], i, one, how["fields"])

    def appendCells(self, sheets, how):
        sheet = self.sheet(sheets, how["sheetId"])
        at = sheet.used()
        sheet.rows = max(sheet.rows, at + len(how["rows"]))
        sheet.fit()
        for row, new in zip(sheet.cells[at:], how["rows"]):
            for i, one in enumerate(new["values"]):
                self.put(row, i, one, how["fields"])

    def put(self, row, i, one, fields):
        """Só o que está em `fields` muda, e o que está em `fields` mas não veio é apagado."""
        assert set(one) <= {"userEnteredValue", "userEnteredFormat"}, one
        new = dict(row[i])
        for field, name, value in (("userEnteredValue", "value", one.get("userEnteredValue")),
                                   ("userEnteredFormat.numberFormat", "format", one.get("userEnteredFormat", {}).get("numberFormat"))):
            if field in fields.split(","):
                new.pop(name, None)
                if value:
                    assert name == "format" and value.get("type") or len(value) == 1, value
                    new[name] = value
        row[i] = new


class Case(LibraryCase):
    app = "google_sheets"

    def google(self, *rows, size=(1000, 26), **options) -> Google:
        self.service = Google(Sheet(0, "Leads", rows, size), **options)
        self.server = self.enterContext(FakeServer(self.service.answer))
        self.enterContext(self.at({"sheets.googleapis.com": self.server}))
        return self.service

    @property
    def tab(self) -> Sheet:
        return self.service.sheets[0]

    def module(self):
        return worker._module(str(self.folder), "connector.py")


class Read(Case):
    def ask(self, cursor=None, **config):
        return self.call("fetch", config={"sheet": ADDRESS, **config}, cursor=cursor, access={"headers": {"Authorization": "Bearer t"}})

    def names(self, got) -> list[str]:
        return [row["Name"] for row in self.good(got).raw("rows")]

    def people(self, *names):
        return [["Name", "E-mail"], *([name, f"{name.lower()}@example.com"] for name in names)]

    def test_every_cell_comes_with_the_type_the_person_sees(self):
        self.google(["Name", "Created at", "Next call", "Lasts", "Price", "Off", "Paid", "Total", "Total", "Qty. [box]", None, "Bad"],
                    ["Ana", cell(46379.5, MOMENT), cell(46380, DATE), cell(0.0625, {"type": "TIME"}), cell(1249.9, {"type": "CURRENCY"}),
                     cell(0.125, {"type": "PERCENT"}), True, 3, 2.5, "a", "loose", cell({"errorValue": {"type": "REF"}})])
        got = self.good(self.ask())
        self.assertEqual(got.raw("rows"), [{
            "Name": "Ana", "Created at": "2026-12-23T15:00:00Z", "Next call": "2026-12-24", "Lasts": "01:30:00", "Price": "1249.9", "Off": "12.5%",
            "Paid": True, "Total": 3, "Total 2": "2.5", "Qty. [box]": "a", "Column K": "loose", "_row": 2, "_reading": 1}])
        self.assertEqual(got.log, ["1 cells show an error and were left out: L2."])
        self.assertEqual(self.server.seen[0].headers["authorization"], "Bearer t")

    def test_the_time_zone_of_the_spreadsheet_counts(self):
        """46203,5 é meio-dia de 30 de junho: em Lisboa, no verão, 11h em UTC."""
        self.google(["At"], [cell(46203.5, MOMENT)], [cell(46379.5, MOMENT)], [cell(46379.524259259, MOMENT)], zone="Europe/Lisbon")
        self.assertEqual([row["At"] for row in self.ask().raw("rows")], ["2026-06-30T11:00:00Z", "2026-12-23T12:00:00Z", "2026-12-23T12:34:56Z"])

    def test_only_new_and_changed_rows(self):
        self.google(*self.people("Ana", "Bia", "Caio"))
        first = self.ask()
        self.assertEqual(self.names(first), ["Ana", "Bia", "Caio"])
        again = self.ask(first.cursor)
        self.assertEqual((self.names(again), again.cursor["rows"]), ([], first.cursor["rows"]))

        self.tab.cells[2][1] = cell("bia@example.org")
        self.tab.cells[4][0] = cell("Davi")
        changed = self.ask(first.cursor)
        self.assertEqual([(row["Name"], row["E-mail"], row["_row"]) for row in self.good(changed).raw("rows")],
                         [("Bia", "bia@example.org", 3), ("Davi", None, 5)])
        self.assertEqual(self.names(self.ask(changed.cursor)), [])

    def test_moving_rows_and_columns_is_not_a_change(self):
        self.google(*self.people("Ana", "Bia", "Caio"))
        first = self.ask()
        self.tab.cells[1:4] = self.tab.cells[3:0:-1]
        self.tab.cells.insert(2, [cell("Zeca"), *({} for _ in range(25))])
        self.tab.cells = [[row[1], row[0], *row[2:]] for row in self.tab.cells]
        self.assertEqual(self.names(self.ask(first.cursor)), ["Zeca"])

    def test_a_second_equal_row_is_new_and_a_row_that_left_can_come_back(self):
        self.google(["Item"], ["Pen"], ["Cup"])
        first = self.ask()
        self.tab.cells[3][0] = cell("Pen")
        second = self.ask(first.cursor)
        self.assertEqual([row["_row"] for row in second.raw("rows")], [4])
        self.tab.cells[2][0] = {}
        third = self.good(self.ask(second.cursor))
        self.assertEqual(third.raw("rows"), [])
        self.tab.cells[2][0] = cell("Cup")
        self.assertEqual([row["Item"] for row in self.ask(third.cursor).raw("rows")], ["Cup"])

    def test_every_run_brings_the_whole_list_when_asked(self):
        """Ao vivo não: mandar tudo a cada quinze minutos não muda nada no destino."""
        self.google(*self.people("Ana", "Bia"))
        for run, second in ((7, ["Ana", "Bia"]), (None, [])):
            with self.subTest(run=run):
                config = {"sheet": ADDRESS, "every_row": True}
                first = self.call("fetch", config=config, run=run)
                self.assertEqual(self.names(first), ["Ana", "Bia"])
                self.assertEqual(self.names(self.call("fetch", config=config, run=run, cursor=first.cursor)), second)

    def test_a_tab_read_in_pieces_with_a_long_blank_in_the_middle(self):
        rows = [["N"], *([n] for n in range(1, 51)), *([None] for _ in range(700)), [51]]
        self.google(*rows, size=(1000, 2))
        with mock.patch.object(self.module(), "CELLS", 40), mock.patch.object(self.module(), "PAGE", 15):
            got = self.good(self.ask())
        self.assertEqual([row["N"] for row in got.raw("rows")], list(range(1, 52)))
        self.assertGreater(len(got.pages), 3)
        self.assertLess(len(self.server.seen), 20, "blank rows are read in larger and larger pieces")

    def test_a_reading_that_fails_halfway_sends_nothing(self):
        self.google(*([n] for n in ["N", *range(1, 61)]), size=(100, 1))
        with mock.patch.object(self.module(), "CELLS", 20), mock.patch.object(self.module(), "PAGE", 10):
            answer, asked = self.service.answer, []

            def fails(seen):
                asked.append(seen)
                return answer(seen) if len(asked) < 4 else (400, {"error": {"message": "gone"}})
            self.server.answer = fails
            got = self.ask()
        self.assertEqual((got.error["kind"], got.pages), ("stop", []))

    def test_rows_go_out_once_when_the_time_ends_between_pages(self):
        self.google(*([n] for n in ["N", *range(1, 61)]), size=(100, 1))
        for run in (None, 7):
            cursor, sent, calls = None, [], 0
            while calls == 0 or got.cursor != cursor:
                cursor, calls, answers = got.cursor if calls else None, calls + 1, iter([False, *(n > 1 for n in range(100))])
                with mock.patch.object(self.module(), "PAGE", 10), mock.patch.object(worker.Context, "hurry", lambda ctx, answers=answers: next(answers)):
                    got = self.good(self.call("fetch", config={"sheet": ADDRESS}, cursor=cursor, run=run))
                sent += [row["N"] for row in got.raw("rows")]
            self.assertEqual((sent, calls), (list(range(1, 61)), 3), run)

    def test_an_edit_undone_after_a_reading_that_died_does_not_stay(self):
        """O resumo da linha velha ainda estava no cursor, então ela não seria novidade: o destino ficaria para sempre com o valor desfeito."""
        self.google()
        for rows, most in ((3, 30_000), (60, 30_000), (60, 20)):  # o último: resumos por grupo de linhas
            self.service.sheets = [Sheet(0, "Leads", [["Sku", "Stock"], *([f"s{n}", 5] for n in range(rows))], (rows + 50, 3))]

            def change(changed, rows=rows):
                for row in self.tab.cells[2:rows + 1:2]:
                    row[1] = cell(0 if changed else 5)
                return {f"s{n}": {"Sku": f"s{n}", "Stock": 0 if changed and n % 2 else 5} for n in range(rows)}
            with self.subTest(rows, most=most), mock.patch.object(self.module(), "PAGE", 10), mock.patch.object(self.module(), "ROWS", most):
                cuts, wrong = undone(lambda cursor: self.good(self.ask(cursor)), change, "Sku")
                self.assertEqual(wrong, [])
                self.assertGreater(cuts, 3)

    def test_rows_that_move_during_the_reading_are_noticed(self):
        """Uma linha inserida no topo empurra tudo: sem conferir, a última linha de um pedaço viria duas vezes."""
        self.google(*([n] for n in ["N", *range(1, 61)]), size=(100, 1))
        answer, asked = self.service.answer, []

        def moves(seen):
            asked.append(seen)
            if len(asked) == 3:
                self.tab.cells.insert(1, [cell("new")])
            return answer(seen)
        self.server.answer = moves
        with mock.patch.object(self.module(), "CELLS", 20):
            got = self.ask()
        self.assertEqual((got.error["kind"], got.error["text"]), ("retry", "Rows moved in this tab while Racky was reading it."))

    def test_a_huge_tab_keeps_a_small_cursor_and_loses_nothing(self):
        """Acima do limite os resumos valem por grupo: um pouco volta de novo, mas nada muda sem ser visto e crescer não repete tudo."""
        chance = random.Random(7)
        self.google(["N", "V"], *([n, 0] for n in range(400)), size=(2000, 2))
        with mock.patch.object(self.module(), "ROWS", 100):
            got = self.good(self.ask())
            self.assertEqual(len(got.raw("rows")), 400)
            self.assertIn("This tab has 400 rows", got.log[0])
            for turn in range(1, 15):
                self.assertLessEqual(len(got.cursor["rows"]), 100 * 8)
                n = self.tab.used()
                changed = {chance.randrange(1, n) for _ in range(3)}
                for i in changed:
                    self.tab.cells[i][1] = cell(turn)
                self.tab.cells.insert(chance.randrange(1, n), [cell(1000 + turn), cell(0)])
                want = {(row[0]["value"]["numberValue"], turn) for row in self.tab.cells[1: self.tab.used()] if row[1] == cell(turn)}
                got = self.good(self.ask(got.cursor))
                sent = {(row["N"], row["V"]) for row in got.raw("rows")}
                self.assertLessEqual(want | {(1000 + turn, 0)}, sent)
                self.assertLess(len(sent), 150)
            size = got.cursor["size"]
            for n in range(self.tab.used(), 1200):
                self.tab.cells[n] = [cell(5000 + n), cell(0)]
            got = self.good(self.ask(got.cursor))
            self.assertGreater(got.cursor["size"], size)
            self.assertLess(len(got.raw("rows")), 850, "going to larger groups must not send the old rows again")
            self.assertEqual(self.good(self.ask(got.cursor)).raw("rows"), [])

    def test_the_tab_is_found_by_name_by_address_or_is_the_first(self):
        google = self.google(["Name"], ["first"])
        google.sheets.append(Sheet(42, "Bob's leads", [["Name"], ["second"]]))
        for config, name in (({"tab": " bob's LEADS "}, "second"), ({"sheet": ADDRESS.replace("gid=0", "gid=42")}, "second"),
                             ({"sheet": BOOK}, "first"), ({"sheet": f"https://docs.google.com/spreadsheets/u/1/d/{BOOK}/edit"}, "first")):
            with self.subTest(config):
                self.assertEqual(self.names(self.ask(**config)), [name])

    def test_what_is_wrong_is_said(self):
        google = self.google([None], ["Name"], ["Ana"])
        self.assertEqual(self.names(self.ask(header_row=2)), ["Ana"])
        for config, text in (({}, 'Row 1 of "Leads" is empty.'), ({"tab": "Old"}, 'There is no tab "Old" in this spreadsheet.'),
                             ({"sheet": ADDRESS.replace("gid=0", "gid=9")}, "There is no tab at this address."),
                             ({"sheet": "https://docs.google.com/spreadsheets/d/e/2PACX-1vQ8_abcdefghijk/pubhtml"}, "copied from the browser"),
                             ({"header_row": "first"}, '"header_row" must be the number')):
            with self.subTest(config):
                self.assertIn(text, self.ask(**config).error["text"])
        for status, details, message, kind, text in (
                (403, [], "The caller does not have permission", "stop", "Ask its owner to share it"),
                (403, [{"reason": "SERVICE_DISABLED"}], "Google Sheets API has not been used", "stop", "The Google Sheets API is off"),
                (403, [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}], "insufficient", "sign_in", "leave that box checked"),
                (401, [], "invalid authentication credentials", "sign_in", "401"), (404, [], "not found", "stop", "There is no spreadsheet"),
                (400, [], "This operation is not supported for this document", "stop", "This is an Excel file."),
                (400, [], "Unable to parse range", "stop", "Unable to parse range")):
            with self.subTest(text):
                google.refuse = status, {"error": {"code": status, "message": message, "details": details}}
                got = self.ask()
                self.assertEqual(got.error["kind"], kind)
                self.assertIn(text, got.error["text"])

    def test_the_sign_in_is_proved_with_and_without_a_spreadsheet(self):
        google = self.google(["Name"])
        self.assertEqual(self.good(self.call("test")).value, {"account": "Google Sheets"})
        self.assertEqual(self.good(self.call("test", config={"sheet": ADDRESS})).value, {"account": "Leads"})
        google.refuse = 401, {"error": {"code": 401, "message": "Request had invalid authentication credentials."}}
        self.assertEqual(self.call("test").error["kind"], "sign_in")


class Mapped(Case):
    """Ler com `config.fields`: nome, tipo, e o que acontece com a linha que não dá para ler."""

    fields = {"email": {"from": "E-mail", "type": "email", "needed": True}, "name": {"from": "Full name", "type": "name"},
              "total": {"from": "Vl. Total", "type": "money", "decimal": ","}, "called_on": {"from": "Called on", "type": "date"}}
    header = ["Full name", "E-mail", "Vl. Total", "Called on", "Private notes"]

    def ask(self, cursor=None, fields=None, key="email", run=None, **config):
        config = {"sheet": ADDRESS, "fields": fields or self.fields, "key": key, **config}
        return self.call("fetch", config=config, cursor=cursor, run=run)

    def sent(self, got) -> list[dict]:
        """As linhas com os tipos de volta, sem os controles."""
        rows = [row for page in got.pages for batch in page["tables"].values() for row in values.decode(batch)]
        return [{name: value for name, value in row.items() if not name.startswith("_")} for row in rows]

    def emails(self, got) -> list[str]:
        return [row["email"] for row in self.sent(got)]

    def test_the_mapping_gives_names_and_types(self):
        self.google(self.header, ["ANA SOUZA", " Ana@Example.com", "R$ 1.249,90", cell(46380, DATE), "vip"], ["Rui", "rui@example.com"])
        got = self.good(self.ask())
        self.assertEqual(self.sent(got), [
            {"email": "ana@example.com", "name": "Ana Souza", "total": Decimal("1249.90"), "called_on": dt.date(2026, 12, 24)},
            {"email": "rui@example.com", "name": "Rui", "total": None, "called_on": None}])
        self.assertEqual([row["_row"] for row in got.raw("rows")], [2, 3])

    def test_a_cell_that_cannot_be_read_holds_only_its_row(self):
        self.google(self.header, ["Ana", "ana@example.com", "10,00"], ["Bia", "bia@example.com", "ten"], ["Caio", "caio@example.com", "x"],
                    ["Davi", "davi@example.com", "7,50"])
        first = self.ask()
        self.assertEqual(self.emails(first), ["ana@example.com", "davi@example.com"])
        self.assertEqual(first.error["kind"], "stop")
        self.assertRegex(first.error["text"], '^Cell C3 of "Leads" could not be read: .*"ten".* This row waits until the cell is fixed. 1 other rows')
        second = self.ask(first.cursor)
        self.assertEqual((self.emails(second), second.error["text"]), ([], first.error["text"]), "it is asked again, and the good ones are not")
        self.tab.cells[2][2], self.tab.cells[3][2] = cell("10,00"), cell(None)
        third = self.good(self.ask(second.cursor))
        self.assertEqual(self.emails(third), ["bia@example.com", "caio@example.com"])
        self.assertEqual(self.emails(self.good(self.ask(third.cursor))), [])

    def test_a_row_still_being_typed_waits_without_an_alarm(self):
        self.google(self.header, ["Ana", None, "10,00"], ["Bia", "bia@example.com"])
        first = self.good(self.ask())
        self.assertEqual(self.emails(first), ["bia@example.com"])
        self.assertEqual(first.log, ["1 rows have no email yet and were left out: 2."])
        self.tab.cells[1][1] = cell("ana@example.com")
        self.assertEqual(self.emails(self.good(self.ask(first.cursor))), ["ana@example.com"])

    def test_a_needed_column_that_is_empty_holds_the_row(self):
        self.google(self.header, ["Ana", "ana@example.com"], ["Bia", "bia@example.com", 5])
        got = self.ask(fields={**self.fields, "total": {**self.fields["total"], "needed": True}})
        self.assertEqual(self.emails(got), ["bia@example.com"])
        self.assertIn('Cell C2 of "Leads" is empty or shows an error, and this column is needed.', got.error["text"])

    def test_a_formula_error_never_erases_and_an_empty_cell_does(self):
        """`#REF!` por uma hora não pode limpar a coluna no destino; a coluna fica fora da linha. Vazia de verdade, ela limpa."""
        self.google(self.header, ["Ana", "ana@example.com", cell({"errorValue": {"type": "REF"}})])
        first = self.good(self.ask())
        self.assertNotIn("total", self.sent(first)[0])
        self.assertEqual(first.log, ["1 cells show an error and were left out: C2."])
        self.tab.cells[1][2] = {}
        self.assertEqual(self.sent(self.good(self.ask(first.cursor)))[0]["total"], None)

    def test_a_title_that_is_gone_stops_before_anything_goes_out_without_it(self):
        self.google(self.header, ["Ana", "ana@example.com", 5])
        first = self.good(self.ask())
        self.tab.cells[0][:4] = [cell("FULL  NAME"), cell("é-mail"), cell("VL. TOTAL"), cell("called_on")]
        same = self.good(self.ask(first.cursor))
        self.assertEqual(self.sent(same), [], "capitals, accents and spaces do not matter, and are not news")
        self.tab.cells[0][1], self.tab.cells[1][2] = cell("Contact"), cell(6)
        gone = self.ask(same.cursor)
        self.assertEqual((gone.pages, gone.error["kind"]), ([], "stop"))
        self.assertIn('There is no column "E-mail" in "Leads" now. The columns are: FULL NAME, Contact, VL. TOTAL', gone.error["text"])
        self.tab.cells[1][2] = cell(5)
        fields = {**self.fields, "email": {**self.fields["email"], "from": "E-mail | Contact"}}
        self.assertEqual(self.sent(self.good(self.ask(same.cursor, fields))), [], "a new title for the same values is not news either")

    def test_a_second_column_with_the_same_title_stops_instead_of_guessing(self):
        fields = {"sku": {"from": "SKU", "type": "id"}, "price": {"from": "Price", "type": "money"}}
        self.google(["SKU", "Price"], ["A-1", 10])
        first = self.good(self.ask(fields=fields, key="sku"))
        for row, value in zip(self.tab.cells, ("Price", 99)):  # alguém pôs a coluna de outro fornecedor antes da nossa
            row.insert(1, cell(value))
            row.pop()
        got = self.ask(first.cursor, fields, "sku")
        self.assertEqual((got.error["kind"], self.sent(got)), ("stop", []))
        self.assertIn('two columns called "Price"', got.error["text"])
        both = {**fields, "last_price": {"from": "Price 2", "type": "money"}}  # quem pede as duas sabe que são duas
        self.assertEqual([row["last_price"] for row in self.sent(self.good(self.ask(None, both, "sku")))], [Decimal(10)])

    def test_a_merged_cell_counts_for_every_row_it_covers(self):
        self.google(["Category", "SKU", "Stock"], ["Shoes", "A-1", 1], [None, "A-2", 2], [None, "A-3", 3], ["Bags", "B-1", 4], [None, "B-2", 5], [])
        self.tab.merges = [(1, 4, 0, 1), (4, 7, 0, 1), (1, 2, 1, 2)]  # a segunda passa do fim da tabela
        fields = {"sku": {"from": "SKU", "type": "id"}, "category": {"from": "Category", "type": "text"}}
        for size in (50_000, 6):  # num pedido só, e em pedaços
            with mock.patch.object(self.module(), "CELLS", size):
                got = self.good(self.ask(None, fields, "sku"))
            self.assertEqual([(row["category"], row["sku"]) for row in self.sent(got)],
                             [("Shoes", "A-1"), ("Shoes", "A-2"), ("Shoes", "A-3"), ("Bags", "B-1"), ("Bags", "B-2")])
        self.assertEqual(len(self.good(self.ask(None, fields, None)).pages[0]["tables"]["rows"]["rows"]), 5, "the blank row stays blank")

    def test_titles_in_other_alphabets_are_not_mixed_up(self):
        self.google(["价格 USD", "成本 USD"], [5, 6])
        fields = {"price": {"from": "价格 USD", "type": "number"}}
        self.assertEqual(self.sent(self.good(self.ask(fields=fields, key=[]))), [{"price": Decimal(5)}])
        self.tab.cells[0][0] = cell("数量 USD")
        self.assertIn('There is no column "价格 USD"', self.ask(fields=fields, key=[]).error["text"])

    def test_only_what_the_pipeline_uses_is_news(self):
        self.google(self.header, ["Ana", "ana@example.com", 5], ["Bia", "bia@example.com"])
        first = self.good(self.ask())
        self.tab.cells[1][4] = cell("call her at home")
        self.assertEqual(self.sent(self.good(self.ask(first.cursor))), [])
        fields = {**self.fields, "total": {"from": "Vl. Total", "type": "text"}}
        self.assertEqual(self.sent(self.good(self.ask(first.cursor, fields))),
                         [{"email": "ana@example.com", "name": "Ana", "total": "5", "called_on": None}],
                         "another way to read a column sends again the rows that have it, and only them")

    def test_in_a_run_the_rows_that_can_be_read_go_on(self):
        """Uma corrida parada não entrega nada: por uma célula errada, as outras linhas também não chegariam ao destino."""
        self.google(self.header, ["Ana", "ana@example.com", "10,00"], ["Bia", "bia@example.com", "ten"])
        for every_row in (False, True):
            got = self.good(self.ask(run=7, every_row=every_row))
            self.assertEqual(self.emails(got), ["ana@example.com"])
            self.assertIn('Cell C3 of "Leads" could not be read', " ".join(got.log))
        self.tab.cells[1][2] = cell("x")
        self.assertIn("1 other rows have a problem too.", self.ask(run=8).error["text"], "none of them can be read")

    def test_a_reading_without_news_leaves_the_position_as_it_was(self):
        """Numa aba grande a leitura gasta o tempo todo, e o motor pergunta de novo enquanto a posição mudar: sem isto ele não pararia."""
        self.google(self.header, ["Ana", "ana@example.com", "10,00"], ["Bia", "bia@example.com", "ten"])
        first = self.ask()
        self.assertEqual(self.ask(first.cursor).cursor, first.cursor)
        self.tab.cells[1][2] = cell("11,00")
        self.assertNotEqual(self.ask(first.cursor).cursor, first.cursor)

    def test_a_value_that_goes_back_is_marked_as_news_and_a_repeated_reading_is_not(self):
        """O motor joga fora a linha idêntica a uma que já viu. A marca muda a cada leitura, e só quando a leitura terminou."""
        self.google(self.header, ["Ana", "ana@example.com", 5])
        first = self.good(self.ask())
        self.tab.cells[1][2] = cell(6)
        second = self.good(self.ask(first.cursor))
        self.tab.cells[1][2] = cell(5)
        third = self.good(self.ask(second.cursor))
        marks = [got.raw("rows")[0].pop("_reading") for got in (first, second, third)]
        self.assertEqual(first.raw("rows"), third.raw("rows"))
        self.assertEqual(len(set(marks)), 3)
        self.assertEqual(self.ask(second.cursor).raw("rows")[0]["_reading"], marks[2])

    def test_a_bad_row_in_a_huge_tab_is_asked_again(self):
        """Com grupos de linhas, o grupo de uma linha ilegível não é dado como entregue, nem quando os grupos crescem."""
        fields = {"n": {"from": "N", "type": "integer"}}
        self.google(["N"], *([n] for n in range(150)), ["seventy"], *([n] for n in range(150, 300)), size=(400, 1))
        with mock.patch.object(self.module(), "ROWS", 40):
            first = self.ask(fields=fields, key="n")
            self.assertGreater(first.cursor["size"], 1)
            self.assertIn("Cell A152", first.error["text"])
            self.tab.cells[151][0] = cell(70_000)
            second = self.good(self.ask(first.cursor, fields, "n"))
        self.assertIn(70_000, [row["n"] for row in self.sent(second)])
        self.assertLess(len(self.sent(second)), 100)

    def test_mistakes_in_the_mapping_are_said_before_anything_is_read(self):
        self.google(self.header)
        for fields, key, text in (
                ({"email": "E-mail"}, [], '"email" is not right in "fields". Write it like'), ({"E-mail": {"type": "email"}}, [], '"E-mail" is not right'),
                ({"_email": {"type": "email"}}, [], '"_email" is not right'), ({"total": {"type": "cash"}}, [], '"fields" is not right at total.type'),
                ({"total": {"type": "money", "day_first": True}}, [], "at total.day_first"),
                ({"email": {"type": "email"}}, "email, day", '"key" has "day", and "fields" has no such column.')):
            with self.subTest(text):
                got = self.ask(fields=fields, key=key)
                self.assertEqual(got.error["kind"], "stop")
                self.assertIn(text, got.error["text"])
        self.assertEqual(self.server.seen, [])


class Write(Case):
    columns = {"customer_id": "text", "name": "text", "order_total": "decimal", "ordered_at": "time"}

    def do(self, what, rows=None, how="merge", columns=None, key=("customer_id",), limit=50, ids=None, **config):
        table = {"name": "customers", "key": list(key) if how == "merge" else [], "how": how, "columns": columns or self.columns, "ids": ids}
        batch = {"batch": values.encode(rows)} if rows is not None else {}
        return self.call(what, config={"sheet": ADDRESS, **config}, table=table, limit=limit, **batch)

    def writes(self) -> list:
        return [seen.json()["requests"] for seen in self.server.seen if seen.method == "POST"]

    def row(self, id, v, **more):
        return {"customer_id": id, "name": f"n{id}", "order_total": Decimal("10.5"), "ordered_at": None, "_v": v, **more}

    # Preparar -------------------------------------------------------------------------------------------------------------------
    def test_the_tab_and_the_columns_are_created_once(self):
        google = self.google(["Something else"])
        for _ in range(2):
            self.good(self.do("prepare", tab="Customers"))
        self.assertEqual(google.sheets[1].show(), [["customer_id", "name", "order_total", "ordered_at", "_v"]])
        self.assertEqual(google.sheets[1].hidden, {4})
        self.assertEqual(self.tab.show(), [["Something else"]])
        self.assertEqual(len(self.writes()), 2)

    def test_new_columns_go_after_everything_in_use(self):
        """Uma coluna sem título também está em uso: escrever em cima dela apagaria a nota de alguém."""
        self.google(["Name", "Customer ID"], ["Ana", "1", None, "call her"], size=(10, 5))
        self.good(self.do("prepare"))
        self.assertEqual(self.tab.show()[0], ["Name", "Customer ID", None, None, "order_total", "ordered_at", "_v"])
        self.assertEqual((self.tab.columns, self.tab.hidden), (7, {6}))

    # Juntar por chave -----------------------------------------------------------------------------------------------------------
    def test_rows_are_updated_by_key_and_new_ones_go_to_the_end_in_one_request(self):
        at = dt.datetime(2026, 12, 23, 15, tzinfo=UTC)
        self.google(["Customer id", "Notes", "Name", "Order total", "Ordered at", "_v"],
                    ["1", "vip", "Ana", cell(5, {"type": "CURRENCY"}), cell(46000, DATE), 1], ["2", None, "Bia", 6, None, 4], ["3", "typed by hand"])
        self.good(self.do("write", [self.row("1", 2, name="Ana S", ordered_at=at), self.row("2", 3, name="old"), self.row("3", 1), self.row("4", 1, ordered_at=at)]))
        self.assertEqual(self.tab.show()[1:], [["1", "vip", "Ana S", 10.5, 46379.5, 2], ["2", None, "Bia", 6, None, 4],
                                               ["3", "typed by hand", "n3", 10.5, None, 1], ["4", None, "n4", 10.5, 46379.5, 1]])
        self.assertEqual(self.tab.cells[1][3]["format"], {"type": "CURRENCY"})
        self.assertEqual(self.tab.cells[1][4]["format"], DATE, "the format the person chose stays")
        self.assertEqual((self.tab.cells[4][3]["format"], self.tab.cells[4][4]["format"]), ({"type": "CURRENCY"}, DATE), "a new row looks like the ones above")
        self.assertEqual(len(self.writes()), 1)

    def test_writing_the_same_again_asks_for_nothing(self):
        self.google()
        rows = [self.row(str(n), 1) for n in range(5)]
        self.good(self.do("write", rows))
        before, count = self.tab.show(), len(self.writes())
        self.good(self.do("write", rows))
        self.assertEqual((self.tab.show(), len(self.writes())), (before, count))

    def test_a_date_in_a_cell_that_was_empty_is_shown_as_a_date(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], ["1", "Ana", 5, None, 1])
        self.good(self.do("write", [self.row("1", 2, ordered_at=dt.datetime(2026, 12, 23, 15, tzinfo=UTC))]))
        self.assertEqual(self.tab.cells[1][3], cell(46379.5, MOMENT))

    def test_every_type_goes_in_and_comes_back(self):
        columns = {"id": "integer", "text": "text", "big": "integer", "money": "decimal", "yes": "boolean", "day": "date", "at": "time", "raw": "json"}
        row = {"id": 1, "text": "=1+1", "big": 12345678901234567890, "money": Decimal("1249.90"), "yes": False, "day": dt.date(2026, 12, 23),
               "at": dt.datetime(2026, 7, 1, 0, 30, tzinfo=UTC), "raw": {"a": [1]}, "_v": 1}
        self.google()
        self.good(self.do("write", [row], columns=columns, key=("id",)))
        self.assertEqual(self.tab.cells[1][1], cell("=1+1"))
        self.assertEqual(self.tab.cells[1][2], cell("12345678901234567890"))
        self.assertEqual((self.tab.cells[1][5], self.tab.cells[1][6]), (cell(46379, {"type": "DATE"}), cell(46203.895833333336, MOMENT)))
        got = values.decode(self.good(self.do("read", columns=columns, key=("id",), limit=5)).value)
        self.assertEqual(got, [{**{name: value for name, value in row.items() if name != "_v"}, "big": "12345678901234567890", "raw": '{"a":[1]}'}])
        self.good(self.do("write", [{**row, "text": None, "_v": 2}], columns=columns, key=("id",)))
        self.assertEqual((self.tab.cells[1][1], self.tab.used()), ({}, 2))

    def test_a_key_with_time_and_number_is_recognized(self):
        """A planilha guarda milissegundos; a chave com microssegundos tem que achar a própria linha."""
        columns, at = {"shop": "integer", "at": "time", "n": "integer"}, dt.datetime(2026, 12, 23, 15, 1, 2, 123987, tzinfo=UTC)
        self.google()
        for v in (1, 2, 3):
            self.good(self.do("write", [{"shop": 7, "at": at, "n": v, "_v": v}], columns=columns, key=("shop", "at")))
        self.assertEqual([row[2:] for row in self.tab.show()[1:]], [[3, 3]])

    def test_a_deleted_row_leaves_the_tab(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], *([n, f"n{n}", 5, None, v] for n, v in zip("1234", (1, 1, 1, 9))))
        gone = [self.row(n, 2, _deleted=True) for n in ("1", "2", "4", "nobody")]
        self.good(self.do("write", [*gone, self.row("5", 1)]))
        self.assertEqual([row[0] for row in self.tab.show()[1:]], ["3", "4", "5"])
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.good(self.do("count")).value, 3)

    def test_a_deleted_row_is_only_emptied_where_people_have_columns(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v", "Notes"],
                    ["1", "Ana", 5, None, 1], ["2", "Bia", 6, None, 1, "call on monday"], ["3", "Caio", 7, None, 1])
        self.good(self.do("write", [self.row("1", 2, _deleted=True), self.row("2", 2, _deleted=True)]))
        self.assertEqual(self.tab.show()[1:], [[], [None, None, None, None, None, "call on monday"], ["3", "Caio", 7, None, 1]])
        self.assertEqual(self.good(self.do("count")).value, 1)

    def test_the_last_rows_of_the_grid_can_be_deleted(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], ["1", "Ana", 5, None, 1], size=(2, 5))
        self.good(self.do("write", [self.row("1", 2, _deleted=True)]))
        self.assertEqual(self.tab.show(), [["customer_id", "name", "order_total", "ordered_at", "_v"]])

    def test_a_person_sorting_the_tab_during_the_write_does_not_break_it(self):
        """As linhas trocam de lugar entre a leitura e a gravação: os valores de 2 caem em 6 e vice-versa, e quem sai seria 5 em vez de 3."""
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v", "Notes"],
                    *([str(n), f"n{n}", n, None, 5, None if n in (3, 5) else f"note {n}"] for n in range(1, 8)))
        self.service.between = lambda tab: tab.cells.__setitem__(slice(1, 8), tab.cells[7:0:-1])
        got = self.good(self.do("write", [self.row("2", 6, name="new two"), self.row("6", 6, name="new six"), self.row("3", 6, _deleted=True), self.row("9", 1)]))
        self.assertIn("Racky is putting them right", got.log[0])
        rows = {row[0]: row[1:] for row in self.tab.show()[1:] if row}
        self.assertEqual(rows, {"1": ["n1", 1, None, 5, "note 1"], "2": ["new two", 10.5, None, 6, "note 2"], "4": ["n4", 4, None, 5, "note 4"],
                                "5": ["n5", 5, None, 5], "6": ["new six", 10.5, None, 6, "note 6"], "7": ["n7", 7, None, 5, "note 7"],
                                "9": ["n9", 10.5, None, 1]})

    def test_a_blank_row_inserted_during_the_write_is_left_blank(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], *([str(n), f"n{n}", n, None, 5] for n in range(1, 4)))
        self.service.between = lambda tab: tab.cells.insert(1, [{} for _ in range(26)])
        self.good(self.do("write", [self.row("1", 6, name="new one")]))
        self.assertEqual([row[:2] for row in self.tab.show()[1:] if row], [["1", "new one"], ["2", "n2"], ["3", "n3"]])

    def test_rows_that_never_stop_moving_are_left_for_later(self):
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], *([str(n), f"n{n}", n, None, 5] for n in range(1, 4)))

        def again(tab):
            tab.cells[1:4] = [*tab.cells[2:4], tab.cells[1]]
            self.service.between = again
        self.service.between = again
        got = self.do("write", [self.row("1", 6)])
        self.assertEqual((got.error["kind"], got.error["after"], len(self.writes())), ("retry", 60, 3))

    def test_many_turns_in_a_tab_that_people_use(self):
        self.many_turns(random.Random(11), ["Notes"])
        self.assertTrue(any(row and row[0] and row[0] != "Notes" for row in self.tab.show()))

    def test_many_turns_in_a_tab_of_its_own(self):
        self.many_turns(random.Random(12), [])

    def many_turns(self, chance: random.Random, header: list):
        """Lotes repetidos e fora de ordem, e gente ordenando, inserindo linha e escrevendo ao lado, até no meio da gravação."""
        self.google(header, size=(60, 8))
        truth, last = {}, []

        def sort(tab):
            tab.cells[1: tab.used()] = chance.sample(tab.cells[1: tab.used()], tab.used() - 1)

        def insert(tab):
            tab.rows += 1
            tab.cells.insert(chance.randrange(1, tab.used() + 1), [{} for _ in range(tab.columns)])
        for turn in range(40):
            batch = []
            for key in chance.sample("abcdefghij", 3):
                version, gone = truth.get(key, (0, None))[0] + 1, chance.random() < 0.2
                truth[key] = version, None if gone else f"{key}{turn}"
                batch.append(self.row(key, version, name=f"{key}{turn}", _deleted=gone))
            self.service.between = chance.choice([None, sort, insert]) if turn else None
            self.good(self.do("write", [*last, *batch] if chance.random() < 0.3 else batch))
            self.service.between, last = None, batch
            if chance.random() < 0.3:
                self.good(self.do("write", batch))
            self.check(truth, len(header))
            for row in self.tab.cells[1: self.tab.used()] if header else ():
                if chance.random() < 0.1 and "value" in row[1] and "value" not in row[0]:
                    row[0] = cell(f"about {row[1]['value']['stringValue']}")

    def check(self, truth: dict, first: int):
        rows = [[*row, *[None] * 7] for row in self.tab.show()[1:]]
        self.assertEqual({row[first]: (row[first + 4], row[first + 1]) for row in rows if row[first]}, {key: one for key, one in truth.items() if one[1]})
        self.assertEqual(sum(1 for row in rows if row[first + 1]), sum(1 for one in truth.values() if one[1]), "no row twice, none without its key")
        if first:
            self.assertTrue(all(row[0] in (None, f"about {row[1]}") for row in rows if row[1]), "a note stays next to its row")

    def test_a_failure_is_never_repeated_blindly(self):
        """Um 503 pode chegar depois de o pedido ter valido. Mandar de novo "apague a linha 2" apagaria outra."""
        self.google(["customer_id", "name", "order_total", "ordered_at", "_v"], ["1", "Ana", 5, None, 1], ["2", "Bia", 5, None, 1])
        answer = self.service.answer

        def lost(seen):
            found = answer(seen)
            return found if seen.method == "GET" else (503, {"error": {"code": 503, "message": "The service is currently unavailable."}})
        self.server.answer = lost
        self.assertEqual(self.do("write", [self.row("1", 2, _deleted=True)]).error["kind"], "retry")
        self.assertEqual(len(self.writes()), 1)
        self.server.answer = answer
        self.good(self.do("write", [self.row("1", 2, _deleted=True)]))
        self.assertEqual([row[0] for row in self.tab.show()], ["customer_id", "2"])

    def test_a_column_someone_deleted_comes_back(self):
        self.google()
        self.good(self.do("write", [self.row("1", 1)]))
        self.tab.cells = [[*row[:2], *row[3:], {}] for row in self.tab.cells]
        self.good(self.do("write", [self.row("1", 2)]))
        self.assertEqual(self.tab.show(), [["customer_id", "name", "ordered_at", "_v", "order_total"], ["1", "n1", None, 2, 10.5]])

    def test_a_long_text_is_cut_and_a_row_without_key_is_refused(self):
        self.google()
        got = self.good(self.do("write", [self.row("1", 1, name="x" * 50_001)]))
        self.assertIn('"name" has more than 50,000 characters', got.log[0])
        self.assertEqual(len(self.tab.show()[1][1]), 50_000)
        self.assertIn('A row has no "customer_id"', self.do("write", [self.row(None, 1)]).error["text"])

    # Só acrescentar, e trocar tudo ------------------------------------------------------------------------------------------------
    def test_adding_never_repeats_a_batch(self):
        self.google(["name", "Seen by"], ["typed by hand"])
        columns = {"name": "text", "n": "integer"}
        first = [{"name": "Ana", "n": 1, "_v": 1}, {"name": "Ana", "n": 1, "_v": 1}]
        self.good(self.do("write", first, how="append", columns=columns, ids=["a", "b"]))
        self.good(self.do("write", [*first, {"name": "Bia", "n": 2, "_v": 2}], how="append", columns=columns, ids=["a", "b", "c"]))
        again = [{**row, "_v": 9} for row in first]  # a corrida refeita: outra versão, os mesmos ids
        self.good(self.do("write", again, how="append", columns=columns, ids=["a", "b"]))
        self.assertEqual([(row + [None] * 4)[:3] for row in self.tab.show()[1:]],
                         [["typed by hand", None, None], ["Ana", None, 1], ["Ana", None, 1], ["Bia", None, 2]])
        self.assertEqual(self.tab.hidden, {3, 4})

    def test_a_run_takes_the_place_of_the_last_one(self):
        """A fórmula ao lado fala com as linhas 2 em diante: as novas têm que cair nas mesmas linhas."""
        self.google(["name", "Double", "n"], *([None, n] for n in range(1, 13)), size=(14, 3))
        columns = {"name": "text", "n": "integer"}

        def run(v, names):
            self.good(self.do("write", [{"name": name, "n": v, "_v": v} for name in names], how="replace", columns=columns, ids=list(names)))
            return [row[0] for row in self.tab.show()[1:] if row and row[0]]
        self.assertEqual(run(1, "abcde"), list("abcde"))
        self.assertEqual(run(1, "abcde"), list("abcde"))
        self.assertEqual(run(1, "fg"), list("abcdefg"), "another piece of the same run")
        self.assertEqual(run(1, "abcde"), list("abcdefg"), "a piece that came again")
        self.assertEqual(run(2, "xy"), list("xy"))
        self.assertEqual(run(9, "xzy"), list("xzy"), "the same run made again with one more row")
        with mock.patch.object(self.module(), "CELLS", 8):  # duas linhas por pedido
            self.assertEqual(run(10, "abcxy"), list("abcxy"))
        self.assertEqual(run(3, "abcdefghijklmnopqrst"), list("abcdefghijklmnopqrst"), "longer than the grid")
        self.assertEqual([row[1] for row in self.tab.show()[1:13]], list(range(1, 13)))
        self.assertEqual(run(4, ""), [])

    def test_reading_shows_the_last_rows_of_ours(self):
        self.google()
        self.good(self.do("write", [self.row(str(n), 1) for n in range(1, 6)]))
        self.tab.cells[7][8] = cell("a note far below")
        got = self.good(self.do("read", limit=2)).value
        self.assertEqual([row["customer_id"] for row in got["rows"]], ["5", "4"])
        self.assertEqual(self.good(self.do("count")).value, 5)
        self.assertEqual((self.good(self.do("read", limit=2, tab="Later")).value, self.do("count", tab="Later").value), ({"types": {}, "rows": []}, 0))


if __name__ == "__main__":
    unittest.main()
