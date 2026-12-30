"""As regras de conferência: cada uma no limite exato, o que dizem na tela, e propriedades com valores sorteados (a semente é fixa)."""

from __future__ import annotations

import datetime as dt
import json
import random
import unittest
from decimal import Decimal
from fractions import Fraction
from typing import Any

from racky import checks, clean, values

UTC = dt.timezone.utc
NOON = dt.datetime(2026, 12, 23, 12, tzinfo=UTC).timestamp()


def rule(name: str, **parts: Any) -> dict[str, Any]:
    return {"rule": name, **parts}


class RowTests(unittest.TestCase):
    def passes(self, one: dict[str, Any], *found: Any) -> None:
        for value in found:
            with self.subTest(rule=one, value=value):
                self.assertEqual(checks.row([one], {"a": value}), [])

    def fails(self, one: dict[str, Any], reasons: dict[Any, str]) -> None:
        for value, reason in reasons.items():
            with self.subTest(rule=one, value=value):
                self.assertEqual(checks.row([one], {"a": value}), [reason])

    def test_present(self) -> None:
        self.passes(rule("present", field="a"), 0, False, "x", Decimal(0), dt.date(2026, 1, 1))
        for value in (None, "", " \n", [], {}, float("nan"), Decimal("NaN")):
            with self.subTest(value=value):
                self.assertEqual(checks.row([rule("present", field="a")], {"a": value}), ["a is empty"])
        self.assertEqual(checks.row([rule("present", field="a")], {}), ["a is empty"])

    def test_the_limit_itself(self) -> None:
        self.passes(rule("above", field="a", value=0), Decimal("0.01"), 1, 1e-9)
        self.fails(rule("above", field="a", value=0), {0: "a is 0, not above 0", Decimal("-0.5"): "a is -0.5, not above 0"})
        self.passes(rule("below", field="a", value=100), 99, Decimal("99.99"))
        self.fails(rule("below", field="a", value=100), {100: "a is 100, not below 100", 1249.9: "a is 1,249.9, not below 100"})
        self.passes(rule("between", field="a", min=1, max=5), 1, 5, Decimal("2.5"))
        self.fails(rule("between", field="a", min=1, max=5),
                   {0: "a is 0, not between 1 and 5", Decimal("5.01"): "a is 5.01, not between 1 and 5"})

    def test_a_decimal_is_compared_exactly(self) -> None:
        self.fails(rule("above", field="a", value=0.1), {Decimal("0.1"): "a is 0.1, not above 0.1"})
        self.passes(rule("one_of", field="a", values=[0.1]), Decimal("0.1"), 0.1)

    def test_dates(self) -> None:
        self.passes(rule("above", field="a", value="2026-12-22"), dt.date(2026, 12, 23), dt.datetime(2026, 12, 22, 0, 1, tzinfo=UTC),
                    dt.datetime(2026, 12, 22, 1))
        self.fails(rule("above", field="a", value="2026-12-23"), {dt.date(2026, 12, 23): "a is 2026-12-23, not above 2026-12-23"})
        self.passes(rule("below", field="a", value="2026-12-23T12:00:00-03:00"), dt.datetime(2026, 12, 23, 14, 59, tzinfo=UTC))
        self.fails(rule("above", field="a", value="2026-12-23"),
                   {5: "a is 5, not a date or a time", "2026-12-24": 'a is "2026-12-24", not a date or a time'})

    def test_a_number_in_text_is_not_a_number(self) -> None:
        self.fails(rule("above", field="a", value=0), {"12": 'a is "12", not a number', True: "a is yes, not a number"})

    def test_one_of(self) -> None:
        self.passes(rule("one_of", field="a", values=["paid", 1, True, "2026-12-23"]), "paid", 1, Decimal("1.0"), True,
                    dt.date(2026, 12, 23))
        self.fails(rule("one_of", field="a", values=["paid", 1]), {"Paid": 'a is "Paid", not one of paid, 1'})
        self.assertEqual(checks.row([rule("one_of", field="a", values=[1, 0])], {"a": True}), ["a is yes, not one of 1, 0"])
        self.fails(rule("one_of", field="a", values=list("bcdef")), {"a": 'a is "a", not one of b, c, d, e, f'})
        self.fails(rule("one_of", field="a", values=list("bcdefg")), {"a": 'a is "a", not one of b, c, d, e, f and others'})

    def test_matches_the_whole_value(self) -> None:
        self.passes(rule("matches", field="a", pattern="[A-Z]{2}[0-9]+"), "AB12")
        self.fails(rule("matches", field="a", pattern="[A-Z]{2}[0-9]+"),
                   {"AB12\n": 'a is "AB12\n", not like [A-Z]{2}[0-9]+', "xAB12": 'a is "xAB12", not like [A-Z]{2}[0-9]+'})
        self.passes(rule("matches", field="a", pattern="[0-9]{4}"), 5821)
        self.fails(rule("matches", field="a", pattern="x*"), {
            "x" * 3_000: f'a is "{"x" * 57}...", not like x*', "y" * 61: f'a is "{"y" * 57}...", not like x*',
            "y" * 60: f'a is "{"y" * 60}", not like x*'})

    def test_type(self) -> None:
        good = {"email": "ana@example.com", "phone": "+5511987654321", "money": Decimal("1.5"), "number": 3, "integer": 3,
                "percent": Decimal("12.5"), "boolean": False, "date": dt.date(2026, 1, 1), "time": dt.datetime(2026, 1, 1),
                "json": {"a": 1}, "document": "11144477735", "country": "BR", "currency": "BRL", "url": "https://example.com", "text": "x",
                "id": "1", "name": "Ana"}
        self.assertEqual(set(good), set(clean.TYPES))
        for type, value in good.items():
            self.passes(rule("type", field="a", type=type), value)
        for type, value in (("email", "ana@"), ("email", 5), ("phone", "987"), ("money", "12"), ("integer", Decimal("1.5")),
                            ("date", "2026-01-01"), ("time", dt.date(2026, 1, 1)), ("date", dt.datetime(2026, 1, 1)), ("json", "{}"),
                            ("boolean", 1), ("text", 5), ("document", "11144477736")):
            with self.subTest(type=type, value=value):
                [reason] = checks.row([rule("type", field="a", type=type)], {"a": value})
                self.assertTrue(reason.endswith(f"not valid as {type}"), reason)

    def test_an_empty_value_only_passes_when_the_rule_says_so(self) -> None:
        for one in (rule("above", field="a", value=0), rule("one_of", field="a", values=["x"]), rule("matches", field="a", pattern="x"),
                    rule("type", field="a", type="email")):
            self.assertEqual(checks.row([one], {"a": None}), ["a is empty"])
            self.assertEqual(checks.row([{**one, "or_empty": True}], {"a": None}), [])
        self.assertEqual(checks.row([rule("above", field="a", value=0, or_empty=True)], {"a": 0}), ["a is 0, not above 0"])

    def test_every_reason_is_told(self) -> None:
        self.assertEqual(checks.row([rule("above", field="a", value=5), rule("present", field="b"), rule("present", field="a")], {"a": 1}),
                         ["a is 1, not above 5", "b is empty"])

    def test_a_rule_for_all_the_rows_is_not_a_rule_for_one(self) -> None:
        for name in ("unique", "rows_within", "nope"):
            with self.assertRaisesRegex(ValueError, f'"{name}" is not a rule for one row'):
                checks.row([rule(name, field="a")], {"a": 1})


