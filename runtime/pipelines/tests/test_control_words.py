import datetime as dt
import unittest

from racky.control import words

SP = "America/Sao_Paulo"
NOW = dt.datetime(2026, 12, 24, 14, 2, 31, tzinfo=dt.timezone(dt.timedelta(hours=-3))).timestamp()


class WordsTests(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([words.count(48214), words.many(1, "row"), words.many(1291, "row"), words.many(0, "row"), words.many(2, "copy", "copies")], ["48,214", "1 row", "1,291 rows", "0 rows", "2 copies"])
        self.assertEqual([words.took(s) for s in (0.01, 0.42, 2, 9.99, 38, 119, 125, 3600, 4800)], ["0.1 s", "0.4 s", "2 s", "10 s", "38 s", "119 s", "2 min", "1 h", "1 h 20 min"])
        self.assertEqual([words.size(s) for s in (12, 84000, 2_500_000, 3_200_000_000)], ["12 bytes", "84 KB", "2 MB", "3.2 GB"])

    def test_lists(self):
        self.assertEqual([words.listed(n) for n in ([], ["A"], ["A", "B"], ["A", "B", "C", "D"], ["A", "B", "C", "D", "E"])], ["", "A", "A and B", "A, B, C and D", "A, B, C and 2 more"])

    def test_time_is_the_one_of_the_person(self):
        self.assertEqual(words.clock(NOW, SP), "14:02")
        self.assertEqual(words.clock(NOW, "UTC", seconds=True), "17:02:31")
        self.assertEqual([words.day(NOW + n * 86400, NOW, SP) for n in (-1, 0, 1, 2, -400)], ["yesterday", "today", "tomorrow", "Dec 26", "Nov 19 2025"])
        late = dt.datetime(2026, 12, 25, 1, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual((words.day(late, NOW, SP), words.day(late, NOW, "UTC")), ("today", "tomorrow"))
        self.assertEqual([words.ago(NOW - s, NOW) for s in (-5, 3, 125, 7300, 90000, 200000)], ["just now", "just now", "2 min ago", "2 h ago", "1 day ago", "2 days ago"])
        self.assertEqual(words.sentence(words.moment(NOW, NOW, SP)), "Today, 14:02")

    def test_nothing_hides(self):
        for hidden in ("\u202e", "\u200b", "\u2066", "\x1b", "\r", "\ufeff", "\u00ad", "\u2028", "\u3164", "\ufe0f", "\U000e0041", "\x00", "\u0085"):
            with self.subTest(hex(ord(hidden))):
                said = words.visible(f"a{hidden}b")
                self.assertTrue(said.isascii() and said.isprintable() and len(said) > 4, said)
                self.assertTrue(words.hides(f"a{hidden}b"))
        for plain in ("São Paulo, R$ 249,90", "\tindented\nline", "注文", "naïve", "\u00a0"):
            self.assertFalse(words.hides(plain), plain)

    def test_what_an_agent_says_keeps_its_emoji_and_hides_nothing(self):
        for whole in ("\u26a0\ufe0f 1\ufe0f\u20e3 done", "\U0001f468\u200d\U0001f469\u200d\U0001f467", "\U0001f3f3\ufe0f\u200d\U0001f308"):
            self.assertEqual(words.said(whole, 100), whole)
        self.assertEqual(words.said("pay\u200dpal a\ufe0f \u202e \U0001f600\u200dx", 100), "pay\\u200dpal a\\ufe0f \\u202e \U0001f600\\u200dx")
        self.assertEqual(words.said("\x1b[1;32mok\x1b[0m\r\nnext\x1b]0;title\x07", 100), "ok\nnext\\u001b]0;title\\u0007")
        self.assertEqual(words.said("x" * 11, 10), "x" * 10 + "\u2026")
        self.assertEqual(words.tidy({"rows": [{"n": 1, "text": "a\u200b"}], "off": None}, 100), {"rows": [{"n": 1, "text": "a\\u200b"}], "off": None})

    def test_cut(self):
        self.assertEqual(words.short("one  two\nthree", 9), "one two…")
        middle = words.middle("connectors/hotels_example/connector.py", 20)
        self.assertEqual((len(middle), middle), (20, "connector…nnector.py"))


if __name__ == "__main__":
    unittest.main()
