"""A limpeza com o que chega de verdade: valores sujos conhecidos, e propriedades com milhares de valores sorteados (a semente é fixa).

Os nomes, telefones e documentos daqui são inventados.
"""

from __future__ import annotations

import datetime as dt
import random
import unittest
import zoneinfo
from decimal import Decimal
from typing import Any

from racky import clean, values

BR, SP = {"country": "BR"}, {"zone": "America/Sao_Paulo"}
UTC = dt.timezone.utc


class Case(unittest.TestCase):
    def reads(self, type: str, cases: dict[Any, Any], **options: Any) -> None:
        for raw, expected in cases.items():
            with self.subTest(type=type, raw=raw, **options):
                self.assertEqual(clean.value(type, raw, **options), expected)

    def refuses(self, type: str, *raws: Any, **options: Any) -> None:
        """Não dá para ler, e não é dúvida: nenhuma opção resolveria."""
        for raw in raws:
            with self.subTest(type=type, raw=raw, **options), self.assertRaises(clean.Unreadable) as caught:
                clean.value(type, raw, **options)
            self.assertNotIsInstance(caught.exception, clean.Unclear, raw)

    def doubts(self, type: str, option: str, *raws: Any, **options: Any) -> None:
        """Tem duas leituras, e a mensagem diz a opção que resolve."""
        for raw in raws:
            with self.subTest(type=type, raw=raw, **options), self.assertRaises(clean.Unclear) as caught:
                clean.value(type, raw, **options)
            self.assertIn(f'"{option}"', str(caught.exception))


class AnyTypeTests(Case):
    def test_empty_is_none_and_not_an_error(self) -> None:
        for type in clean.TYPES:
            for raw in (None, "", "  ", "\xa0", "\u200b", "-", "--", "—", "N/A", "n/a", "#N/A", "null", "NULL", "NaN", "(null)", "\\N"):
                with self.subTest(type=type, raw=raw):
                    self.assertIsNone(clean.value(type, raw))

    def test_none_and_na_can_be_words(self) -> None:
        for type in ("text", "name", "id"):
            self.assertEqual(clean.value(type, "None"), "None")
        self.assertEqual((clean.text("NA"), clean.id("NA"), clean.country("NA")), ("NA", "NA", "NA"))
        self.assertIsNone(clean.money("None"))

    def test_every_type_gives_the_column_it_promises(self) -> None:
        good = {"id": 5821, "text": "a", "name": "ana", "email": "a@example.com", "phone": "+5511987654321", "money": "10,50",
                "number": 1.5, "integer": "7", "percent": "3%", "boolean": "sim", "date": "2026-12-23", "time": 1798038271,
                "url": "example.com", "country": "Brasil", "currency": "R$", "document": "111.444.777-35", "json": '{"a": [1]}'}
        self.assertEqual(set(good), set(clean.TYPES))
        for type, raw in good.items():
            with self.subTest(type=type):
                found = clean.value(type, raw)
                self.assertIn(clean.TYPES[type].column, values.TYPES)
                self.assertEqual(values.type_of(found), clean.TYPES[type].column)
                again = {"fraction": False} if type == "percent" else {}
                self.assertEqual(clean.value(type, found, **again), found, "clean is still clean")
                self.assertEqual(values.decode(values.encode([{"a": found}])), [{"a": found}])

    def test_a_single_value_is_not_an_object(self) -> None:
        for type in set(clean.TYPES) - {"json"}:
            self.refuses(type, {"a": 1}, b"bytes")
            if type != "text":
                self.refuses(type, ["a"])

    def test_a_bad_option_is_an_error_even_with_an_empty_value(self) -> None:
        for type, option, bad in (("money", "decimal", ";"), ("money", "decimal", [","]), ("money", "unit", "dollars"),
                                  ("number", "unit", 5), ("percent", "fraction", "yes"), ("date", "day_first", "no"),
                                  ("date", "excel", None), ("time", "zone", "Sao Paulo"), ("time", "zone", ""), ("time", "zone", 3),
                                  ("phone", "country", "ZZ"), ("phone", "international", "x"), ("currency", "country", "")):
            with self.subTest(type=type, option=option, bad=bad), self.assertRaisesRegex(ValueError, f'^"{option}" must be ') as caught:
                clean.value(type, None, **{option: bad})
            self.assertNotIsInstance(caught.exception, clean.Unreadable)
        with self.assertRaisesRegex(ValueError, '^"unit" must be "cents" or "micros", not "dollars".$'):
            clean.money(5, unit="dollars")
        with self.assertRaisesRegex(ValueError, '^"mony" is not a type. Types: id, text, '):
            clean.value("mony", "1")

    def test_a_long_value_is_cut_in_the_message_and_never_grows_in_memory(self) -> None:
        self.assertEqual(clean.id("a" * 400), "a" * 400)
        with self.assertRaises(clean.Unreadable) as caught:
            clean.id("a" * 401)
        self.assertEqual(str(caught.exception), f'"{"a" * 57}..." is too long.')
        for type in clean.TYPES:  # doze letras de JSON que por extenso ocupam um giga
            self.refuses(type, Decimal("1E+999999999"), Decimal("-1E-999999999"))

    def test_junk_never_breaks_and_never_becomes_another_kind_of_value(self) -> None:
        dice = random.Random(1)
        letters = "0123456789" * 4 + ".,.,--+() /:%'$€R¥xXeEhTZapmAPM\"@#&\n\t\xa0\u200b½²٣५１ãÇıİß漢👩\u200d\ud83d\0<>[]{}|\\"
        words = ("R$", "US$", "dez", "Dec", "2026", "23", "12", "BRL", "GMT", "-03:00", "am", "PM", "+55", "11", "ramal", "de", "00",
                 "1.234", "http://", "null")
        options = {"phone": BR, "time": SP, "date": {"day_first": True}}
        for _ in range(12_000):
            raw = "".join(dice.choice(words) if dice.random() < 0.3 else dice.choice(letters) for _ in range(dice.randint(1, 14)))
            type = dice.choice(list(clean.TYPES))
            for given in ({}, options.get(type, {})):
                try:
                    found = clean.value(type, raw, **given)
                except clean.Unreadable as error:
                    self.assertRegex(str(error), r"^\S.*[.]$")
                    self.assertLess(len(str(error)), 400)
                else:
                    self.assertIn(values.type_of(found), (None, clean.TYPES[type].column), (type, raw))
                    values.dumps(values.plain(found)).encode()  # o que saiu daqui sempre pode ser gravado


