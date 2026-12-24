"""Os exemplos dos contratos são de verdade: quem lê `docs/pipelines/spec/` copia deles."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from racky import model
from racky.connect import standard

SPEC = Path(__file__).parents[3] / "docs/pipelines/spec"


def examples(name: str) -> list[dict]:
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", (SPEC / name).read_text("utf-8"), re.S)]


@unittest.skipUnless(SPEC.is_dir(), "the contracts are not in this copy")
class SpecTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_both_pipelines_of_the_model_load(self):
        for app in ("carrier_portal", "hotels_example", "wise"):  # os que um agente criaria
            path = self.folder / "connectors" / app
            path.mkdir(parents=True)
            (path / "connector.py").write_text("def fetch(ctx): ...\n")
            (path / "connector.json").write_text(json.dumps({"racky": 1, "app": app, "title": app, "short": "x", "hosts": ["a.example"], "asks": {"every": "1h"},
                                                             "gives": {"rows": {"key": ["id"], "fields": {"id": {"type": "id"}}}}}))
        (self.folder / "steps").mkdir()
        for file in ("clean.py", "clean_prices.py"):
            (self.folder / "steps" / file).write_text("def clean(row, ctx): return row\n")
        self.assertEqual([model.parse(one, self.folder).name for one in examples("01-modelo.md")], ["customer-360", "hotel-prices"])

    def test_the_connector_of_the_standard_is_the_one_it_describes(self):
        shown, = examples("02-conectores.md")
        ours = json.loads((Path(model.__file__).parent / "library/shopify/connector.json").read_text("utf-8"))
        self.assertEqual({name: shown["receives"][name] for name in ("signature", "id", "type", "time")}, {name: ours["receives"][name] for name in ("signature", "id", "type", "time")})
        self.assertEqual(shown["hosts"], ours["hosts"])


if __name__ == "__main__":
    unittest.main()
