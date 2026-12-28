"""O desenho: nada em cima de nada, tudo dentro da tela, e as telas aprovadas no lugar exato em que foram aprovadas."""
import itertools
import random
import unittest

from fixtures import build_views
from racky.control.views import layout


def overlaps(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


class CanvasCase(unittest.TestCase):
    def sound(self, canvas):
        width, height = canvas["size"]
        for node in canvas["nodes"]:
            self.assertTrue(node["x"] >= 0 and node["y"] >= 0 and node["x"] + node["w"] <= width and node["y"] + node["h"] <= height, node["id"])
        for a, b in itertools.combinations(canvas["nodes"], 2):
            self.assertFalse(overlaps(a, b), f"{a['id']} is over {b['id']}")
        ids = [node["id"] for node in canvas["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        for wire in canvas["wires"]:
            self.assertTrue(bool(wire["path"]) != bool(wire["curve"]), wire["id"])
            for end in ("from", "to"):
                self.assertIn(wire[end], [None, *ids])


class ApprovedTests(CanvasCase):
    def at(self, canvas, *ids):
        nodes = {n["id"]: n for n in canvas["nodes"]}
        return {i: (nodes[i]["x"], nodes[i]["y"], nodes[i]["w"], nodes[i]["h"]) for i in ids}

    def test_live_screen(self):
        canvas = build_views.customer_canvas()
        self.sound(canvas)
        self.assertEqual(canvas["size"], [776, 420])
        self.assertEqual(self.at(canvas, "shopify", "calendar", "carrier", "service:asked", "clean", "join", "customers", "slack", "add"), {
            "shopify": (19, 46, 48, 48), "calendar": (235, 46, 48, 48), "carrier": (19, 334, 48, 48), "service:asked": (320, 168, 178, 92), "clean": (548, 24, 212, 99),
            "join": (548, 144, 212, 85), "customers": (548, 250, 212, 83), "slack": (548, 354, 212, 50), "add": (80, 334, 203, 48)})

    def test_run_screen_without_moves_is_close_to_the_approved_one(self):
        document = build_views.hotel("review")
        self.sound(document["canvas"])
        roles = {"start": "start", "hotels": "source", "exchange-rates": "source", "clean-prices": "step", "prices-look-right": "check", "postgres": "destination", "archive": "destination"}
        nodes = [{**{k: v for k, v in n.items() if k not in "xywh"}, "role": roles[n["id"]]} for n in document["canvas"]["nodes"] if n["id"] in roles]
        links = [(w["from"], w["to"]) for w in document["canvas"]["wires"] if w["to"] != "add"]
        free = layout.steps(nodes, links, ghost=build_views.ghost("Add a step"))
        self.sound(free)
        self.assertFalse(next(w for w in free["wires"] if w["to"] == "add")["ports"])       # na imagem, nada na ponta de "Add a step"
        for before, after in zip(document["canvas"]["nodes"], free["nodes"]):
            self.assertEqual((before["x"], before["w"], before["h"]), (after["x"], after["w"], after["h"]), before["id"])
            self.assertLessEqual(abs(before["y"] - after["y"]), 24, before["id"])

    def test_where_screen(self):
        canvas = build_views.hotel_where()["canvas"]
        self.sound(canvas)
        self.assertEqual(self.at(canvas, "start", "hotels", "prices-look-right", "postgres", "archive"), {
            "start": (150, 10, 160, 46), "hotels": (150, 182, 160, 62), "prices-look-right": (686, 182, 160, 62), "postgres": (507, 377, 160, 62), "archive": (686, 377, 160, 62)})
        self.assertEqual([lane["empty"] and lane["empty"]["x"] for lane in canvas["lanes"]], [None, 507, None, 150, None])

    def test_files_are_up_to_date(self):
        for name in build_views.DOCS:
            with self.subTest(name):
                self.assertEqual((build_views.OUT / f"{name}.json").read_text("utf-8"), build_views.text(name), "run: python3 -m fixtures.build_views")


class AnySizeTests(CanvasCase):
    def test_live_with_any_number_of_apps(self):
        for counts in ((1, 0, 0), (6, 7, 1), (14, 15, 2), (27, 28, 3), (60, 2, 9), (3, 0, 0)):
            with self.subTest(counts):
                groups = [layout.Group(f"g{i}", {"icon": "clock"}, "T", [build_views.tile(f"a{i}_{n}", "x", "X", "X", random.choice(["ok", "building", "idle", "needs_you"])) for n in range(count)],
                                       build_views.service(f"s{i}", ("x", "A", "a"), ("x", "B", "b"))) for i, count in enumerate(counts) if count]
                cards = [build_views.card(f"c{i}", {"icon": "clock"}, "C", "c") for i in range(sum(counts) % 9 + 1)]
                canvas = layout.live(groups, cards, [(a["id"], b["id"]) for a, b in itertools.pairwise(cards)], build_views.ghost("Add an app"))
                self.sound(canvas)
                self.assertEqual(sum(n["shape"] == "tile" for n in canvas["nodes"]), sum(counts))   # nenhum app fica fora da tela

    def test_lines_outside_the_column_do_not_share_a_rail(self):
        cards = [build_views.card(i, {"icon": "clock"}, "C", "c") for i in "abcdef"]
        canvas = layout.live([], cards, [("a", "c"), ("b", "d"), ("c", "f"), ("e", "f")])
        rails = {w["id"]: w["path"][1][3] for w in canvas["wires"] if len(w["path"]) > 2}
        self.assertEqual(len({rails["a:c"], rails["b:d"]}), 2)
        self.sound(canvas)

    def test_a_line_to_a_column_a_little_higher_never_turns_back(self):
        for port in range(80, 121):
            path = layout._to_column(100, port)
            heights = [part[-1] for part in path]
            self.assertEqual(heights, sorted(heights, reverse=port < 100), port)

    def test_nothing_runs_into_a_step_being_fixed(self):
        for state, flows in (("running", True), ("fixing", False), ("failed", False)):
            a, b = (build_views.card(id, {"icon": "clock"}, "C", "c", state=one, role=role) for id, one, role in (("a", "ok", "source"), ("b", state, "step")))
            wires = layout.steps([a, b], [("a", "b")])["wires"]
            self.assertEqual(next(one for one in wires if one["to"] == "b")["flow"], flows, state)

    def test_steps_with_any_graph(self):
        for seed in range(200):
            rng = random.Random(seed)
            nodes = [build_views.card("start", {"icon": "clock"}, "S", "s", role="start")]
            links = []
            for i in range(rng.randint(1, 12)):
                role = "source" if i == 0 else rng.choice(["source", "step", "check", "destination"])
                node = build_views.card(f"n{i}", {"icon": "clock"}, "N", "n", role=role)
                above = ["start"] if role == "source" else rng.sample([n["id"] for n in nodes[1:]], rng.randint(1, min(3, len(nodes) - 1)))
                links += [(a, node["id"]) for a in above]
                nodes.append(node)
            with self.subTest(seed):
                canvas = layout.steps(nodes, links, ghost=build_views.ghost("Add a step"))
                self.sound(canvas)
                left = {n["id"]: n["x"] for n in canvas["nodes"]}
                self.assertTrue(all(left[a] <= left[b] for a, b in links), "a line goes backwards")

    def test_where_with_many_steps(self):
        lanes = [{"id": i, "mark": {}, "title": i, "text": ""} for i in ("clock", "function", "job", "data")]
        steps = [build_views.card(f"s{i}", {}, "S", "s", lane="job" if i % 3 else "function") for i in range(11)]
        self.sound(layout.where(lanes, build_views.card("start", {}, "D", "d"), steps, [build_views.card("d", {}, "D", "d")], [("start", "s0"), ("s0", "s5"), ("s5", "d")]))


if __name__ == "__main__":
    unittest.main()