class WholeTests(unittest.TestCase):
    ROWS = ({"hotel": "Praia Norte", "day": dt.date(2026, 12, 22), "price": Decimal("412.10")},
            {"hotel": "Lagoa Inn", "day": dt.date(2026, 12, 22), "price": Decimal(0)},
            {"hotel": "Praia Norte", "day": dt.date(2026, 12, 22), "price": 3},
            {"hotel": "Praia Norte", "day": dt.date(2026, 12, 21), "price": None})

    def one(self, asked: dict[str, Any], rows: Any, last: Any = None, now: float = NOON) -> dict[str, Any]:
        [found] = checks.whole([asked], rows, last, now)
        self.assertEqual(set(found), {"title", "state", "text", "rows"})
        json.loads(values.dumps(found))
        return found

    def test_a_row_rule_over_all_the_rows(self) -> None:
        found = self.one(rule("above", field="price", value=0, title="price above zero"), self.ROWS)
        self.assertEqual(found, {"title": "price above zero", "state": "bad", "text": "2 of 4 rows: price is 0, not above 0",
                                 "rows": [self.ROWS[1], self.ROWS[3]]})
        self.assertEqual(self.one(rule("present", field="hotel"), self.ROWS),
                         {"title": "hotel is there", "state": "ok", "text": "4 rows", "rows": []})
        self.assertEqual(len(self.one(rule("present", field="x"), [{}] * 50)["rows"]), checks.SHOWN)

    def test_unique(self) -> None:
        found = self.one(rule("unique", fields=["hotel", "day"]), self.ROWS)
        self.assertEqual((found["state"], found["text"], found["rows"]),
                         ("bad", "1 of 4 rows repeated: Praia Norte, 2026-12-22", [self.ROWS[0], self.ROWS[2]]))
        self.assertEqual(self.one(rule("unique", fields=["a"]), [{"a": n} for n in (3, 1, 2, 1, 2, 2)])["text"], "3 of 6 rows repeated: 1")
        self.assertEqual(self.one(rule("unique", fields=["hotel", "day", "price"]), self.ROWS)["state"], "ok")
        self.assertEqual(self.one(rule("unique", fields=["a"]), [{"a": None}, {"a": None}, {}, {"a": ""}])["state"], "ok",
                         "empty does not repeat empty")
        self.assertEqual(self.one(rule("unique", fields=["a"]), [{"a": 1}, {"a": Decimal("1.0")}])["state"], "bad")
        self.assertEqual(self.one(rule("unique", fields=["a"]), [{"a": dt.date(2026, 12, 23)}, {"a": "2026-12-23"}])["state"], "bad")
        different = (1, True, "1", "true", {"b": 1}, '{"b":1}', [1], "[1]", dt.date(2026, 12, 23), dt.datetime(2026, 12, 23))
        self.assertEqual(self.one(rule("unique", fields=["a"]), [{"a": one} for one in different])["state"], "ok")

    def test_rows_at_least(self) -> None:
        self.assertEqual([self.one(rule("rows_at_least", value=n), self.ROWS)["state"] for n in (3, 4, 5)], ["ok", "ok", "bad"])
        self.assertEqual(self.one(rule("rows_at_least", value=1), [])["text"], "0 rows")

    def test_rows_within(self) -> None:
        asked = rule("rows_within", percent=10)
        self.assertEqual([self.one(asked, [{}] * n, {"rows": 100})["state"] for n in (89, 90, 110, 111)], ["bad", "ok", "ok", "bad"])
        self.assertEqual(self.one(asked, [{}] * 1291, {"rows": 1284})["text"], "1,291 rows, 1,284 last time (+0.5%)")
        self.assertEqual(self.one(asked, [], {"rows": 1284})["text"], "0 rows, 1,284 last time (-100.0%)")
        for last in (None, {}, {"rows": 0}):
            self.assertEqual(self.one(asked, [{}], last),
                             {"title": "rows within 10%", "state": "ok", "text": "1 row. Nothing to compare with yet.", "rows": []})

    def test_total_within(self) -> None:
        asked = rule("total_within", field="price", percent=5)
        self.assertEqual(self.one(asked, self.ROWS, {"totals": {"price": "400"}})["text"], "415.1 in price, 400 last time (+3.8%)")
        self.assertEqual([self.one(asked, [{"price": n}], {"totals": {"price": "-100"}})["state"] for n in (-94, -95, -105, -106)],
                         ["bad", "ok", "ok", "bad"])
        self.assertEqual(self.one(asked, self.ROWS, {"rows": 4})["state"], "ok")
        found = self.one(asked, [*self.ROWS, {"price": "9,90"}], {"totals": {"price": "400"}})
        self.assertEqual((found["state"], found["text"], found["rows"]),
                         ("bad", '1 of 5 rows: price is "9,90", not a number', [{"price": "9,90"}]))

    def test_fresh(self) -> None:
        asked = rule("fresh", field="at", hours=24)

        def at(hours: float) -> dict[str, Any]:
            return {"at": dt.datetime.fromtimestamp(NOON - hours * 3600, UTC)}

        self.assertEqual(self.one(asked, [at(90), at(3), at(30)]),
                         {"title": "at from the last 24 hours", "state": "ok", "text": "the newest is 3 hours old", "rows": []})
        self.assertEqual([self.one(asked, [at(h)])["state"] for h in (23.9, 24, 24.001)], ["ok", "ok", "bad"])
        ages = {0: "0 minutes", 0.02: "1 minute", 1.5: "90 minutes", 2: "2 hours", 47.9: "47 hours", 48: "2 days", -1: "0 minutes"}
        self.assertEqual({h: self.one(asked, [at(h)])["text"] for h in ages}, {h: f"the newest is {age} old" for h, age in ages.items()})
        now = dt.datetime.now(UTC)
        self.assertEqual([checks.whole([asked], [{"at": now - dt.timedelta(hours=h)}])[0]["state"] for h in (1, 25)], ["ok", "bad"])
        self.assertEqual(self.one(asked, [at(40), at(-24 * 365)])["state"], "bad", "a wrong date in the future does not hide old data")
        self.assertEqual(self.one(asked, [{"at": dt.datetime(2026, 12, 23, 11)}])["state"], "ok")
        for rows in ([], [{"at": None}], [{"at": "2026-12-23"}], [at(-48)]):
            self.assertEqual((found := self.one(asked, rows))["state"], "bad")
            self.assertEqual(found["text"], "no row says when in at")

    def test_a_day_is_fresh_until_it_ends(self) -> None:
        asked = rule("fresh", field="day", hours=12)
        days = {21: "bad", 22: "ok", 23: "ok", 24: "ok", 25: "bad"}
        self.assertEqual({day: self.one(asked, [{"day": dt.date(2026, 12, day)}])["state"] for day in days}, days)
        self.assertEqual(self.one(asked, [{"day": dt.date(2026, 12, 22)}])["text"], "the newest is from 2026-12-22")

    def test_what_a_good_run_leaves_for_the_next(self) -> None:
        rules = [rule("rows_within", percent=0), rule("total_within", field="price", percent=0), rule("unique", fields=["hotel"])]
        last = checks.measure(rules, self.ROWS)
        self.assertEqual(last, {"rows": 4, "totals": {"price": "415.10"}})
        self.assertEqual([one["state"] for one in checks.whole(rules, self.ROWS, json.loads(json.dumps(last)), NOON)], ["ok", "ok", "bad"])
        self.assertEqual(checks.measure(rules, [{"price": 5}, {"price": "9,90"}, {}]), {"rows": 3, "totals": {"price": "5"}})

    def test_rows_can_be_read_only_once(self) -> None:
        found = checks.whole([rule("present", field="hotel"), rule("rows_at_least", value=4)], iter(self.ROWS))
        self.assertEqual([one["state"] for one in found], ["ok", "ok"])
        self.assertEqual(checks.measure([rule("total_within", field="price", percent=1)], iter(self.ROWS))["totals"], {"price": "415.10"})


