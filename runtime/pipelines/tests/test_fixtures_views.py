"""Os exemplos das telas são o que `05-telas.md` promete: formato, logo, texto, e nada em disco diferente do que o código gera."""
import json
import re
import unittest
from pathlib import Path

from fixtures import build_views, more_views, serve
from racky.control.views import shapes

VIEWS = Path(build_views.__file__).parent / "views"
LOGOS = VIEWS.parent.parent / "logos"
LANES = {"aws": {"EventBridge", "Fargate browser", "Lambda", "Fargate", "Your data"}, "gcp": {"Cloud Scheduler", "Cloud Run job", "Cloud Run", "Your data"}, "mac": {"This Mac"}}


def docs():
    return {file.stem: json.loads(file.read_text("utf-8")) for file in sorted(VIEWS.glob("*.json"))}


def walk(value, at=""):
    yield at, value
    for name, one in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from walk(one, f"{at}.{name}")


class ExamplesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = docs()

    def test_what_is_on_disk_is_what_the_code_makes(self):
        made = build_views.DOCS | more_views.MORE
        self.assertEqual(set(self.docs), set(made), "run python3.12 -m fixtures.build_views")
        for name, make in made.items():
            with self.subTest(name):
                self.assertEqual(self.docs[name], json.loads(json.dumps(make())), "run python3.12 -m fixtures.build_views")

    def test_every_example_has_the_shape_of_the_contract(self):
        for name, doc in self.docs.items():
            with self.subTest(name):
                self.assertEqual(shapes.wrong(build_views.kind(name), doc), [])

    def test_every_kind_of_document_and_of_panel_has_an_example(self):
        self.assertEqual({build_views.kind(name) for name in self.docs}, set(shapes.DOCUMENTS))
        self.assertEqual({doc["body"]["kind"] for doc in self.docs.values() if "body" in doc}, {"arrives", "live", "data", "code", "logs", "fix", "plan", "terminal", "settings", "held", "versions", "build", "empty"})
        self.assertEqual({doc["state"] for name, doc in self.docs.items() if name.startswith("sign-in.")}, {"install", "app", "browser", "code", "key", "window", "checking", "confirm", "done", "failed"})

    def test_every_logo_exists(self):
        for name, doc in self.docs.items():
            for at, value in walk(doc):
                if at.endswith(".logo") and not value.startswith("@"):
                    self.assertTrue((LOGOS / f"{value}.svg").is_file(), f"{name}{at}: {value}")

    def test_the_words(self):
        """Curto, em inglês, sem travessão no meio, sem texto de espera."""
        for name, doc in self.docs.items():
            for at, value in walk(doc):
                if isinstance(value, str):
                    self.assertNotRegex(value, "[\u2013\u2014]", f"{name}{at}")
                    self.assertNotRegex(value.lower(), r"\bloading\b|please wait", f"{name}{at}")

    def test_what_is_selected_and_linked_is_in_the_drawing(self):
        for name, doc in self.docs.items():
            if build_views.kind(name) != "pipeline":
                continue
            canvas = doc["canvas"]
            ids = [node["id"] for node in canvas["nodes"]]
            with self.subTest(name):
                self.assertEqual(len(ids), len(set(ids)))
                self.assertTrue(doc["select"] is None or doc["select"]["node"] in ids)
                self.assertFalse([w["id"] for w in canvas["wires"] for end in (w["from"], w["to"]) if end and end not in ids])
                self.assertFalse([end["flash"] for way in canvas["flow"].values() for end in way if end["flash"] not in ids])
                if doc["view"] == "where":
                    self.assertTrue({lane["title"] for lane in canvas["lanes"]} <= LANES[doc["place"]], canvas["lanes"])
                    self.assertEqual([place["id"] for place in doc["places"] if place["selected"]], [doc["place"]])

    def test_boxes_do_not_cover_each_other(self):
        for name, doc in self.docs.items():
            boxes = doc["canvas"]["nodes"] if build_views.kind(name) == "pipeline" else []
            for i, a in enumerate(boxes):
                for b in boxes[i + 1:]:
                    apart = a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"] or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]
                    self.assertTrue(apart, f"{name}: {a['id']} covers {b['id']}")


class ServerExamplesTests(unittest.TestCase):
    def test_every_click_has_something_to_open(self):
        files = {file.stem for file in VIEWS.glob("*.json")}
        used = {*serve.TOPICS.values(), *serve.PANELS.values(), *(one for steps in serve.STORY.values() for _, change in steps for one in change.values())}
        self.assertEqual(used - files, set())
        examples = serve.Examples()
        for row in docs()["home"]["pipelines"]:
            for view in ("steps", "where"):
                self.assertEqual(examples.document(f"pipeline/{row['name']}/{view}", {}, serve.Who("app"))["name"], row["name"])
            self.assertTrue(examples.document(f"agent/{row['name']}", {}, serve.Who("app")))

    def test_a_panel_has_the_name_of_the_box(self):
        examples = serve.Examples()
        for node, title in (("stripe", "Stripe"), ("join", "Join")):
            self.assertEqual(examples.document(f"panel/customer-360/steps/{node}/live", {}, serve.Who("app"))["title"], title)
        self.assertEqual(examples.document("panel/customer-360/steps/postgres/build", {}, serve.Who("app"))["body"]["kind"], "build")

    def test_what_the_person_reads_stays_until_they_ask_for_the_new_one(self):
        examples, topic, me = serve.Examples(), "panel/hotel-prices/where/hotels/plan", serve.Who("app")
        self.assertIsNone(examples.document(topic, {}, me)["newer"])
        examples.plan = "hotel-prices.panel.plan.update"
        old = examples.document(topic, {"shown": "p-1"}, me)
        self.assertEqual((old["body"]["hash"], old["actions"], old["newer"]["text"]), ("5f0c", [], "The plan changed"))
        self.assertEqual(examples.document(topic, {}, me)["body"]["hash"], "81aa")

    def test_ids_fit_in_an_address(self):
        for name, doc in docs().items():
            for at, value in walk(doc):
                if re.search(r"\.(node|id)$", at) and isinstance(value, str) and ".nodes" in at:
                    self.assertRegex(value, r"^@?[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$", f"{name}{at}")


if __name__ == "__main__":
    unittest.main()
