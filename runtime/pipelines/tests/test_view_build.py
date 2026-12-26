"""O filme da construção: o que aconteceu de verdade, na ordem, em 10 a 20 segundos."""
from racky.control.parts import Stage
from racky.control.views import build
from tests import looks
from tests.test_view_pipeline import Case

ORDER = ["shopify", "stripe", "postgres", "whatsapp", "sheets", "hubspot", "mixpanel", "calendar", "carrier"]


def film(**new):
    """Nove apps, um atrás do outro; o LinkedIn ainda espera a pessoa."""
    lines, stages = [], {"linkedin": Stage("sign-in", 0.5)}
    for n, node in enumerate(ORDER):
        by, began = "codex" if n % 3 == 2 else "claude", 1000 + 110 * n
        lines += [{"kind": "stage", "stage": stage, "node": node, "text": "", "by": by, "at": began + 120 + after} for stage,
                  after in (("docs", 0), ("sample test", 70))]
        stages[node] = Stage("ready", 1.0, at=began + 260)
    lines.append({"kind": "fact", "title": "9 apps connected", "text": "Each one was tested with real data.", "tone": "good", "node": "", "at": 2250})
    return looks.customer(lines=tuple({"id": f"l{n}", **one} for n, one in enumerate(lines)), stages=stages, talk=(),
                          link=looks.dataclasses.replace(looks.customer().link, created=1000.0),
                          seen={"nodes": {id: looks.arrived() for id in ORDER}}, **new)


class ExampleTests(Case):
    def test_the_example(self):
        doc = build.document(film())
        doc["frames"][0]["message"]["id"], doc["frames"][-1]["message"]["id"] = "m1", "m4"
        self.same("customer-360.build", "build", doc)


class FilmTests(Case):
    def test_a_night_with_nobody_there_takes_no_time(self):
        look = film()
        lines = tuple({**line, "at": line["at"] + (90_000 if line["at"] > 1500 else 0)} for line in look.lines)
        stages = {id: looks.dataclasses.replace(stage, at=stage.at + (90_000 if stage.at > 1500 else 0)) for id, stage in look.stages.items()}
        doc = build.document(looks.change(look, lines=lines, stages=stages))
        times = [frame["t"] for frame in doc["frames"]]
        self.assertEqual((times[0], times[-1], doc["seconds"], times), (0, 12.5, 14, sorted(times)))
        self.assertLess(max(after - before for before, after in zip(times, times[1:])), 3)

    def test_a_long_story_and_an_empty_one(self):
        lines = tuple({"id": str(n), "kind": "note", "title": str(n), "text": "", "node": "", "by": "claude", "at": 1000 + n} for n in range(200))
        self.assertEqual(build.document(looks.change(film(), lines=lines))["seconds"], 20)
        doc = build.document(looks.empty())
        self.assertEqual((doc["seconds"], len(doc["frames"])), (10, 1))

    def test_only_what_brought_data_ends_green(self):
        last = {}
        for frame in build.document(film())["frames"]:
            last |= {id: one["state"] for id, one in frame["nodes"].items()}
        self.assertEqual({id for id, state in last.items() if state == "ok"}, set(ORDER))

    def test_a_try_that_failed_is_in_the_film(self):
        line = {"id": "x", "kind": "stage", "stage": "failed", "node": "shopify", "text": "", "by": "claude", "at": 1130}
        self.assertIn("failed", [frame["nodes"]["shopify"]["state"] for frame in build.document(looks.change(film(), lines=(*film().lines, line)))["frames"]
                                 if "shopify" in frame["nodes"]])


if __name__ == "__main__":
    import unittest
    unittest.main()