class WrittenTests(unittest.TestCase):
    GOOD = (rule("present", field="a"), rule("above", field="a", value=0, title="more than zero", or_empty=True),
            rule("below", field="a", value="2026-12-23"), rule("between", field="a", min=0.5, max=5),
            rule("between", field="a", min=5, max=5),
            rule("between", field="a", min="2026-01-01", max="2026-12-31T23:59:59Z"), rule("one_of", field="a", values=["x", 1, True]),
            rule("matches", field="a", pattern="[A-Z]+"), rule("type", field="a", type="email"), rule("empty", field="a"),
            rule("not_one_of", field="a", values=["x", 5]))
    GOOD_FOR_ALERTS = (rule("passed", field="a"), rule("passed", field="a", after="5d", title="late"))
    GOOD_FOR_ALL = (rule("unique", fields=["a", "b"]), rule("rows_at_least", value=1), rule("rows_within", percent=2.5),
                    rule("fresh", field="a", hours=0.5), rule("total_within", field="a", percent=0))

    def test_good_rules(self) -> None:
        self.assertEqual({one["rule"] for one in (*self.GOOD, *self.GOOD_FOR_ALL, *self.GOOD_FOR_ALERTS)}, set(checks.RULES))
        self.assertEqual(checks.problems([*self.GOOD, *self.GOOD_FOR_ALERTS], live=False, alert=True), [])
        self.assertEqual(checks.problems(self.GOOD, live=True), [])
        self.assertEqual(checks.problems([*self.GOOD, *self.GOOD_FOR_ALL], live=False), [])
        checks.whole([*self.GOOD, *self.GOOD_FOR_ALL], [{"a": 1}, {}], {"rows": 1, "totals": {"a": "1"}})

    def test_rules_about_all_the_rows_do_not_go_in_a_live_pipeline(self) -> None:
        for one in self.GOOD_FOR_ALL:
            [(path, message, hint)] = checks.problems([one], live=True)
            self.assertEqual((path, hint), ("[0].rule", 'It works with "mode": "runs".'))
            self.assertEqual(message, f'"{one["rule"]}" needs all the rows, and a live pipeline checks one at a time.')

    def test_what_an_alert_takes(self) -> None:
        for one in self.GOOD_FOR_ALL:
            self.assertEqual([path for path, *_ in checks.problems([one], live=False, alert=True)], ["[0].rule"])
        for one in self.GOOD_FOR_ALERTS:
            [(path, message, hint)] = checks.problems([one], live=False)
            self.assertEqual((path, hint), ("[0].rule", 'It works in "alerts".'))
        for after in ("", "5", "soon", 5, None, "5w"):
            self.assertEqual([path for path, *_ in checks.problems([rule("passed", field="a", after=after)], live=True, alert=True)], ["[0].after"])

    def test_each_mistake_has_its_place(self) -> None:
        for one, path, message in (
            ({}, "rule", "is missing."), (rule("abov", field="a", value=1), "rule", '"abov" is not a rule.'),
            (rule(["above"]), "rule", """"['above']" is not a rule."""), (rule("above", value=1), "field", "is missing."),
            (rule("above", field="a"), "value", "is missing."),
            (rule("above", field=" ", value=1), "field", "must be the name of a column."),
            (rule("above", field="a", value="ten"), "value", 'must be a number, or a date like "2026-12-23".'),
            (rule("above", field="a", value=True), "value", 'must be a number, or a date like "2026-12-23".'),
            (rule("above", field="a", value=1, limit=2), "limit", "is not part of above."),
            (rule("between", field="a", min=5, max=1), "max", 'must be the same kind of value as "min", and not smaller.'),
            (rule("between", field="a", min=5, max="2026-01-01"), "max", 'must be the same kind of value as "min", and not smaller.'),
            (rule("between", field="a", min=1), "max", "is missing."),
            (rule("between", field="a", min="one", max=2), "min", 'must be a number, or a date like "2026-12-23".'),
            (rule("one_of", field="a", values=[]), "values", 'must be a list, like ["paid", "shipped"].'),
            (rule("one_of", field="a", values=[None]), "values", 'must be a list, like ["paid", "shipped"].'),
            (rule("one_of", field="a", values="paid"), "values", 'must be a list, like ["paid", "shipped"].'),
            (rule("matches", field="a", pattern="("), "pattern", "must be a regular expression for the whole value, like [A-Z]{3}[0-9]+"),
            (rule("type", field="a", type="mony"), "type", f"must be one of {', '.join(clean.TYPES)}."),
            (rule("unique", fields=[""]), "fields", 'must be a list of columns that together never repeat, like ["order_id"].'),
            (rule("rows_at_least", value=1.5), "value", "must be a whole number, 1 or more."),
            (rule("rows_at_least", value=0), "value", "must be a whole number, 1 or more."),
            (rule("rows_within", percent="10"), "percent", "must be a number, like 10."),
            (rule("rows_within", percent=-1), "percent", "must be a number, like 10."),
            (rule("fresh", field="a", hours=0), "hours", "must be how many hours old the newest row can be, like 24."),
            (rule("present", field="a", or_empty=True), "or_empty", "is not part of present."),
            (rule("above", field="a", value=1, or_empty="yes"), "or_empty", "must be true or false."),
            (rule("above", field="a", value=1, title=""), "title", "must be a short text for the screen."),
        ):
            with self.subTest(rule=one):
                self.assertEqual([(path, message) for path, message, _ in checks.problems([rule("present", field="b"), one], live=False)],
                                 [(f"[1].{path}", message)])
        self.assertEqual(checks.problems([rule("unique", field="a")], live=False), [
            ("[0].fields", "is missing.", 'It is a list of columns that together never repeat, like ["order_id"].'),
            ("[0].field", "is not part of unique.", "It has fields, title.")])

    def test_a_rule_without_title_still_has_a_name(self) -> None:
        self.assertEqual([checks.title({name: part for name, part in one.items() if name != "title"}) for one in (*self.GOOD,
                                                                                                                  *self.GOOD_FOR_ALL)],
                         ["a is there", "a above 0", "a below 2026-12-23", "a between 0.5 and 5", "a between 5 and 5",
                          "a between 2026-01-01 and 2026-12-31T23:59:59Z", "a is x or 1 or yes", "a looks right", "a is a valid email", "a is empty", "a is not x or 5",
                          "no repeated a and b", "at least 1 rows", "rows within 2.5%", "a from the last 0.5 hours",
                          "total of a within 0%"])
        self.assertEqual(checks.title(self.GOOD[1]), "more than zero")