class TextTests(Case):
    def test_text(self) -> None:
        self.reads("text", {"  São Paulo ": "São Paulo", "a\xa0b": "a b", "a\r\nb": "a\nb", "a\u200bb\0c": "abc", "Sa\u0303o": "São",
                            True: "true", 1.5: "1.5", 5821: "5821", "👩\u200d💻 ok": "👩\u200d💻 ok", "corte \ud83d": "corte"})
        self.reads("text", {Decimal("1.50"): "1.50", Decimal("5.00"): "5", 1e22: "1" + "0" * 22, 1e-7: "0.0000001"})
        self.assertEqual(clean.text(["vip", None, " novo "]), "vip, novo")
        self.assertIsNone(clean.text([]))
        self.assertEqual(clean.text("x" * 100_000), "x" * 100_000)

    def test_text_that_went_through_a_program_that_did_not_know_utf8(self) -> None:
        self.reads("text", {
            "JoÃ£o": "João", "SÃ£o Paulo â€“ SP": "São Paulo – SP", "OPERAÃ‡ÃƒO": "OPERAÇÃO", "ANTÃ”NIO": "ANTÔNIO", "CAFÃ‰": "CAFÉ",
            "ESPAÃ‘A": "ESPAÑA", "CÃ‚MARA": "CÂMARA", "AVIÃ•ES": "AVIÕES", "CITTÃ€": "CITTÀ", "Ã\x81GUA": "ÁGUA",
            "Ã–STERREICH": "ÖSTERREICH", "10Ã—15 cm": "10×15 cm",
            "vou Ã\xa0 praia": "vou à praia", "isto Ã© bom": "isto é bom", "â€œoiâ€\x9d": "“oi”",
            "MÃ¼ller": "Müller", "Å\x81Ã³dÅº": "Łódź", "ÐŸÑ€Ð¸Ð²ÐµÑ‚": "Привет", "ðŸ˜€ ok": "😀 ok", "1Âº lugar, 30Â°C": "1º lugar, 30°C",
            "JoÃƒÂ£o": "João", "Jo√£o": "João", "S√£o Paulo ‚Äì SP": "São Paulo – SP", "1¬∫": "1º", "Jo├úo": "João", "10 Ôé¼": "10 €"})
        self.assertEqual([clean.name("JOÃƒO DA SILVA"), clean.country("MÃ©xico"), clean.money("R$Â\xa01.249,90"), clean.money("â‚¬ 10,00")],
                         ["João da Silva", "MX", Decimal("1249.90"), Decimal("10.00")])
        self.assertEqual(clean.item({"a": "JoÃ£o"}, {"a": {"type": "text"}}),
                         ({"a": "João"}, [], [{"field": "a", "before": "JoÃ£o", "after": "João"}], []))

    def test_right_text_is_never_taken_for_a_garbled_one(self) -> None:
        for right in ("IRMÃ”", "“IRMÔ", "AMANHÃ…", "AMANHÃ…TALVEZ", "MANHÃ–TARDE", "MAMÃ®", "MAMÃ\xa0LINDA", "«Voilà»", "CAFÉ»", "Ångström",
                      "naïve", "PÅ…", "Å… JEG", "HYVÄ’", "SMÅ™", "HOTĂRÎ”", "AZÎ’DEN", "HAKKÂ»", "5Å–10", "Ñ”", "ÞAÐ…", "√", "√2 ¬ p",
                      "├── src", "‚Äpfel‘", "PÔR", "São Paulo, antes SÃ£o Paulo"):
            with self.subTest(right=right):
                self.assertEqual(clean.text(right), right.replace("\xa0", " "))

    def test_any_accented_text_garbled_once_or_twice_comes_back(self) -> None:
        dice = random.Random(10)
        words = ("São João Ação Ônibus Índio Às você café Müller Łódź año Peña œuvre garçon Übung smörgås Привет Αθήνα 東京 日本 €5 “oi” "
                 "1º").split()
        for _ in range(1_500):
            text = " ".join(dice.choices(words, k=dice.randint(1, 6)))
            codec, garbled = dice.choice(("cp1252", "latin-1", "mac_roman", "cp850")), text
            for _ in range(dice.randint(1, 2)):
                garbled = "".join(bytes([n]).decode(codec, "ignore") or chr(n) for n in garbled.encode())
            with self.subTest(codec=codec, garbled=garbled):
                self.assertEqual(clean.text(garbled), text)

    def test_a_piece_of_a_web_page(self) -> None:
        self.reads("name", {"TOM &amp; JERRY": "Tom & Jerry", "maria&nbsp;silva": "Maria Silva", "Jo&#227;o": "João", "Jo&#xE3;o": "João",
                            "R&Dept; X": "R&Dept; X", "A&copying; B": "A&copying; B"})
        self.assertEqual(clean.money("R$&nbsp;1.249,90"), Decimal("1249.90"))
        self.assertEqual(clean.email("Ana &lt;ana@example.com&gt;"), "ana@example.com")
        self.assertEqual(clean.url("example.com/?a=1&amp;copy=2"), "https://example.com/?a=1&copy=2")
        self.assertEqual(clean.url("example.com/?a=1&copy=2"), "https://example.com/?a=1&copy=2")
        self.assertEqual(clean.text("<b>1 &lt; 2</b>"), "<b>1 &lt; 2</b>", "free text can be a real web page")

    def test_id_stays_text(self) -> None:
        self.reads("id", {"00123": "00123", 5821: "5821", " A-1 ": "A-1", "12.0": "12.0", 7891234567890123456: "7891234567890123456",
                          "gid://shopify/Order/5821": "gid://shopify/Order/5821"})
        self.reads("id", {5821.0: "5821", 999999999999999.0: "999999999999999", Decimal("5821.0"): "5821"})
        self.refuses("id", True, 5821.5, 1e17, 1e15, 1234567890123450.0, "7,89123E+12", "7.89E+12", "x" * 401)
        with self.assertRaisesRegex(clean.Unreadable, "was rounded on the way and lost digits"):
            clean.id("7,89123E+12")

    def test_name_only_fixes_capitals_of_a_shout_or_a_whisper(self) -> None:
        self.reads("name", {
            "MARIA DA SILVA": "Maria da Silva", "maria  da   silva ": "Maria da Silva", "JOÃO D'ÁVILA": "João D'Ávila",
            "joão d’ávila": "João D’Ávila", "O'BRIEN": "O'Brien", "MCDONALD": "McDonald", "MACEDO": "Macedo",
            "JEAN-LUC PICARD": "Jean-Luc Picard", "JOHN SMITH III": "John Smith III", "JOSÉ DAS NEVES JR.": "José das Neves Jr.",
            "DE SOUZA E SILVA": "De Souza e Silva", "BMW BRASIL": "BMW Brasil", "JBS S.A.": "JBS S.A.", "МИХАИЛ ИВАНОВ": "Михаил Иванов",
            "LI BIN": "Li Bin", "NGUYEN VI ANH": "Nguyen Vi Anh", "XI": "Xi", "JOSE SILVA JR": "Jose Silva Jr", "bmw": "Bmw",
            "İSTANBUL ALİ": "Istanbul Ali", "王伟": "王伟", "SILVA, ANA (MÃE)": "Silva, Ana (Mãe)", "Maria DA Silva": "Maria DA Silva",
            "Ludwig van Beethoven": "Ludwig van Beethoven", "iFood": "iFood", "Ronald McDonald": "Ronald McDonald"})

    def test_email(self) -> None:
        self.reads("email", {
            " ANA@Example.com ": "ana@example.com", "Ana Souza <ana@example.com>": "ana@example.com",
            '"Souza, Ana" <Ana@example.com>': "ana@example.com", "mailto:ana@example.com": "ana@example.com",
            "ana@example.com;": "ana@example.com", "o'brien+tag@sub.example.co.uk": "o'brien+tag@sub.example.co.uk",
            "\u200bana@example.com": "ana@example.com", "contato@açaí.com.br": "contato@açaí.com.br", "_a@b.co": "_a@b.co",
            "a_@b.co": "a_@b.co", "o’brien@example.com": "o'brien@example.com", "ａｎａ＠ｅｘａｍｐｌｅ．ｃｏｍ": "ana@example.com",
            "a@" + "b" * 59 + ".example" * 23 + ".info.com": "a@" + "b" * 59 + ".example" * 23 + ".info.com"})  # as 254 letras do padrão
        self.refuses("email", "ana", "ana@example", "ana@@example.com", "ana@example.com; rui@example.com",
                     "ana@example.com rui@example.com", "ana..b@example.com", ".ana@example.com", "ana.@example.com", "ana@exa mple.com",
                     "ana@-example.com", "ana@example-.com", "ana@example.c", "ana@example.123", "@example.com", "x" * 65 + "@example.com",
                     "ana@" + "x" * 64 + ".com", 5, "ana @example.com", "joão@example.com",
                     "a@" + "b" * 60 + ".example" * 23 + ".info.com")
        with self.assertRaisesRegex(clean.Unreadable, "has more than one e-mail"):
            clean.email("ana@example.com, rui@example.com")

    def test_url(self) -> None:
        self.reads("url", {
            "example.com": "https://example.com", "HTTP://Example.COM/Path?Q=1": "http://example.com/Path?Q=1",
            "//cdn.example.com/x.png": "https://cdn.example.com/x.png", "https://example.com:443/a": "https://example.com/a",
            "http://example.com:80/a": "http://example.com/a", "https://example.com:80/a": "https://example.com:80/a",
            "http://example.com:443": "http://example.com:443", "http://example.com:8080/a b": "http://example.com:8080/a%20b",
            "example.com/" + "a" * 4_000: "https://example.com/" + "a" * 4_000,
            "www.exemplo.com.br/ação#topo": "https://www.exemplo.com.br/ação#topo", "https://example.com.": "https://example.com"})
        self.refuses("url", "exemplo", "ftp://example.com", "javascript:alert(1)", "https://", "ana@example.com", "http://localhost:3000",
                     "https://example.com:x/", "https://a.com, https://b.com", "http://[::1]/", "example.com/" + "a" * 5_000)

    def test_a_web_address_with_a_secret_does_not_reach_the_message(self) -> None:
        for raw in ("https://ana:s3cret@example.com/x", "https://exa mple.com/?key=s3cret", "https://exa mple.com/#access_token=s3cret"):
            with self.subTest(raw=raw), self.assertRaises(clean.Unreadable) as caught:
                clean.url(raw)
            self.assertNotIn("s3cret", str(caught.exception))


