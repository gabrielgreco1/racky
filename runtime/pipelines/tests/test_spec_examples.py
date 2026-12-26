"""Os exemplos dos contratos são de verdade: quem lê `docs/pipelines/spec/` copia deles."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from racky import model
from racky.control import actions, bridge, cli, guide, server
from racky.control.views import shapes

SPEC = Path(__file__).parents[3] / "docs/pipelines/spec"
RACKY = Path(model.__file__).parent
AGENTS = RACKY.parent / "agents"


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


def text(name: str) -> str:
    return (SPEC / name).read_text("utf-8")


def part(name: str, title: str) -> str:
    """O pedaço de um contrato debaixo de `## <title>`."""
    return re.split(r"^## ", text(name).split(f"\n## {title}", 1)[1], maxsplit=1, flags=re.M)[0]


def first(table: str) -> str:
    """A primeira coluna de uma tabela."""
    return "\n".join(re.split(r"(?<!\\)\|", line)[1] for line in table.splitlines() if line.startswith("| ") and "`" in line)


def code(*folders: str) -> str:
    return "\n".join(file.read_text("utf-8") for folder in folders for file in sorted((RACKY / folder).rglob("*.py")))


def names(shape) -> set[str]:
    """Todo campo que `shapes.py` confere, em qualquer altura."""
    if isinstance(shape, shapes.Maybe):
        return names(shape.item)
    if isinstance(shape, dict):
        return {*shape}.union(*map(names, shape.values()))
    if isinstance(shape, tuple):
        return set().union(*map(names, shape))
    return set().union(*(names(cell.cell_contents) for cell in getattr(shape, "__closure__", None) or ()))


@unittest.skipUnless(SPEC.is_dir(), "the contracts are not in this copy")
class Complete(unittest.TestCase):
    """As tabelas dos contratos têm tudo que o código tem, e nada que ele não tem."""

    def test_the_conversation_with_the_app(self):
        table = part("06-servico.md", "Ponte com o app")
        self.assertEqual(set(re.findall(r"`([a-z]+(?:\.[a-z_]+)?)[ `]", first(table.split("\n**")[0]))), set(bridge.OPS))
        for topic in bridge.PUSHES:
            self.assertIn(f"`{topic.split('/')[0]}", table)
        slow = {name: op.wait / 60 for name, op in bridge.OPS.items() if op.wait >= bridge.PERSON}
        said = re.search(r"menos os (.*?)\((\d+) minutos\)(.*?)\((\d+) minutos", table, re.S)
        self.assertEqual({name: int(said[at + 1]) for at in (1, 3) for name in re.findall(r"`([a-z]+\.[a-z_]+)`", said[at])}, slow)

    def test_the_actions(self):
        said = set(re.findall(r"`([a-z_]+(?:\.[a-z_]+)?)(?: \{[^`]*)?`", first(part("06-servico.md", "Ações"))))
        self.assertEqual(said, set(actions.TABLE))

    def test_the_commands(self):
        lines = [set(re.findall(r"[a-z_]+", line)) for line in part("06-servico.md", "`racky pipeline`").splitlines() if line.startswith("racky pipeline ")]
        self.assertEqual([name for name in cli.COMMANDS if not any({*name.split()} <= line for line in lines)], [])
        self.assertTrue(any({"guide", *guide.PAGES} <= line for line in lines), "every page of `racky pipeline guide`")

    def test_the_requests(self):
        table = part("06-servico.md", "Pedidos")
        for name, _ in (*server.READ, *server.SEND):
            self.assertRegex(table, rf"""[/"]{name}\b""")

    def test_every_field_of_every_document(self):
        said = set(re.findall(r"[A-Za-z_]+", text("05-telas.md") + part("06-servico.md", "Ponte com o app")))
        self.assertEqual({kind: sorted(names(shape) - said) for kind, shape in shapes.DOCUMENTS.items() if names(shape) - said}, {})

    def test_the_map_of_the_state(self):
        said = set(re.findall(r"`([a-z-]+):?`", first(part("03-motor.md", "Mapa do estado"))))
        engine = code("engine", "places")
        used = {name for name in re.findall(r"""state\.(?:get|put|add|list|delete)\(\s*f?"([a-z-]+)""", engine)}
        self.assertEqual(used - said, set())
        self.assertEqual({name for name in said if not re.search(rf"""["']{name}["':/]""", engine)}, set())

    def test_the_messages_of_the_queue(self):
        said = set(re.findall(r"`([a-z]+)`", first(part("03-motor.md", "Mensagens da fila")))) - {"t"}
        self.assertEqual(said, set(re.findall(r'"t": "([a-z]+)"', code("engine", "places"))))

    def test_every_piece_of_the_service_has_its_place(self):
        said = set(re.findall(r"[\w/]+\.py", part("06-servico.md", "Arquivos e donos")))
        ours = {file.name for file in (RACKY / "control").glob("*.py")} - {"__init__.py"}
        self.assertEqual({name for name in said if "/" not in name}, ours)

    def test_who_does_what(self):
        types = {file.stem for file in (AGENTS / "types").glob("*.md")}
        self.assertEqual(set(re.findall(r"^\| `(racky-pipeline-[a-z]+)`", text("07-agentes.md"), re.M)), types)

    def test_every_file_it_sends_the_reader_to(self):
        """`racky/deployment.json` vai dentro do pacote. O conserto na nuvem ainda não foi escrito, e o `08` diz isso no começo: no dia em que for, este teste manda tirar o aviso."""
        root, lost, cloud = SPEC.parents[2], [], {"racky/engine/heal.py", "racky/repair/claude.py", "racky/repair/prices.json"}
        self.assertEqual("ainda não foi escrito" in text("08-conserto-na-nuvem.md"), not any((RACKY.parent / name).exists() for name in cloud))
        for file in (*sorted(SPEC.glob("*.md")), SPEC.parent / "PLANO.md"):
            for name in re.findall(r"`((?:racky|control|engine|tests|spec|docs|runtime|skill|views)/[\w./-]+\.(?:py|md|json))[`:]", file.read_text("utf-8")):
                bases = (root, SPEC.parent, RACKY.parent, RACKY, RACKY / "control", AGENTS)
                if name not in {"racky/deployment.json", *cloud} and not any((base / name).is_file() for base in bases):
                    lost.append(f"{file.name}: {name}")
        self.assertEqual(lost, [])


if __name__ == "__main__":
    unittest.main()
