"""Os nomes de cada coisa no Google Cloud: cabem no limite dele e nunca são iguais aos de outro pipeline."""

import re
import tempfile
import unittest
from pathlib import Path

from racky import model
from racky.places.gcp import listing
from racky.places.gcp.names import names, secret
from tests.fakes.gcp import shop
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION

LONG = "a" + "-long-name" * 3 + "-12345678"  # 40 letras, o máximo de um pipeline e de um nó
STEP = {"kind": "step", "after": ["store"], "code": "steps/tidy.py", "text": "x", "timeout": 900}
RULES = {  # o que as páginas do Google aceitam
    "bucket": r"(?!goog)(?!.*g[o0]{2}g)[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", "database": r"[a-z][a-z0-9-]{2,61}[a-z0-9]",
    "topic": r"(?!goog)[A-Za-z][\w.~+%-]{2,254}", "dead": r"(?!goog)[A-Za-z][\w.~+%-]{2,254}",
    "worker": r"[a-z][a-z0-9-]{0,47}[a-z0-9]", "receiver": r"[a-z][a-z0-9-]{0,47}[a-z0-9]", "job": r"[a-z][a-z0-9-]{0,47}[a-z0-9]",
    "clock": r"[\w-]{1,500}", "repository": r"[a-z][a-z0-9-]{0,61}[a-z0-9]", "secret": r"[\w-]{1,255}",
    "work_account": r"[a-z][a-z0-9-]{4,28}[a-z0-9]", "call_account": r"[a-z][a-z0-9-]{4,28}[a-z0-9]",
    "receive_account": r"[a-z][a-z0-9-]{4,28}[a-z0-9]",
}


class Names(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def of(self, name, **changes):
        return names(model.load(shop.folder(self.root / name, name=name, **changes)), PROJECT, NUMBER, REGION)

    def test_the_longest_names_fit(self):
        nodes = {LONG: {**STEP, "runs": "browser"}, "store": {"connection": "c" * 63}, "sheet": {"connection": "google.main_1"}}
        for name in (LONG, "abc", "google-ads", "g00gle"):
            found = self.of(name, nodes=nodes)
            self.assertLessEqual(RULES.keys(), {key.partition(":")[0] for key in found})
            for key, value in found.items():
                if rule := RULES.get(key.partition(":")[0]):
                    self.assertRegex(value, f"^{rule}$", key)
            self.assertLessEqual(len(re.sub(r"https://|\..*", "", found["address"])), 63)  # a primeira parte de um endereço

    def test_two_pipelines_never_share_a_name(self):
        browser = {"runs": "browser", **STEP}
        for one, other in ((self.of("ads", nodes={"eu-maps": browser}), self.of("ads-eu", nodes={"maps": browser})),
                           (self.of(LONG), self.of(f"{LONG[:-1]}0")), (self.of("ads"), self.of("ads-work")), (self.of("ads"), self.of("ads-in"))):
            first, second = ({listing.thing(found, key) for key in found if listing.part(key)} for found in (one, other))
            self.assertEqual(first & second, set())
        self.assertNotEqual(secret("racky-ads", "google-main"), secret("racky-ads-google", "main"))
        self.assertNotEqual(secret("racky-ads", "a.b"), secret("racky-ads", "a_b"))

    def test_the_same_pipeline_always_has_the_same_names(self):
        self.assertEqual(self.of("ads"), self.of("ads", files={"steps/tidy.py": "def tidy(row):\n    return None\n"}))


if __name__ == "__main__":
    unittest.main()