class NumberTests(Case):
    def test_money_in_every_style(self) -> None:
        for raw, expected in {
            "R$ 1.249,90": "1249.90", "R$1.249,90": "1249.90", "1,249.90 USD": "1249.90", "US$ 1,249.90": "1249.90",
            "US $1,249.90": "1249.90", "$10.00 USD": "10.00", "1.249,90 €": "1249.90", "€1.249,9": "1249.90", "EUR 1 249,90": "1249.90",
            "1\u202f249,90\xa0€": "1249.90", "CHF 1’249.90": "1249.90", "£.50": "0.50", "₹1,23,456.78": "123456.78", "Rs.500": "500.00",
            "S/.500": "500.00", "S/. 10,50": "10.50", "5,-": "5.00", "CHF 5.-": "5.00", "¥12.345.678": "12345678.00", "1249": "1249.00",
            "12,5": "12.50", "0.123": "0.123", "0,005": "0.005", "1.234.567": "1234567.00", "1,234,567": "1234567.00", "1.2345": "1.2345",
            "(1.249,90)": "-1249.90", "(R$ 1.249,90)": "-1249.90", "R$ (1.249,90)": "-1249.90", "1249,90-": "-1249.90", "R$ -5,00": "-5.00",
            "-R$ 5,00": "-5.00", "− 5,00": "-5.00", "+5,00": "5.00", "R$ 9,90/kg": "9.90", "R$ 49,90 por mês": "49.90",
            "US$ 5.00 each": "5.00", "R$ -": "0.00", "R$ 0,00": "0.00", "1.5E+03": "1500.00", "１２,５０": "12.50",
            "￥１，２３４．５０": "1234.50", "Ｒ＄ １０": "10.00", "٣٬٤٥٦٫٧٨": "3456.78", "1.234E+5": "123400.00",
            "9" * 38: "9" * 38 + ".00",
        }.items():
            with self.subTest(raw=raw):
                self.assertEqual(str(clean.money(raw)), expected)

    def test_a_number_that_is_already_a_number_has_no_doubt(self) -> None:
        self.reads("money", {249.9: Decimal("249.90"), 1.234: Decimal("1.234"), 1234: Decimal(1234), 0.1 + 0.2: Decimal("0.30"),
                             Decimal("1.234"): Decimal("1.234")})
        self.reads("number", {0.12345678901234568: Decimal("0.12345678901234568"), 249.90000000000003: Decimal("249.9"),
                              1e-10: Decimal("1e-10"), 1e22: Decimal(10 ** 22)})
        self.assertIsNone(clean.number(float("nan")))

    def test_the_noise_of_a_sum_does_not_reach_the_table(self) -> None:
        self.reads("number", {100000.10 - 99999.95: Decimal("0.15"), 73670564724.12 + 60986504.37: Decimal("73731551228.49")})
        self.reads("number", {rate: Decimal(repr(rate)) for rate in (1.0000001234567891, 0.9999991234567891, 1 / 3, 1.23456789012345e-12)})
        self.reads("money", {0.1 + 0.2 - 0.3: Decimal(0), 1e-10: Decimal("1e-10"), 1 / 7e6: Decimal(repr(1 / 7e6))})
        dice, dirty = random.Random(9), 0
        for _ in range(5_000):
            cents = [dice.randint(-10 ** 9, 10 ** 9) // 10 ** dice.randint(0, 7) for _ in range(dice.randint(2, 6))]
            found, expected = clean.number(sum(one / 100 for one in cents)), Decimal(sum(cents)) / 100
            dirty += found != expected
            self.assertLess(abs(found - expected), Decimal("1e-7"))
        self.assertLess(dirty, 15)  # sobra um em mil: o ruído que por acaso coube nos 15 algarismos de um número digitado

    def test_a_typed_number_is_never_taken_for_noise(self) -> None:
        dice = random.Random(10)
        for _ in range(5_000):
            size = dice.randint(1, 15)
            whole = dice.choice((dice.randint(1, 10 ** size - 1), dice.randint(1, 9) * 10 ** (size - 1) + dice.randint(0, 9)))
            typed = Decimal(whole).scaleb(-dice.randint(0, size))
            self.assertEqual(clean.number(float(typed)), typed)
            self.assertEqual(clean.integer(float(whole)), whole)
        self.assertEqual(clean.number(1000000000000001.0), 1000000000000001)

    def test_thousands_or_cents_is_never_guessed(self) -> None:
        for type in ("money", "number", "integer"):
            self.doubts(type, "decimal", "1.234", "1,234", "R$ 12.345" if type == "money" else "12.345", "-999,999", "001.234")
        self.doubts("percent", "decimal", "1.234%")
        with self.assertRaises(clean.Unclear) as caught:
            clean.money("R$ 1.234")
        self.assertEqual(str(caught.exception),
                         '"R$ 1.234" can be 1234 or 1.234. Set "decimal" to "," for the first or to "." for the second.')
        with self.assertRaises(clean.Unclear) as caught:
            clean.money("1,234")
        self.assertEqual(str(caught.exception),
                         '"1,234" can be 1234 or 1.234. Set "decimal" to "." for the first or to "," for the second.')

    def test_decimal_speaks_for_the_whole_column(self) -> None:
        self.reads("money",
                   {"1.234": Decimal(1234), "1,234": Decimal("1.234"), "12,5": Decimal("12.5"), "1.234.567,89": Decimal("1234567.89")},
                   decimal=",")
        self.reads("money", {"1.234": Decimal("1.234"), "1,234": Decimal(1234), "1249.90": Decimal("1249.9")}, decimal=".")
        self.refuses("money", "1249.90", "1,234.56", decimal=",")
        self.refuses("money", "12,5", "1.234,56", "1.234.567", decimal=".")
        with self.assertRaises(clean.Unreadable) as caught:
            clean.money("12,5", decimal=".")
        self.assertEqual(str(caught.exception),
                         '"12,5" does not fit "decimal": ".". Leave "decimal" out if the column mixes styles.')

    def test_what_is_not_an_amount(self) -> None:
        self.refuses("money", "grátis", "10x de R$ 99,90", "R$ 10 a R$ 20", "1,2345.67", "1.23.456", "12 34", "1.234.56", "5 kg", "50%",
                     "--5", "(-5)", "R$", True, "1" * 39, "1." + "1" * 38, 1e38, 1e39, float("inf"), "1e999", "1/2", "5 (five)",
                     "R$ 1.249,90 à vista", "12:30", "grátis -")
        for raw, why in {"R$ 10 a R$ 20": "has more than one number.", "grátis": "is not an amount.", "(-5)": "has two signs.",
                         "1.23.456": "is not written like a number.", "5 kg": 'has "kg", which is not a currency.'}.items():
            with self.subTest(raw=raw), self.assertRaises(clean.Unreadable) as caught:
                clean.money(raw)
            self.assertEqual(str(caught.exception), f'"{raw}" {why}')

    def test_small_units(self) -> None:
        self.assertEqual(str(clean.money(8900, unit="cents")), "89.00")
        self.assertEqual(str(clean.money("8900", unit="cents")), "89.00")
        self.assertEqual(str(clean.money(191918330, unit="micros")), "191.91833")

    def test_number_and_its_unit(self) -> None:
        self.reads("number", {"12 un.": Decimal(12), "3 peças": Decimal(3), "1e3": Decimal(1000), "48,214.5": Decimal("48214.5"),
                              "007": Decimal(7), "٣٤": Decimal(34), "1." + "1" * 37: Decimal("1." + "1" * 37)})
        self.assertEqual([str(clean.number(raw)) for raw in ("5", "5.50", 5.0, "0,0")], ["5", "5.5", "5", "0"])
        self.reads("number", {"5 kg": Decimal(5), "5,5KG": Decimal("5.5"), "5": Decimal(5)}, unit="kg")
        self.refuses("number", "300 g", "12 un.", unit="kg")
        for raw, hint in {"5 kg": 'Set "unit" to "kg" if the whole column is in it.', "10%": "Use the type percent.",
                          "R$ 5": "Use the type money.", "5 BRL": "Use the type money.",
                          "5 ft": 'Set "unit" to "ft" if the whole column is in it.',
                          "5 m²": 'Set "unit" to "m²" if the whole column is in it.'}.items():
            with self.subTest(raw=raw), self.assertRaises(clean.Unreadable) as caught:
                clean.number(raw)
            self.assertTrue(str(caught.exception).endswith(hint), caught.exception)
        with self.assertRaisesRegex(clean.Unreadable, '^"300 g" has "g". The "unit" of this column is "kg".$'):
            clean.number("300 g", unit="kg")

    def test_integer_never_rounds(self) -> None:
        self.reads("integer", {"12": 12, 12.0: 12, "12,00": 12, "1,234,567": 1234567, "-9": -9, "3 un": 3, 2 ** 63 - 1: 2 ** 63 - 1,
                               -2 ** 63: -2 ** 63})
        self.refuses("integer", 12.5, "12,5", 2 ** 63, -2 ** 63 - 1, "99999999999999999999")
        self.assertEqual(clean.integer("1e+05"), 100_000)  # como o R grava cem mil
        for raw in (1e15, -7.891234567890123e18, "7,89123E+12", "-7.89E+11"):
            with self.subTest(raw=raw), self.assertRaisesRegex(clean.Unreadable, "was rounded on the way and lost digits"):
                clean.integer(raw)

    def test_percent_is_in_points(self) -> None:
        self.reads("percent", {"12,5%": Decimal("12.5"), "12.5 %": Decimal("12.5"), "-3%": Decimal(-3), "0": Decimal(0), 0: Decimal(0),
                               "12,5 por cento": Decimal("12.5"), "12.5 percent": Decimal("12.5"), "１２％": Decimal(12)})
        self.assertEqual(str(clean.percent("50.0%")), "50")
        self.refuses("percent", "12 kg", "R$ 5", "1,5% a.m.")
        self.doubts("percent", "fraction", "12.5", 0.125, 1)
        self.reads("percent", {0.125: Decimal("12.5"), "0,125": Decimal("12.5"), "50%": Decimal(50)}, fraction=True)
        self.reads("percent", {0.125: Decimal("0.125"), 12.5: Decimal("12.5")}, fraction=False)

    def test_any_amount_in_any_style_reads_back_or_asks(self) -> None:
        dice = random.Random(2)
        styles = ((",", "."), (".", ","), (" ", ","), ("\u202f", ","), ("'", "."), ("", "."), ("", ","))
        around = ("{}", "R$ {}", "R${}", "{} €", "USD {}", "{} BRL", " {} ", "\xa0{}\xa0")
        minus = ("-{}", "({})", "{}-", "−{}")

        def write(amount: Decimal, thousands: str, point: str) -> str:
            whole, _, rest = f"{amount:,f}".partition(".")
            return whole.replace(",", thousands) + (point + rest if rest else "")

        def readings(number: str) -> set[Decimal]:
            """Os valores que alguém escreveria assim, em qualquer dos estilos."""
            digits = "".join(c for c in number if c.isdigit())
            values = [Decimal(int(digits)).scaleb(-places) for places in range(len(digits))]
            return {value for value in values if any(write(value, *style) == number for style in styles)}

        doubts = 0
        for _ in range(6_000):
            amount = Decimal(dice.randint(0, 10 ** dice.randint(1, 12))).scaleb(-dice.choice((0, 1, 2, 2, 2, 3, 3, 4)))
            thousands, point = dice.choice(styles)
            number = write(amount, thousands, point)
            negative = bool(amount) and dice.random() < 0.3
            written = dice.choice(around).format(dice.choice(minus).format(number) if negative else number)
            expected = -amount if negative else amount
            if len(readings(number)) > 1:
                doubts += 1
                self.doubts("money", "decimal", written)
                own = point if "." in f"{amount:f}" else {",": ".", ".": ","}[thousands]
                self.assertEqual(clean.money(written, decimal=own), expected, written)
            else:
                self.assertEqual(clean.money(written), expected, written)
        self.assertGreater(doubts, 200)


class DateTests(Case):
    DAY = dt.date(2026, 12, 23)

    def test_one_reading(self) -> None:
        self.reads("date", dict.fromkeys((
            "2026-12-23", "2026/12/23", "2026.12.23", "20261223", 20261223, "23/12/2026", "12/23/2026", "23.12.2026", "23-12-2026",
            "23 12 2026", "23122026", "23 de dezembro de 2026", "23 dezembro 2026", "23-dez-26", "23/dez/2026", "Dec 23, 2026",
            "December 23rd, 2026", "23 Dec 2026", "Wed, 23 Dec 2026", "quarta-feira, 23 de dezembro de 2026", "23 de diciembre de 2026",
            "2026-12-23T12:04:31-03:00", "2026-12-23 12:04", dt.date(2026, 12, 23), dt.datetime(2026, 12, 23, 12, 4), "2026-Dec-23",
            "2026 dezembro 23", "２０２６／１２／２３", "2026年12月23日", "2026년 12월 23일", "23 déc. 2026", "Mittwoch, 23. Dezember 2026",
            "mercoledì 23 dicembre 2026", "23 december 2026", "qua., 23 de dez. de 2026", "mié. 23 dic. 2026", "qua., 23/12/2026"),
            self.DAY))
        self.reads("date", dict.fromkeys(("mar. 22 déc. 2026", "mar, 22 dic 2026"), dt.date(2026, 12, 22)))  # é a terça, não março
        self.reads("date", dict.fromkeys(("mar 22 2026", "Mar 22, 2026", "22 mars 2026", "22. März 2026", "22 marzo 2026"),
                                         dt.date(2026, 3, 22)))
        self.reads("date", {"03/03/2026": dt.date(2026, 3, 3), "1º de janeiro de 2027": dt.date(2027, 1, 1),
                            "1o de janeiro de 2027": dt.date(2027, 1, 1), "1er janvier 2027": dt.date(2027, 1, 1),
                            "13/12/99": dt.date(1999, 12, 13),
                            "20/12/2012": dt.date(2012, 12, 20), "2026-1-3": dt.date(2026, 1, 3)})

    def test_day_or_month_first_is_never_guessed(self) -> None:
        self.doubts("date", "day_first", "03/04/2026", "3-4-2026", "03.04.2026", "03042026", "23/12/26", "26-12-23", "01/02/03")
        self.reads("date", {"03/04/2026": dt.date(2026, 4, 3), "23/12/26": self.DAY, "23/12/2026": self.DAY, "2026-12-23": self.DAY,
                            "15/08/40": dt.date(1940, 8, 15), "15/08/39": dt.date(2039, 8, 15)}, day_first=True)
        self.reads("date", {"03/04/2026": dt.date(2026, 3, 4), "12/23/26": self.DAY}, day_first=False)
        self.refuses("date", "12/23/2026", day_first=True)
        self.refuses("date", "23/12/2026", day_first=False)
        with self.assertRaises(clean.Unclear) as caught:
            clean.date("03/04/2026")
        self.assertEqual(str(caught.exception), '"03/04/2026" can be 2026-03-04 or 2026-04-03. Set "day_first" to true or false.')
        with self.assertRaises(clean.Unclear) as caught:  # com o ano na frente, as duas respostas de "day_first" estariam erradas
            clean.date("26/12/23")
        self.assertEqual(str(caught.exception), '"26/12/23" can be 2023-12-26 or 2026-12-23. Set "day_first" to true or false, or send the '
                                                'year with four digits.')

    def test_the_seven_languages_and_the_far_east(self) -> None:
        self.reads("date", dict.fromkeys((
            "Wed, Dec 23, 2026", "Wednesday, December 23, 2026", "qua., 23 de dez. de 2026", "quarta-feira, 23 de dezembro de 2026",
            "mié, 23 dic 2026", "miércoles, 23 de diciembre de 2026", "mer. 23 déc. 2026", "mercredi 23 décembre 2026",
            "mer 23 dic 2026", "mercoledì 23 dicembre 2026", "Mi., 23. Dez. 2026", "Mittwoch, 23. Dezember 2026", "wo 23 dec 2026",
            "woensdag 23 december 2026", "2026年12月23日水曜日", "2026年12月23日(水)", "2026年12月23日星期三",
            "2026년 12월 23일 수요일"), self.DAY))
        months = ("Jan. Feb. März Apr. Mai Juni Juli Aug. Sept. Okt. Nov. Dez.",
                  "janv. févr. mars avr. mai juin juill. août sept. oct. nov. déc.",
                  "gen feb mar apr mag giu lug ago set ott nov dic", "ene feb mar abr may jun jul ago sep oct nov dic",
                  "jan fev mar abr mai jun jul ago set out nov dez", "jan. feb. mrt. apr. mei jun. jul. aug. sep. okt. nov. dec.")
        for line in months:
            self.reads("date", {f"5 {month} 2026": dt.date(2026, at, 5) for at, month in enumerate(line.split(), 1)})
        at = dt.datetime(2026, 12, 23, 16, 4, tzinfo=UTC)
        self.reads("time", dict.fromkeys(("2026-12-23 오후 1:04", "2026/12/23 下午 01:04", "2026年12月23日 午後1:04:00",
                                            "2026年12月23日（水）13:04"), at), **SP)
        self.reads("time", {"2026/12/23 上午 09:04": at.replace(hour=12), "2026-12-23 오전 12:04": at.replace(hour=3)}, **SP)

    def test_what_is_not_a_date(self) -> None:
        self.refuses("date", "31/02/2026", "2026-13-01", "2026-02-29", "hoje", "dez/2026", "2026-12", "23/12", "Q4 2026", "2026-W52-3",
                     "1/2/3", "01/02/3", "99/99/9999", True, "23 joulukuuta 2026", "令和8年12月23日", "23/12 2026",
                     "12:04", "Mar 23 Dec 2026", "Jan 22 Dec 2026", "23/12/0026",
                     "0026-12-23", "pedido 23/12/2026", "23/12/2026 a combinar", "2026-12-23 a 2026-12-24", "20261223 20261224")
        for day_first in (None, True, False):
            with self.subTest(day_first=day_first), self.assertRaisesRegex(clean.Unreadable, " is not a day of the calendar[.]$"):
                clean.date("31/02/2026", day_first=day_first)

    def test_a_zero_date_is_empty(self) -> None:
        self.reads("date", dict.fromkeys(("0000-00-00", "0000-00-00 00:00:00", "00/00/0000", "0001-01-01", "0001-01-01T00:00:00Z",
                                          "1/1/0001 12:00:00 AM", 0, "0"), None))

    def test_spreadsheet_days_only_when_asked(self) -> None:
        self.doubts("date", "excel", 46379, "46379", "46379,5", 2026, "2026")
        self.reads("date", {46379: self.DAY, "46379": self.DAY, 46379.9: self.DAY, "46379,5": self.DAY, 1: dt.date(1900, 1, 1),
                            59: dt.date(1900, 2, 28), 60: dt.date(1900, 2, 28), 61: dt.date(1900, 3, 1), 2958465: dt.date(9999, 12, 31),
                            "23/12/2026": self.DAY}, excel=True)
        self.refuses("date", 2958466, 0.5, excel=True)
        self.doubts("time", "excel", 46379.5)
        self.reads("time", {46379.50313657407: dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC)}, excel=True, **SP)

    def test_a_moment_has_a_day_only_in_a_place(self) -> None:
        self.doubts("date", "zone", 1798038271, "1798038271")
        self.reads("date", {"2026-12-24T01:30:00Z": self.DAY, 1798077600: self.DAY, "2026-12-24": dt.date(2026, 12, 24),
                            "2026-12-24 01:30": dt.date(2026, 12, 24)}, **SP)
        self.reads("date", {"2026-12-24T01:30:00Z": dt.date(2026, 12, 24)})

    def test_time_is_always_utc(self) -> None:
        noon = dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC)
        self.reads("time", dict.fromkeys((
            "2026-12-23T12:04:31-03:00", "2026-12-23T15:04:31Z", "2026-12-23 15:04:31+00", "2026-12-23 15:04:31 UTC", "20261223T150431Z",
            "2026-12-23T20:34:31+0530", "2026-12-23 20:34:31 GMT+5:30", "Wed, 23 Dec 2026 12:04:31 -0300", "Wed, 23 Dec 2026 15:04:31 GMT",
            "Wed Dec 23 2026 12:04:31 GMT-0300 (Brasilia Standard Time)", "Wed Dec 23 12:04:31 BRT 2026",
            "2026-12-23T12:04:31-03:00[America/Sao_Paulo]", "23/Dec/2026:12:04:31 -0300", "2026-12-23 15:04:31 +0000 UTC", 1798038271,
            "1798038271", 1798038271000, 1798038271000000, 1798038271000000000, dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC)), noon))
        self.reads("time", {"2026-12-23T15:04:31.123456789Z": noon.replace(microsecond=123456),
                            1798038271.123456: noon.replace(microsecond=123456), "1798038271.000200": noon.replace(microsecond=200),
                            -315619200: dt.datetime(1960, 1, 1, tzinfo=UTC), "2026-12-24T05:04:31+14:00": noon,
                            "15:04:31 23/12/2026 UTC": noon, "15:04:31 23/12/2026 GMT": noon, "2026-12-23 10:04:31 -0500 EST": noon,
                            "Sun Dec 23 13:04:31 BRST 2018": noon.replace(year=2018)})
        nine = dt.datetime(2001, 9, 9, 1, 46, 39, tzinfo=UTC)  # antes desta hora os números têm um algarismo a menos
        self.reads("time", {999999999: nine, 999999999000: nine, 999999999000000: nine, 999999999000000000: nine})
        for raw in ("2026-12-23T12:04:31-03:00", 1798038271):
            self.assertIs(clean.time(raw).tzinfo, UTC)

    def test_a_clock_without_zone_asks_for_one(self) -> None:
        self.doubts("time", "zone", "2026-12-23 12:04", "2026-12-23", "23/12/2026 12:04", "202612231204", dt.datetime(2026, 12, 23, 12, 4))
        four_past_twelve = dt.datetime(2026, 12, 23, 15, 4, tzinfo=UTC)
        self.reads("time", dict.fromkeys((
            "2026-12-23 12:04", "2026-12-23T12:04", "23/12/2026 12:04", "23/12/2026 às 12h04", "23/12/2026 12h04min", "12:04 23/12/2026",
            "12:04 - 23/12/2026", "12/23/2026, 12:04:00\u202fPM", "Dec 23 2026 12:04PM", "202612231204", "20261223 120400",
            "2026-12-23 12:04 hs", dt.datetime(2026, 12, 23, 12, 4)), four_past_twelve), **SP)
        self.reads("time", {"2026-12-23": dt.datetime(2026, 12, 23, 3, tzinfo=UTC),
                            "23/12/2026 15h": dt.datetime(2026, 12, 23, 18, tzinfo=UTC),
                            "2026-12-23 24:00": dt.datetime(2026, 12, 24, 3, tzinfo=UTC),
                            **dict.fromkeys(("23/12/2026 12:30 AM", "23/12/2026 0:30 AM"), dt.datetime(2026, 12, 23, 3, 30, tzinfo=UTC)),
                            "23/12/2026 15:04 PM": dt.datetime(2026, 12, 23, 18, 4, tzinfo=UTC),
                            "2026-12-23T15:04:31Z": dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC)}, **SP)

    def test_zone_letters_need_the_place_they_belong_to(self) -> None:
        self.doubts("time", "zone", "2026-12-23 12:04 EST", "2026-12-23 12:04 IST")
        self.reads("time", {"2026-12-23 12:04 EST": dt.datetime(2026, 12, 23, 17, 4, tzinfo=UTC),
                            "2026-07-23 12:04 EDT": dt.datetime(2026, 7, 23, 16, 4, tzinfo=UTC)}, zone="America/New_York")
        self.refuses("time", "2026-07-23 12:04 EST", "2026-12-23 12:04 PST", zone="America/New_York")

    def test_when_the_clock_changes(self) -> None:
        place = {"zone": "America/New_York"}
        self.reads("time", {"2026-11-01 01:30": dt.datetime(2026, 11, 1, 5, 30, tzinfo=UTC),    # acontece duas vezes: vale a primeira
                            "2026-03-08 02:30": dt.datetime(2026, 3, 8, 7, 30, tzinfo=UTC)}, **place)  # não existe: 3:30

    def test_what_is_not_a_time(self) -> None:
        self.refuses("time", "2026-12-23 25:00", "2026-12-23 12:60", "2026-12-23 13:00 AM", "2026-12-23 0:30 PM", "2026-12-23 24:00 PM",
                     "2026-12-23 24:30", "2026-12-23 24:00:05", "12:04", "00:00", "2026-12-23 12:04 foo bar", "2026-12-23T12:04:31+14:30",
                     "9999-12-31T23:59:59-03:00", "2026-12-23 12:04 03:00", "99999999999", **SP)

    def test_an_hour_written_like_seconds_is_not_guessed(self) -> None:
        with self.assertRaisesRegex(clean.Unclear, 'Send it as "2026-12-23 12:00"'):
            clean.time("2026122312")

    def test_any_day_in_any_style_reads_back_or_asks(self) -> None:
        dice = random.Random(3)
        pt = "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split()
        clear = ("{:%Y-%m-%d}", "{:%Y/%m/%d}", "{:%Y%m%d}", "{:%d %b %Y}", "{0:%B} {0.day}, {0.year}", "{:%a, %d %b %Y}",
                 "{0.day} de {1} de {0.year}", "{0:%d}-{1:.3}-{0.year}")
        numeric = {True: ("{d:02}/{m:02}/{y}", "{d}/{m}/{y}", "{d:02}.{m:02}.{y}", "{d:02}-{m:02}-{y}"),
                   False: ("{m:02}/{d:02}/{y}", "{m}/{d}/{y}")}
        for _ in range(3_000):
            day = dt.date(1900, 1, 1) + dt.timedelta(days=dice.randint(0, 73_000))
            written = dice.choice(clear).format(day, pt[day.month - 1])
            self.assertEqual(clean.date(written), day, written)
            day_first = dice.random() < 0.5
            written = dice.choice(numeric[day_first]).format(d=day.day, m=day.month, y=day.year)
            self.assertEqual(clean.date(written, day_first=day_first), day, written)
            if day.day > 12 or day.day == day.month:
                self.assertEqual(clean.date(written), day, written)
            else:
                self.doubts("date", "day_first", written)

    def test_any_moment_in_any_place_reads_back(self) -> None:
        dice = random.Random(4)
        places = [zoneinfo.ZoneInfo(name) for name in ("America/Sao_Paulo", "America/New_York", "Asia/Kolkata", "Europe/Lisbon",
                                                       "Australia/Adelaide", "UTC")]
        for _ in range(2_000):
            moment = dt.datetime.fromtimestamp(dice.randint(1_000_000_000, 4_000_000_000), UTC)
            local = moment.astimezone(dice.choice(places))
            seconds = moment.timestamp()
            for raw in (local.isoformat(), f"{local:%d %b %Y %H:%M:%S %z}", f"{local:%Y-%m-%d %I:%M:%S %p} {local:%z}", seconds,
                        int(seconds * 1000)):
                self.assertEqual(clean.time(raw), moment, raw)
            if not local.replace(fold=1).utcoffset() != local.utcoffset():
                self.assertEqual(clean.time(f"{local:%d/%m/%Y %H:%M:%S}", day_first=True, zone=local.tzinfo.key), moment)


