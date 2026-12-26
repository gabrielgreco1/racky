"""O conjunto único de logos: completo, seguro, desenhado igual no app (NSImage) e na página (WebKit, Chrome), e copiado para o app."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from racky.connect import standard

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts/gen-app-logos.py"
PACKAGE = "Packages/RackyKit/Sources/RackyDesignSystem"

NEEDED = """
shopify stripe whatsapp hubspot google_calendar google_sheets gmail outlook email postgres bigquery sqlite mixpanel linkedin slack
github notion airtable webhook mcp python sql claude codex playwright chromium computer
aws aws_lambda aws_sqs aws_eventbridge aws_s3 aws_dynamodb aws_fargate aws_ec2 aws_rds aws_redshift aws_iam aws_secrets
aws_parameter_store aws_cloudwatch aws_athena
gcp gcp_run gcp_functions gcp_pubsub gcp_scheduler gcp_storage gcp_firestore gcp_secrets gcp_sql gcp_compute gcp_iam
azure azure_functions azure_storage azure_queue azure_table azure_keyvault azure_container_apps azure_postgres azure_sql azure_timer
azure_monitor azure_vm
wise exchange_rates salesforce snowflake mysql mongodb google_drive google_ads meta linear jira zendesk intercom typeform twilio
mailchimp quickbooks asana trello monday clickup dropbox microsoft google duckdb dbt http_api app
""".split()

# A cor que cada marca publica hoje. O desenho de terceiros vem quase igual, com a cor antiga: foi assim com os três primeiros.
PUBLISHED = {
    "airtable": "#fcb400 #18bfff #f82b60 #ba1e45", "asana": "#ff584a", "hubspot": "#ff4800",
    "dropbox": "#0061fe", "jira": "#1868db", "linkedin": "#0a66c2", "meta": "#0082fb", "shopify": "#95bf47 #5e8e3e",
    "stripe": "#533afd", "trello": "#1558bc", "whatsapp": "#25d366",
}

# O que os três motores desenham igual, conferido arquivo por arquivo. O AppKit não desenha filtro, lê máscara e CSS pela metade.
ELEMENTS = {"svg", "g", "defs", "path", "rect", "circle", "ellipse", "polygon", "polyline", "line",
            "linearGradient", "radialGradient", "stop", "clipPath"}
ATTRIBUTES = {"viewBox", "id", "d", "points", "x", "y", "width", "height", "rx", "ry", "cx", "cy", "r", "fx", "fy", "x1", "y1", "x2", "y2",
              "fill", "fill-rule", "fill-opacity", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap", "stroke-linejoin",
              "stroke-miterlimit", "stroke-dasharray", "opacity", "transform", "clip-path", "clip-rule", "clipPathUnits",
              "offset", "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "spreadMethod"}
SHAPES = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
SVG = "{http://www.w3.org/2000/svg}"
NUMBER = re.compile(r"-?(\d+(\.\d+)?|\.\d+)")
COLOR = re.compile(r"#([0-9a-f]{3}|[0-9a-f]{6})|none|url\(#[\w-]+\)")


def draws_differently(root: ET.Element) -> list[str]:
    """O que o app e a página desenhariam diferente, ou que não é só o desenho."""
    problems, names, uses = [], set(), set()
    for element in root.iter():
        tag = str(element.tag).removeprefix(SVG)
        attributes = element.attrib
        extra = attributes.keys() - ATTRIBUTES
        if tag not in ELEMENTS or extra or (element.text or "").strip():
            problems.append(f"<{tag}> {sorted(extra)}")
        for name in ("fill", "stroke", "stop-color", "clip-path"):
            if name in attributes and not COLOR.fullmatch(attributes[name]):
                problems.append(f'{name}="{attributes[name]}"')  # rgba() sai preto no AppKit
            uses.update(re.findall(r"url\(#([\w-]+)\)", attributes.get(name, "")))
        if "id" in attributes:
            names.add(attributes["id"])
        if "fill-opacity" in attributes and "fill" not in attributes:
            problems.append("fill-opacity without fill")  # o AppKit ignora e pinta cheio
        if "clip-path" in attributes and "transform" in attributes:
            problems.append("clip-path and transform on one element")  # o AppKit recorta fora do lugar
        for arc in re.findall(r"[aA]([^a-zA-Z]*)", attributes.get("d", "")):
            values = arc.split()  # "a1 1 0 01.1.3": o AppKit lê os sinalizadores colados como número
            if len(values) % 7 or not all(NUMBER.fullmatch(v) and (k % 7 not in (3, 4) or v in "01") for k, v in enumerate(values)):
                problems.append(f"packed arc: {arc[:40]}")
    if uses != names:
        problems.append(f"ids that do not match: {sorted(uses ^ names)}")
    return problems


def painted(root: ET.Element) -> set[str]:
    """As cores que aparecem no desenho. Uma forma herda `fill` (preto, se ninguém diz) e `stroke` de quem está em volta."""
    stops = {e.get("id"): {s.get("stop-color", "#000") for s in e} for e in root.iter() if e.tag.endswith("Gradient")}
    found = set()

    def walk(element, fill, stroke):
        fill, stroke = element.get("fill", fill), element.get("stroke", stroke)
        if element.tag.removeprefix(SVG) in SHAPES:
            for paint in (fill, stroke):
                found.update(stops[paint[5:-1]] if paint.startswith("url(") else {paint})
        for child in element:
            if child.tag != SVG + "clipPath":
                walk(child, fill, stroke)
    walk(root, "#000", "none")
    return found - {"none"}


def contrast(one: str, other: str) -> float:
    """O contraste da WCAG: 1 é a mesma cor, 21 é preto no branco."""
    def light(color):
        digits = color[1:] if len(color) == 7 else "".join(d * 2 for d in color[1:])
        parts = [int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue
    dark, bright = sorted((light(one), light(other)))
    return (bright + 0.05) / (dark + 0.05)


class LogoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.brands = standard.brands()

    def each_file(self, check):
        for brand, entry in self.brands.items():
            for name in filter(None, (entry["file"], entry.get("dark"))):
                with self.subTest(name):
                    check(brand, (standard.LOGOS / name).read_text("utf-8"))

    def test_has_every_logo_the_screens_need(self):
        self.assertEqual([b for b in NEEDED if b not in self.brands], [])

    def test_every_provider_has_a_logo(self):
        providers = json.loads((Path(standard.__file__).parent / "providers.json").read_text("utf-8"))
        self.assertEqual({p["logo"] for p in providers.values()} - self.brands.keys(), set())

    def test_every_entry_says_what_it_is_and_where_it_came_from(self):
        for brand, entry in self.brands.items():
            with self.subTest(brand):
                self.assertRegex(brand, r"^[a-z][a-z0-9_]*$")
                self.assertEqual({"title", "file", "source", "sha256", "note"} - entry.keys(), set())
                self.assertEqual(entry.keys() - {"title", "file", "dark", "tile", "source", "sha256", "note", "hosts", "anywhere"}, set())
                self.assertEqual(("hosts" in entry) + entry.get("anywhere", False), 1)  # de quem é, ou de ninguém
                self.assertEqual((entry["file"], entry.get("dark", f"{brand}-dark.svg")), (f"{brand}.svg", f"{brand}-dark.svg"))
                self.assertIs(entry.get("tile", True), True)
                self.assertTrue(entry["source"] == "Racky" or entry["source"].startswith("https://"), entry["source"])
                self.assertEqual(hashlib.sha256((standard.LOGOS / entry["file"]).read_bytes()).hexdigest(), entry["sha256"])
                for text in (entry["title"], entry["note"]):
                    self.assertTrue(0 < len(text) < 200 and text.isprintable() and text.isascii(), text)

    def test_the_folder_has_nothing_else(self):
        listed = {"brands.json"} | {e[k] for e in self.brands.values() for k in ("file", "dark") if k in e}
        self.assertEqual({p.name for p in standard.LOGOS.iterdir() if p.name != ".DS_Store"}, listed)

    def test_every_file_is_safe(self):
        self.each_file(lambda brand, text: self.assertEqual(standard.unsafe_svg(text.encode()), []))

    def test_every_file_is_only_a_drawing_that_all_engines_show_the_same(self):
        def check(brand, text):
            root = ET.fromstring(text)
            self.assertEqual(draws_differently(root), [])
            self.assertNotRegex(text, r"<!|<\?|xmlns:")
            self.assertEqual(root.attrib.keys() & {"width", "height", "id"}, set())
        self.each_file(check)

    def test_every_file_is_square_so_it_never_moves_a_line(self):
        def check(brand, text):
            _, _, width, height = map(float, ET.fromstring(text).get("viewBox").split())
            self.assertGreater(width, 0)
            self.assertAlmostEqual(width, height, places=3)
        self.each_file(check)

    def test_logos_have_the_colors_their_brands_publish(self):
        for brand, colors in PUBLISHED.items():
            with self.subTest(brand):
                text = (standard.LOGOS / self.brands[brand]["file"]).read_text("utf-8")
                self.assertEqual([c for c in colors.split() if f'"{c}"' not in text], [])

    def test_every_logo_can_be_seen_on_its_background(self):
        """O erro mais fácil ao incluir uma marca: o logo oficial é preto e falta a versão para fundo escuro."""
        faintest = 1.9  # o verde oficial do WhatsApp no branco dá 1,98
        self.assertLess(contrast("#000", "#111113"), faintest)
        for brand, entry in self.brands.items():
            for name, ground in ((entry["file"], "#ffffff"), (entry.get("dark", entry["file"]), "#111113")):
                with self.subTest(name, ground=ground):
                    colors = painted(ET.parse(standard.LOGOS / name).getroot())
                    self.assertGreater(max(contrast(c, ground) for c in colors), faintest)

    def test_only_a_square_that_reaches_the_edges_is_a_tile(self):
        """O app arredonda os cantos de um `tile`: um desenho que já tem os seus perderia um pedaço."""
        for brand, entry in self.brands.items():
            with self.subTest(brand):
                root = ET.parse(standard.LOGOS / entry["file"]).getroot()
                squares = [e for e in root.iter(SVG + "rect") if "rx" not in e.attrib
                           and [e.get("x", "0"), e.get("y", "0"), e.get("width"), e.get("height")] == root.get("viewBox").split()]
                self.assertEqual(entry.get("tile", False), bool(squares) and not list(root.iter(SVG + "clipPath")))

    def test_ids_are_unique_so_two_logos_can_live_in_one_page(self):
        def check(brand, text):
            self.assertEqual([n for n in re.findall(r'\bid="([^"]+)"', text) if not n.startswith(f"{brand}-")], [])
        self.each_file(check)

    def test_the_rules_catch_what_the_app_draws_wrong(self):
        bad = {
            '<path d="M0 0a1.5 1.5 0 01.1.3z"/>': "packed arc",
            '<path fill="rgba(0,0,0,.2)" d="M0 0h1z"/>': "rgba",
            '<path fill-opacity=".2" d="M0 0h1z"/>': "fill-opacity without fill",
            '<clipPath id="a"><path d="M0 0h1z"/></clipPath><g clip-path="url(#a)" transform="scale(2)"/>': "clip-path and transform",
            '<path fill="url(#gone)" d="M0 0h1z"/>': "do not match",
            '<filter id="a"/>': "<filter>",
            "<style>.a{fill:red}</style>": "<style>",
            '<path class="a" d="M0 0h1z"/>': "class",
        }
        def problems(body):
            return draws_differently(ET.fromstring(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9">{body}</svg>'))
        for body, why in bad.items():
            with self.subTest(why):
                self.assertIn(why, " ".join(problems(body)))
        self.assertEqual(problems('<path fill="#000" fill-opacity=".2" d="M0 0a1.5 1.5 0 0 1 .1 .3z"/>'), [])


@unittest.skipUnless(SCRIPT.is_file(), "the Mac app is not in this copy")
class GeneratorTests(unittest.TestCase):
    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=30)

    def test_the_app_has_the_same_logos(self):
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_broken_list_is_explained(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "runtime/pipelines/logos"
            source.mkdir(parents=True)
            for text in ("{", "[]", '{"app": "app.svg"}', '{"app": {}}', '{"app": {"file": 3}}', "{}"):
                with self.subTest(text):
                    (source / "brands.json").write_text(text)
                    done = self.run_script("--root", folder)
                    self.assertEqual(done.returncode, 2, done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    def test_check_fails_when_the_app_differs_and_a_run_repairs_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / "runtime/pipelines/logos"
            shutil.copytree(standard.LOGOS, source)
            copies = root / PACKAGE / "Resources/AppLogos"
            swift = root / PACKAGE / "Components/DSAppBrand.generated.swift"
            self.assertEqual(self.run_script("--check", "--root", root).returncode, 1)
            self.assertEqual(self.run_script("--root", root).returncode, 0)
            self.assertEqual((copies / "github.svg").read_bytes(), (source / "github-dark.svg").read_bytes())
            self.assertEqual((copies / "slack.svg").read_bytes(), (source / "slack.svg").read_bytes())
            breaks = {
                "github.svg": lambda: (copies / "github.svg").write_text("<svg/>"),
                "slack.svg": (copies / "slack.svg").unlink,
                "left.svg": lambda: (copies / "left.svg").write_text("<svg/>"),
                "notion.svg": lambda: (source / "notion.svg").write_text("<svg/>"),
                swift.name: lambda: swift.write_text(swift.read_text().replace("case slack", "case slak")),
            }
            for name, damage in breaks.items():
                with self.subTest(name):
                    damage()
                    found = self.run_script("--check", "--root", root)
                    self.assertEqual(found.returncode, 1)
                    self.assertIn(f"defasado: {name} (", found.stderr)
                    self.assertEqual(self.run_script("--root", root).returncode, 0)
                    self.assertEqual(self.run_script("--check", "--root", root).returncode, 0)
            self.assertFalse((copies / "left.svg").exists())
            (source / "slack.svg").unlink()
            self.assertEqual(self.run_script("--check", "--root", root).returncode, 2)


if __name__ == "__main__":
    unittest.main()