class DueTests(unittest.TestCase):
    """Quando um aviso passa a valer."""

    LATE = (rule("passed", field="promised"), rule("empty", field="delivered"), rule("not_one_of", field="status", values=["canceled"]))

    def due(self, zone="America/Sao_Paulo", rules=LATE, **row) -> str | None:
        found = checks.due(rules, row, zone)
        return found if found is None else dt.datetime.fromtimestamp(found, UTC).isoformat()

    def test_a_day_passes_when_the_next_one_begins_where_the_person_lives(self) -> None:
        self.assertEqual(self.due(promised=dt.date(2026, 12, 10)), "2026-12-11T03:00:00+00:00")
        self.assertEqual(self.due("UTC", promised=dt.date(2026, 12, 10)), "2026-12-11T00:00:00+00:00")
        self.assertEqual(self.due(promised="2026-12-10"), "2026-12-11T03:00:00+00:00")
        self.assertEqual(self.due(promised=dt.datetime(2026, 12, 10, 15, tzinfo=UTC)), "2026-12-10T15:00:00+00:00")
        self.assertEqual(self.due(promised=dt.datetime(2026, 12, 10, 15)), "2026-12-10T15:00:00+00:00")
        self.assertEqual(self.due("America/New_York", promised=dt.date(2026, 10, 31)), "2026-11-01T04:00:00+00:00")  # o dia em que o relógio volta

    def test_some_time_after(self) -> None:
        for after, when in (("5d", "2026-12-16T03:00:00+00:00"), ("12h", "2026-12-11T15:00:00+00:00"), ("90m", "2026-12-11T04:30:00+00:00")):
            self.assertEqual(self.due(rules=[rule("passed", field="promised", after=after)], promised=dt.date(2026, 12, 10)), when)
        self.assertEqual(self.due("America/New_York", [rule("passed", field="a", after="1d")], a=dt.date(2026, 10, 31)), "2026-11-02T05:00:00+00:00")

    def test_what_is_not_true_waits_for_a_change(self) -> None:
        day = dt.date(2026, 12, 10)
        self.assertIsNone(self.due(promised=day, delivered=dt.date(2026, 12, 9)))
        self.assertIsNone(self.due(promised=day, status="canceled"))
        self.assertIsNone(self.due(promised=None))
        self.assertIsNone(self.due())
        self.assertIsNotNone(self.due(promised=day, status="sent", delivered=" "))

    def test_without_a_clock_it_is_true_already(self) -> None:
        low = [rule("below", field="stock", value=5)]
        self.assertEqual((checks.due(low, {"stock": 3}, "UTC"), checks.due(low, {"stock": 5}, "UTC"), checks.due(low, {}, "UTC")), (0.0, None, None))

    def test_the_last_of_the_dates(self) -> None:
        both = [rule("passed", field="promised"), rule("passed", field="asked", after="2d")]
        self.assertEqual(self.due("UTC", both, promised=dt.date(2026, 12, 10), asked=dt.date(2026, 12, 11)), "2026-12-14T00:00:00+00:00")

    def test_a_column_without_a_date_is_said_out_loud(self) -> None:
        for value in ("soon", 5, True, [1]):
            with self.assertRaisesRegex(ValueError, "promised is .*, not a date"):
                self.due(promised=value)