class PhoneTests(Case):
    def test_brazil(self) -> None:
        self.reads("phone", dict.fromkeys((
            "(11) 98765-4321", "11 98765 4321", "11987654321", 11987654321, "011 98765-4321", "0 15 11 98765-4321", "(0xx11) 98765-4321",
            "5511987654321", "+55 11 98765-4321", "+55 (0)11 98765-4321", "00 55 11 98765-4321", "11 8765-4321", "551187654321",
            "+55 11 8765-4321", "Cel.: (11) 98765-4321", "(11) 98765-4321 (WhatsApp)", "tel:+55-11-98765-4321;ext=12",
            "(11) 98765-4321 ramal 12", "11987654321.0", "+55 11 98765–4321"), "+5511987654321"), **BR)
        self.reads("phone", {"(11) 3333-4444": "+551133334444", "0800 123 4567": "+558001234567", "(55) 98765-4321": "+5555987654321",
                             "+1 212 555 0123": "+12125550123"}, **BR)
        self.refuses("phone", "3333-4444", "98765-4321", "(20) 98765-4321", "(11) 1234-5678", "119876543210", "(11) 98765-4321 / 3333-4444",
                     "(11) 98765-4321 Maria", "abc", 12, "5.51199E+12", **BR)
        with self.assertRaisesRegex(clean.Unreadable, "has more than one phone number"):
            clean.phone("11 3333-4444 3333-5555")
        self.refuses("phone", "123")

    def test_the_ids_of_whatsapp(self) -> None:
        for options in ({}, BR, {"country": "US"}):
            self.reads("phone", dict.fromkeys(("5511987654321@s.whatsapp.net", "5511987654321:12@s.whatsapp.net", "5511987654321@c.us",
                                               "551187654321@S.WhatsApp.net"), "+5511987654321"), **options)
            self.reads("phone", {"12125550123@s.whatsapp.net": "+12125550123"}, **options)
            self.refuses("phone", "120363041234567890@g.us", "5511987654321-1612345678@g.us", "5511987654321@example.com",
                         "11987654321:1@s.whatsapp.org", "status@broadcast", "@c.us", **options)

    def test_a_made_up_number_would_join_strangers(self) -> None:
        self.refuses("phone", "(11) 99999-9999", "11 00000-0000", "+55 11 88888-8888", "(11) 93333-3333", "(11) 3333-3333", **BR)

    def test_other_countries(self) -> None:
        for country, cases in {
            "US": {"(212) 555-0123": "+12125550123", "1-212-555-0123": "+12125550123", "212.555.0123 x45": "+12125550123",
                   "011 55 11 98765 4321": "+5511987654321"},
            "PT": {"912 345 678": "+351912345678", "21 345 67 89": "+351213456789", "351912345678": "+351912345678"},
            "ES": {"612 34 56 78": "+34612345678", "912 345 678": "+34912345678"},
            "MX": dict.fromkeys(("55 1234 5678", "044 55 1234 5678", "+52 1 55 1234 5678", "01 55 1234 5678"), "+525512345678"),
            "AR": {"011 15 5555-1234": "+5491155551234", "+54 9 11 5555-1234": "+5491155551234", "+54 11 15 5555 1234": "+5491155551234",
                   "0351 15 555-1234": "+5493515551234", "11 5555-1234": "+541155551234", "(02966) 15 42-1234": "+5492966421234"},
            "GB": {"020 7946 0958": "+442079460958", "+44 (0)20 7946 0958": "+442079460958", "07700 900123": "+447700900123"},
            "DE": {"030 123456": "+4930123456", "0151 23456789": "+4915123456789", "15123456789": "+4915123456789",
                   "+49 (0)30 123456": "+4930123456"},
            "FR": {"06 12 34 56 78": "+33612345678", "+33 (0)6 12 34 56 78": "+33612345678", "6 12 34 56 78": "+33612345678"},
            "IT": {"06 1234 5678": "+390612345678", "347 1234567": "+393471234567", "+39 06 1234 5678": "+390612345678",
                   "393471234567": "+393471234567"},
            "PE": {"987 654 321": "+51987654321", "(01) 123 4567": "+5111234567"}, "CL": {"9 1234 5678": "+56912345678"},
            "CO": {"300 123 4567": "+573001234567"}, "RU": {"8 (912) 345-67-89": "+79123456789"},
            "IN": {"98765 43210": "+919876543210", "098765 43210": "+919876543210"}, "JP": {"090-1234-5678": "+819012345678"},
            "CN": {"138 0013 8001": "+8613800138001"}, "AU": {"0412 345 678": "+61412345678"}, "GL": {"32 10 01": "+299321001"},
        }.items():
            self.reads("phone", cases, country=country)
        for country, raw in {"US": "555-0123", "PT": "12 345 678", "MX": "1234 5678", "GB": "7946 0958", "DE": "30 123456",
                             "FR": "12 34 56 78", "IT": "1234567", "AR": "5555-1234", "JP": "90-1234-5678", "AU": "9876 5432",
                             "ES": "34 56 78"}.items():
            self.refuses("phone", raw, country=country)

    def test_a_number_with_plus_is_kept_when_the_length_fits(self) -> None:
        self.reads("phone", {"+55 20 98765-4321": "+5520987654321", "+244 923 456 789": "+244923456789",
                             "+1 (212) 555-0123": "+12125550123", "(+351) 912345678": "+351912345678"})
        self.refuses("phone", "+55 11 9876", "+1 212 555", "+999 1234567", "+55 11 98765-43210", "+")

    def test_the_country_is_never_guessed(self) -> None:
        self.doubts("phone", "country", "11987654321", "(212) 555-0123", 5511987654321)
        self.reads("phone", {"5511987654321": "+5511987654321", "551187654321": "+5511987654321", "15555550123": "+15555550123",
                             "+34612345678": "+34612345678"}, international=True)
        self.refuses("phone", "11987654321", "987654321", "999123456789", international=True)
        with self.assertRaises(clean.Unclear) as caught:
            clean.phone("376312345", country="AD")  # em Andorra o número tem de 6 a 9 algarismos, e 376 também é o código dela
        self.assertEqual(str(caught.exception), '"376312345" can be +376312345 or +376376312345. '
                                                'Set "international" to true if the country code always comes first.')

    def test_any_brazilian_number_in_any_style_is_one_number(self) -> None:
        dice = random.Random(5)
        areas = [n for n in range(11, 100) if n % 10 and n not in (23, 25, 26, 29, 36, 39, 52, 56, 57, 58, 59, 72, 76, 78)]
        self.assertEqual(len(areas), 67)
        styles = ("({a}) {b}-{c}", "{a}{b}{c}", "{a} {b} {c}", "0{a} {b}-{c}", "+55{a}{b}{c}", "55{a}{b}{c}", "+55 ({a}) {b}-{c}",
                  "0055{a}{b}{c}", "0 41 {a} {b}-{c}", "+55 (0{a}) {b}.{c}")
        for _ in range(3_000):
            area, mobile = dice.choice(areas), dice.random() < 0.7
            first = dice.choice("6789") if mobile else dice.choice("2345")
            number = first + "".join(dice.choice("0123456789") for _ in range(7))
            if len(set(number)) == 1:
                continue
            expected = f"+55{area}{'9' if mobile else ''}{number}"
            for full in (number, "9" + number) if mobile else (number,):
                written = dice.choice(styles).format(a=area, b=full[:-4], c=full[-4:])
                self.assertEqual(clean.phone(written, **BR), expected, written)
            self.assertEqual(clean.phone(expected), expected)

    def test_a_clean_phone_is_still_the_same_phone(self) -> None:
        dice = random.Random(6)
        seen = 0
        for _ in range(6_000):
            raw = "+" + dice.choice("123456789") + "".join(dice.choice("0123456789") for _ in range(dice.randint(6, 14)))
            try:
                found = clean.phone(raw)
            except clean.Unreadable:
                continue
            seen += 1
            self.assertRegex(found, r"\A\+[1-9][0-9]{6,14}\Z")
            self.assertEqual(clean.phone(found), found)
        self.assertGreater(seen, 1_000)


