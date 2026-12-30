"""Cada ação `ui.*` que o serviço põe numa tela existe nos dois lados que a desenham. A que falta vira botão que não faz nada."""
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SWIFT = HERE.parents[1] / "Packages/RackyKit/Sources/RackyCore/Pipelines/DocParts.swift"
ONLY_APP = {"ui.open_web"}   # na página web ela já está aberta


class UIActionTests(unittest.TestCase):
    def setUp(self):
        self.sent = {name for file in (HERE / "racky/control").rglob("*.py") for name in re.findall(r'"(ui\.[a-z_]+)"', file.read_text("utf-8"))}
        self.assertIn("ui.select", self.sent)

    def test_the_web_page_knows_them(self):
        known = set(re.findall(r'^  "(ui\.[a-z_]+)"', (HERE / "web/js/act.js").read_text("utf-8"), re.M))
        self.assertEqual(self.sent - known, ONLY_APP)
        self.assertEqual(known - self.sent, set())

    @unittest.skipUnless(SWIFT.exists(), "the sources of the app are not here")
    def test_the_app_knows_them(self):
        known = set(re.findall(r'case "(ui\.[a-z_]+)"', SWIFT.read_text("utf-8")))
        self.assertEqual((self.sent - known, known - self.sent), (set(), set()))


if __name__ == "__main__":
    unittest.main()