class PropertyTests(unittest.TestCase):
    def test_order_is_the_order_of_the_numbers(self) -> None:
        dice = random.Random(1)
        for _ in range(5_000):
            value, low, high = (Decimal(dice.randint(-300, 300)).scaleb(-dice.randint(0, 2)) for _ in range(3))
            low, high = min(low, high), max(low, high)
            written = {"above": rule("above", field="a", value=float(low)), "below": rule("below", field="a", value=float(high)),
                       "between": rule("between", field="a", min=float(low), max=float(high))}
            truth = {"above": value > low, "below": value < high, "between": low <= value <= high}
            for name, one in written.items():
                self.assertEqual(checks.row([one], {"a": value}) == [], truth[name], (one, value))

    def test_whole_agrees_with_row_and_with_plain_counting(self) -> None:
        dice = random.Random(2)
        for _ in range(400):
            rows = [{"a": dice.choice((None, 1, 2, Decimal("2.0"), 3)), "b": dice.choice("xyz")} for _ in range(dice.randint(0, 12))]
            each = rule("above", field="a", value=dice.randint(0, 3))
            bad = [one for one in rows if checks.row([each], one)]
            last = {"rows": dice.randint(1, 12), "totals": {"a": str(dice.randint(1, 20))}}
            percent = dice.randint(0, 100)
            total = sum(int(one["a"] or 0) for one in rows)
            pairs = [(one, other) for at, one in enumerate(rows) for other in rows[:at] if one["a"] is not None]
            truth = {
                "above": not bad, "unique": not any((one["a"], one["b"]) == (other["a"], other["b"]) for one, other in pairs),
                "rows_within": abs(Fraction(len(rows) - last["rows"], last["rows"])) <= Fraction(percent, 100),
                "total_within": abs(Fraction(total - int(last["totals"]["a"]), int(last["totals"]["a"]))) <= Fraction(percent, 100)}
            rules = [each, rule("unique", fields=["a", "b"]), rule("rows_within", percent=percent),
                     rule("total_within", field="a", percent=percent)]
            found = checks.whole(rules, rows, last, NOON)
            self.assertEqual({one["rule"]: answer["state"] == "ok" for one, answer in zip(rules, found, strict=True)}, truth,
                             (rows, last, percent))
            self.assertEqual(found[0]["rows"], bad)

    def test_a_rule_without_problems_always_runs(self) -> None:
        """Cada pedaço de cada regra trocado por tudo que cabe num JSON: ou é um problema com o lugar certo, ou a regra roda."""
        things = (None, "", " ", "x", "2026-12-23", "2026-13-45", "2026-12-23T12:00:00", "(", "a" * 5_000, 0, 5, -1, 1.5, float("nan"),
                  float("inf"), 10 ** 400, True, [], [None], ["x"], [5, "x"], [["x"]], {}, {"a": 1})
        rows = [{"a": value} for value in (None, 1, "x", Decimal("2.5"), dt.date(2026, 12, 23), dt.datetime(2026, 12, 23, 12), [1], True)]
        ran = 0
        for good in (*WrittenTests.GOOD, *WrittenTests.GOOD_FOR_ALL):
            for part in (*good, "title", "or_empty"):
                for thing in things:
                    one = {**good, part: thing}
                    with self.subTest(rule=one):
                        found = checks.problems([one], live=False)
                        self.assertTrue(all(path.startswith("[0].") for path, _, _ in found), found)
                        if not found:
                            ran += 1
                            [answer] = checks.whole([one], rows, {"rows": 3, "totals": {"a": "5"}}, NOON)
                            self.assertIsInstance(answer["title"], str)
        self.assertGreater(ran, 100)

    def test_a_row_of_anything_never_breaks_a_rule(self) -> None:
        dice = random.Random(3)
        things = (None, "", "x", "12", 0, 1.5, float("nan"), float("inf"), Decimal("NaN"), Decimal("1e30"), True, dt.date(1, 1, 1),
                  dt.datetime(9999, 12, 31, 23), dt.datetime(2026, 1, 1, tzinfo=UTC), [], [1], {}, {"a": Decimal(1)}, b"x", "é" * 5_000)
        rules = [*WrittenTests.GOOD, *WrittenTests.GOOD_FOR_ALL]
        for _ in range(1_500):
            rows = [{name: dice.choice(things) for name in "ab"} for _ in range(3)]
            for found in checks.whole(rules, rows, dice.choice((None, {"rows": 2, "totals": {"a": "5"}})), NOON):
                self.assertIn(found["state"], ("ok", "bad"))
                self.assertLess(len(found["text"]), 300)
                values.dumps(found)


if __name__ == "__main__":
    unittest.main()