class CodeTests(Case):
    def test_document(self) -> None:
        self.reads("document", {
            "111.444.777-35": "11144477735", "11144477735": "11144477735", 11144477735: "11144477735", "CPF: 111.444.777-35": "11144477735",
            "11.222.333/0001-81": "11222333000181", "11222333000181": "11222333000181", "CNPJ 11.222.333/0001-81": "11222333000181",
            "12.ABC.345/01DE-35": "12ABC34501DE35", "12abc34501de35": "12ABC34501DE35",   # o exemplo oficial do CNPJ com letras
            "01.234.567/0001-95": "01234567000195", 1234567000195: "01234567000195", "1234567000195": "01234567000195",
            123456000149: "00123456000149", 12345601: "00012345601", "12345601.0": "00012345601", "0ABC3450000184": "0ABC3450000184"})
        self.refuses("document", "111.444.777-36", "111.111.111-11", "00000000000", "00.000.000/0000-00", "11.222.333/0001-82",
                     "12.ABC.345/01DE-36", "12ABC34501DEA5", "123", "111.444.777", "11144477735 11144477735", "1.144.477-735", True,
                     1234552, "12.345.678-90", "ABC3450000184")  # só um número curto, e sem pontuação, perdeu zeros numa planilha

    def test_any_document_reads_and_a_wrong_digit_does_not(self) -> None:
        dice = random.Random(7)

        def digits(body: str, first: list[int]) -> str:
            """A conta como a Receita publica: os pesos escritos por extenso, da esquerda para a direita."""
            for weights in (first, [6 if len(body) > 11 else 11, *first]):
                rest = sum((ord(c) - 48) * weight for c, weight in zip(body, weights, strict=True)) % 11
                body += str(0 if rest < 2 else 11 - rest)
            return body

        for _ in range(2_000):
            cpf = digits("".join(dice.choice("0123456789") for _ in range(9)), [10, 9, 8, 7, 6, 5, 4, 3, 2])
            cnpj = digits("".join(dice.choice("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(12)),
                          [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
            for code in (cpf, cnpj):
                self.assertEqual(clean.document(code), code)
                self.refuses("document", code[:-1] + str((int(code[-1]) + dice.randint(1, 9)) % 10))
            self.assertEqual(clean.document(f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"), cpf)
            self.assertEqual(clean.document(f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}".lower()), cnpj)

    def test_boolean(self) -> None:
        self.reads("boolean", {**dict.fromkeys(("VERDADERO", "Sí", "VRAI", "oui", "WAHR", "ja", "VERO", "WAAR"), True),
                               **dict.fromkeys(("FALSO", "FAUX", "non", "FALSCH", "nein", "ONWAAR", "nee"), False)})
        self.reads("boolean", {**dict.fromkeys(("true", "Yes", "Y", "SIM", "s", "Verdadeiro", "1", "1.0", "on", True, 1.0), True),
                               **dict.fromkeys(("false", "No", "N", "NÃO", "nao", "Falso", "0", "0.0", "off", False), False)})
        self.refuses("boolean", "2", "talvez", "-1", 2, "xx")

    def test_country(self) -> None:
        self.reads("country", {"BR": "BR", "bra": "BR", "Brasil": "BR", "BRAZIL": "BR", "EUA": "US", "U.S.A.": "US",
                               "United States of America": "US", "UK": "GB", "Reino Unido": "GB", "Côte d’Ivoire": "CI", "Türkiye": "TR",
                               "São Tomé & Príncipe": "ST", "St. Lucia": "LC", "Alemanha": "DE", "Coreia do Sul": "KR", "Holanda": "NL",
                               "Países Bajos": "NL", "Vietname": "VN", "Estados Unidos da América": "US", "The Bahamas": "BS",
                               "Sao Tome e Principe": "ST", "COTE D'IVOIRE": "CI", "Turkiye": "TR", "México": "MX", "Perú": "PE"})
        self.reads("country", {code: code for code in ("ST", "LA", "DE", "DO", "NA", "NO")} | {"st": "ST", "Lao": "LA"})
        self.refuses("country", "XX", "Brazilia", "Россия", "55", "of the", "Republic", "Salvador")

    def test_a_country_in_the_order_of_a_list(self) -> None:
        """Como a ISO escreve: "Korea, Republic of". O que separa dois países parecidos nunca se perde no caminho."""
        for code, names in {
            "KR": ("Korea, Republic of", "Korea (the Republic of)", "South Korea", "Korea, South"), "WS": ("Samoa",), "GN": ("Guinea",),
            "KP": ("Korea (Democratic People's Republic of)", "Democratic People’s Republic of Korea", "Korea (North)"),
            "CG": ("Congo", "Congo, Republic of the", "Congo - Brazzaville"), "GW": ("Guinea (Bissau)", "Guinea-Bissau"),
            "CD": ("Congo, Democratic Republic of the", "Congo (Kinshasa)", "DR Congo"), "AS": ("Samoa (American)", "Samoa Americana"),
            "VI": ("Virgin Islands, U.S.", "Virgin Islands (US)"), "VG": ("Virgin Islands (British)", "Islas Vírgenes Británicas"),
            "CN": ("China", "People's Republic of China"), "TW": ("Taiwan, Province of China", "Republic of China"),
            "MF": ("Saint Martin (French part)",), "SX": ("Sint Maarten (Dutch part)", "St. Maarten"),
        }.items():
            self.reads("country", dict.fromkeys(names, code))

    def test_currency(self) -> None:
        self.reads("currency", {"brl": "BRL", "R$": "BRL", "R$ 1.249,90": "BRL", "US$": "USD", "€ 10": "EUR", "(£5)": "GBP", "zł": "PLN",
                                "$10 USD": "USD", "CAD $5": "CAD", "HRK": "HRK"})
        self.reads("currency", {"Pounds": "GBP", "libras": "GBP", "yen": "JPY", "5 ienes": "JPY", "yuan": "CNY",
                                "$US": "USD", "10 $ CA": "CAD", "JP¥500": "JPY", "₸": "KZT"})
        self.doubts("currency", "country", "$", "¥", "kr", "Rs. 500", "C$", "dólares", "10 dollars", "Pesos",
                    "Bs. 10", "FCFA")
        self.reads("currency", {"$": "MXN", "$ 10": "MXN", "US$": "USD"}, country="MX")
        self.reads("currency", {"kr": "SEK"}, country="SE")
        self.doubts("currency", "country", "$", country="FR")
        self.refuses("currency", "XYZ", "10", "reales", "USD EUR")

    def test_the_table_has_no_two_countries_with_one_name(self) -> None:
        owners: dict[str, set[str]] = {}
        for one in clean._LIST:
            self.assertRegex(one.code + " " + one.three, r"\A[A-Z]{2} [A-Z]{3}\Z")
            self.assertRegex(one.calling, r"\A[1-9][0-9]{0,2}\Z")
            least, most = clean._sizes(one)
            self.assertTrue(4 <= least <= most <= 15 - len(one.calling) + 1, one)
            for word in (one.code.lower(), one.three.lower(), *map(clean._words, one.names.split("|"))):
                self.assertTrue(word, one)
                owners.setdefault(word, set()).add(one.code)
        self.assertEqual({word: codes for word, codes in owners.items() if len(codes) > 1}, {})
        self.assertGreaterEqual(len(clean._LIST), 249)
        for symbol, codes in clean._SYMBOLS.items():
            self.assertEqual(symbol, symbol.upper().rstrip("."))
            self.assertLessEqual(set(codes.split()), clean._CURRENCIES, symbol)

    def test_json(self) -> None:
        self.assertEqual(clean.json('\ufeff{"a": [1]}\n'), {"a": [1]})
        self.assertEqual(clean.json([]), [])
        self.refuses("json", "nope", "5", '"a"', '{"a":', "[" * 100_000)


class ItemTests(Case):
    RAW = {"id": 5821, "email": "", "customer": {"email": "ANA@Example.com ", "name": "ANA SOUZA"}, "total": "R$ 1.249,90",
           "when": "23/12/2026 12:04", "note": None, "sent": "2026-12-23T12:04:31-03:00", "fee": 249.9,
           "lines": [{"sku": "A", "price": 1}, {"sku": "B"}], "delivery": "03/04/2026"}

    def test_a_raw_item_becomes_a_row(self) -> None:
        row, missing, changes, problems = clean.item(self.RAW, {
            "order_id": {"from": "id", "type": "id", "needed": True}, "email": {"from": "email | customer.email", "type": "email"},
            "name": {"from": "customer.name", "type": "name"}, "total": {"type": "money", "needed": True}, "fee": {"type": "money"},
            "ordered_at": {"from": "when", "type": "time", "day_first": True, "zone": "America/Sao_Paulo"}, "sent": {"type": "time"},
            "note": {"type": "text"}, "gone": {"type": "text"}, "phone": {"type": "phone", "needed": True},
            "source": {"type": "text", "default": "site"}, "delivery": {"type": "date"}})
        self.assertEqual(row, {
            "order_id": "5821", "email": "ana@example.com", "name": "Ana Souza", "total": Decimal("1249.90"), "fee": Decimal("249.90"),
            "ordered_at": dt.datetime(2026, 12, 23, 15, 4, tzinfo=UTC), "sent": dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC),
            "note": None, "source": "site"})
        self.assertEqual(missing, ["phone"])
        self.assertEqual(changes, [
            {"field": "email", "before": "ANA@Example.com", "after": "ana@example.com"},
            {"field": "name", "before": "ANA SOUZA", "after": "Ana Souza"},
            {"field": "total", "before": "R$ 1.249,90", "after": "1,249.90"},
            {"field": "ordered_at", "before": "23/12/2026 12:04", "after": "2026-12-23 12:04"}])
        self.assertEqual(problems, [("delivery", '"03/04/2026" can be 2026-03-04 or 2026-04-03. Set "day_first" to true or false.')])

    def test_what_did_not_come_stays_out_and_what_came_empty_erases(self) -> None:
        fields = {"a": {"type": "text"}, "b": {"type": "text"}, "c": {"from": "x.y | c", "type": "text"},
                  "d": {"type": "integer", "default": 0}, "e": {"from": "c | x.y", "type": "text"}}
        self.assertEqual(clean.item({"a": None, "c": " ", "d": "N/A"}, fields)[0], {"a": None, "c": None, "d": 0, "e": None})
        self.assertEqual(clean.item({}, fields)[0], {"d": 0})

    def test_an_unreadable_value_is_not_missing_and_not_empty(self) -> None:
        row, missing, changes, problems = clean.item({"email": "ana@"}, {"email": {"type": "email", "needed": True}})
        self.assertEqual((row, missing, changes, problems), ({}, [], [], [("email", '"ana@" is not an e-mail.')]))

    def test_changes_are_only_what_a_person_would_see(self) -> None:
        same = {"a": ("money", 249.9), "b": ("money", "249.9000"), "c": ("integer", 3.0), "d": ("time", "2026-12-23T12:04:31-03:00"),
                "e": ("text", "  x "), "f": ("date", "2026-12-23"), "g": ("boolean", True), "h": ("json", {"a": 1}),
                "i": ("text", ["a", "b"]), "j": ("id", 5), "k": ("date", "2026-12-23T00:00:00")}
        self.assertEqual(clean.item({k: raw for k, (_, raw) in same.items()}, {k: {"type": type} for k, (type, _) in same.items()})[2], [])
        self.assertEqual([(one["before"], one["after"]) for one in clean.item(
            {"a": 24990, "b": "+5511987654321 ramal 2"}, {"a": {"type": "money", "unit": "cents"}, "b": {"type": "phone"}})[2]],
            [("24990", "249.90"), ("+5511987654321 ramal 2", "+5511987654321")])
        many = {f"n{i}": {"type": "name"} for i in range(30)}
        self.assertEqual(len(clean.item(dict.fromkeys(many, "ANA"), many)[2]), 20)
        for size, cut in ((300, "x" * 116 + "..."), (120, "x" * 119)):
            [long] = clean.item({"a": "X" * size}, {"a": {"type": "name"}})[2]
            self.assertEqual((long["before"], long["after"]), (("X" + cut).upper(), "X" + cut))
        self.assertEqual(clean.item({"day": "2026-12-24T01:30:00Z"}, {"day": {"type": "date", **SP}})[2],
                         [{"field": "day", "before": "2026-12-24T01:30:00Z", "after": "2026-12-23"}], "the day is another one")

    def test_problems_are_found_when_the_connector_is_read(self) -> None:
        self.assertEqual(clean.problems({"a": {"type": "money", "decimal": ","}, "b": {"from": "x", "type": "phone", "country": "BR",
                                                                                       "needed": True, "default": "+5511987654321"}}), [])
        self.assertEqual(clean.problems({
            "a": {"type": "mony"}, "b": {"type": "money", "dayfirst": True}, "c": {"type": "time", "zone": "Sao Paulo"},
            "d": {"type": "date", "default": "03/04/2026"}, "e": {"type": "text", "trim": True}, "f": {}}), [
            ("a.type", '"mony" is not a type.', f"Types: {', '.join(clean.TYPES)}."),
            ("b.dayfirst", "is not an option of money.", "Options: decimal, unit."),
            ("c", '"zone" must be a name like "America/Sao_Paulo", not "Sao Paulo".', ""),
            ("d.default", '"03/04/2026" can be 2026-03-04 or 2026-04-03. Set "day_first" to true or false.', ""),
            ("e.trim", "is not an option of text.", "It has no options."),
            ("f.type", '"None" is not a type.', f"Types: {', '.join(clean.TYPES)}.")])

    def test_pick(self) -> None:
        raw = {**self.RAW, "Vl. Total": 5, "zero": 0, "no": False, "entry": [{"changes": [{"value": {"from": "55"}}]}],
               "groups": [{"tags": ["a", "b"]}, {"tags": ["c"]}, {}], "one": {"sku": "Z"}}
        for path, expected in {
            "customer.email": "ANA@Example.com ", "email | customer.email": "ANA@Example.com ", "lines[0].sku": "A", "lines[-1].sku": "B",
            "lines[-2].sku": "A",
            "lines[].sku": ["A", "B"], "lines[].price": [1], "groups[].tags[]": ["a", "b", "c"], "groups[].tags": [["a", "b"], ["c"]],
            "one[].sku": ["Z"], "entry.0.changes.0.value.from": "55", "Vl. Total": 5, "zero | id": 0, "no | id": False,
            "note | nope | id": 5821, "lines[9].sku": None, "lines[-3]": None, "nope": None, "note": None, "email": None, "id.x": None,
            "lines.sku": None, "customer[0]": None, "note[]": [], "[0]": None, "a..b": None, "[": None, "lines[x]": None, "lines[-]": None,
        }.items():
            with self.subTest(path=path):
                self.assertEqual(clean.pick(raw, path), expected)
        self.assertEqual([clean.pick(one, "a", 7) for one in ({}, {"a": None}, {"a": " "}, {"a": 0})], [7, 7, 7, 0])
        self.assertEqual(clean.pick([["x"]], "[0][0]"), "x")
        self.assertIs(clean.pick(raw, ""), raw)

    def test_pick_never_breaks(self) -> None:
        dice = random.Random(8)

        def thing(depth: int) -> Any:
            kind = dice.randint(0, 9 if depth else 6)
            if kind > 7:
                return {dice.choice(("a", "b", "0", "a.b", "")): thing(depth - 1) for _ in range(dice.randint(0, 3))}
            if kind == 7:
                return [thing(depth - 1) for _ in range(dice.randint(0, 3))]
            return (None, 0, 1.5, "a", "", True, "N/A")[kind]

        for _ in range(20_000):
            path = "".join(dice.choice(("a", "b", "0", ".", "[", "]", "[]", "[0]", "[-1]", "|", " ", "-",
                                        "[99999999999]")) for _ in range(dice.randint(0, 8)))
            clean.pick(thing(3), path)

    def test_latest_keeps_the_newest_of_each(self) -> None:
        rows = [{"id": 1, "at": 1}, {"id": 2, "at": 5}, {"id": 1, "at": 3, "n": "old"}, {"id": 1, "at": 3, "n": "new"},
                {"id": None, "at": 1}, {"id": None, "at": 2}, {"id": 2, "at": None}, {"id": 1, "at": 2}]
        self.assertEqual(clean.latest(rows, "id", "at"),
                         [{"id": 1, "at": 3, "n": "new"}, {"id": 2, "at": 5}, {"id": None, "at": 1}, {"id": None, "at": 2}])
        self.assertEqual(clean.latest([{"a": 1, "b": 1, "t": 1}, {"a": 1, "b": 2, "t": 1}], ["a", "b"], "t"),
                         [{"a": 1, "b": 1, "t": 1}, {"a": 1, "b": 2, "t": 1}])


class ShowTests(Case):
    def test_as_the_screens_write_it(self) -> None:
        for expected, cleaned, kind, options in (
            ("R$ 249.90", Decimal("249.9"), "money", {"currency": "BRL"}), ("R$ 1,249.90", "1249.90", "money", {"currency": "brl"}),
            ("-US$ 5.00", Decimal(-5), "money", {"currency": "USD"}), ("€ 5.00", 5, "money", {"currency": "EUR"}),
            ("JPY 500.00", 500, "money", {"currency": "JPY"}), ("1,249.90", 1249.9, "money", {}),
            ("0.0035", Decimal("0.0035"), "money", {}), ("48,214", 48214, "number", {}), ("48,214.5", Decimal("48214.50"), "number", {}),
            ("12.5%", Decimal("12.50"), "percent", {}), ("2026-12-23 12:04", "2026-12-23T15:04:31Z", "time", {"zone": "America/Sao_Paulo"}),
            ("2026-12-23 15:04", dt.datetime(2026, 12, 23, 15, 4, 31, tzinfo=UTC), "time", {}),
            ("2026-12-23", dt.date(2026, 12, 23), "date", {}), ("2026-12-23", "2026-12-23", "date", {}),
            ("2026-12-23", "2026-12-24T01:30:00Z", "date", {"zone": "America/Sao_Paulo"}), ("0.00", 0, "money", {}),
            ("2026-12-23", "2026-12-23", "date", {"zone": "America/Sao_Paulo"}), ("5", 5, "number", {"currency": "BRL"}),
            ("2026-12-23 15:04", "2026-12-23T12:04:31-03:00", "time", {}), ("2026-12-23T15:04:31Z", "2026-12-23T15:04:31Z", None, {}),
            ("2026-12-23 12:00", dt.datetime(2026, 12, 23, 12), None, {}), ("", None, "money", {}), ("yes", True, None, {}),
            ("no", False, None, {}), ("5821", 5821, None, {}), ("Ana", "Ana", None, {}), ('{"a": "ã"}', {"a": "ã"}, None, {}),
        ):
            with self.subTest(cleaned=cleaned, kind=kind, **options):
                self.assertEqual(clean.show(cleaned, kind, **options), expected)

    def test_it_never_breaks_a_screen(self) -> None:
        for cleaned in ("abc", "", "NaN", "Infinity", [], {}, b"x", Decimal("NaN"), Decimal("1e500"), float("inf"), dt.datetime.max,
                        dt.datetime.max.replace(tzinfo=UTC), dt.datetime.min, "9999-12-31T23:59:59Z", -1):
            for kind in (None, "money", "number", "percent", "date", "time"):
                with self.subTest(cleaned=cleaned, kind=kind):
                    self.assertIsInstance(clean.show(cleaned, kind, zone="Asia/Tokyo"), str)


if __name__ == "__main__":
    unittest.main()
