"""O evento de teste: o caminho inteiro, com o que já existe, sem deixar nada em lugar nenhum."""

from __future__ import annotations

import json
import unittest
from typing import Any

from racky.connect import auth
from tests.test_engine_world import AT, ORDERS, PEOPLE, World, box, check, source, step

ABOVE = [{"rule": "above", "field": "total", "value": 1000}]
ANA = {"headers": {"X-Type": "customers/update"}, "body": {"id": 1, "email": " Ana@X.com", "name": "ana", "total_spent": 5000}}
POST = {"connectors/post/connector.json": json.dumps({
    "racky": 1, "app": "post", "title": "Post", "logo": "post", "hosts": ["post.test"], "auth": {"provider": "test", "scopes": {}},
    "settings": [{"name": "text", "title": "Message"}], "writes": {"how": ["append"], "once": True}}),
    "connectors/post/connector.py": "def write(ctx, rows):\n    raise ValueError('nobody should call this')\n"}


def everything(world: World) -> Any:
    """Tudo que o lugar guarda, para comparar antes e depois."""
    return ({key: row.text for key, row in world.state.all.items()}, dict(world.place.files.all), dict(world.place.secrets.all),
            [one.text for one in world.place.queue.waiting])


class Trials(unittest.TestCase):
    def test_every_stage_with_before_and_after_and_nothing_left_behind(self):
        world = World(self, [*PEOPLE, box("alerts", "people", how="append", when=ABOVE)])
        before = everything(world)
        said = world.engine.test_event("shop", ANA)
        row = {"shop_id": "1", "email": "ana@x.com", "name": "Ana", "total": "5000.00", "customer_id": "c_test1"}
        self.assertEqual((said["rows"], said["trouble"]), ({"people": [row], "alerts": [row]}, None))
        stages = {stage["node"]: (stage["before"], stage["after"]) for stage in said["stages"]}
        self.assertEqual(list(stages), ["shop", "clean", "match", "people", "alerts"])
        self.assertEqual(stages["shop"][0], [ANA["body"]])
        self.assertEqual([stages[id][0][0].get("name") for id in stages], ["ana", "ana", "Ana", "Ana", "Ana"])
        self.assertEqual((stages["match"][0][0].get("customer_id"), stages["match"][1][0]["customer_id"]), (None, "c_test1"))
        self.assertEqual((stages["people"][1], stages["alerts"][1]), ([row], [row]))
        self.assertIn(("email", "Ana@X.com", "ana@x.com"), [(one["field"], one["before"], one["after"]) for one in said["changes"]])
        self.assertEqual((everything(world), world.box.rows("people"), world.code.did("write", "people")), (before, [], []))

    def test_two_clicks_give_the_same_answer_and_a_known_person_keeps_the_id(self):
        world = World(self, [*PEOPLE, box("alerts", "people", how="append", when=ABOVE)])
        self.assertEqual(world.engine.test_event("shop", ANA), world.engine.test_event("shop", ANA))
        world.send("chat", {"phone": "+5511987654321", "name": "Ana", "text": "hi"})
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321", "name": "Ana", "total_spent": 10})
        world.settle()
        [real], before = world.box.rows("people"), everything(world)
        said = world.engine.test_event("shop", ANA)
        self.assertEqual(said["rows"]["people"], [{**real, "total": "5000.00"}], "joined with the row that is already there")
        self.assertEqual((said, everything(world)), (world.engine.test_event("shop", ANA), before))

    def test_the_text_that_would_go_out_even_before_that_app_has_a_sign_in(self):
        late = {"late": {"from": "orders", "when": [{"rule": "one_of", "field": "status", "values": ["late"]}], "text": "{order_id} is late"},
                "odd": {"from": "orders", "when": [{"rule": "passed", "field": "note"}], "text": "{order_id} has passed"}}
        nodes = [*ORDERS, {"id": "say", "kind": "destination", "after": ["orders"], "connector": "post", "connection": "post-1", "how": "append",
                           "config": {"text": "{order_id} is {status}, {amount:money}"}}]
        world = World(self, nodes, files=POST, alerts=late, zone="UTC")
        said = world.engine.test_event("shop", {"headers": {"X-Type": "orders/create"}, "body": {"id": 7, "status": "late", "note": "soon", "amount": 1249.9}})
        self.assertEqual((said["texts"], said["trouble"]), ({"say": ["7 is late, 1,249.90"]}, None))
        self.assertEqual(said["alerts"], [{"alert": "late", "to": ["notice"], "text": "7 is late", "since": 0.0},
                                          {"alert": "odd", "to": ["notice"], "text": "7 has passed", "since": None, "wrong": 'note is "soon", not a date'}])

    def test_what_goes_wrong_says_why_and_leaves_no_incident(self):
        world = World(self, PEOPLE)
        before = everything(world)
        said = world.engine.test_event("shop", {**ANA, "body": {"email": "ana@x.com"}})
        self.assertEqual((said["trouble"]["title"], said["rows"]), ("Shop sent customers without shop_id", {}))
        self.assertEqual(everything(world), before)

    def test_a_paused_pipeline_over_its_limit_can_still_be_tested(self):
        world = World(self, ORDERS)
        world.engine.pause(True)
        said = world.engine.test_event("shop", {"headers": {"X-Type": "orders/create"}, "body": {"id": 7}})
        self.assertEqual(said["rows"], {"orders": [{"order_id": "7"}]})

    def test_a_whole_run_of_one_example(self):
        steps = {"steps.py": "def total(rows):\n    return [{'email': row['email'], 'plan': row['plan'].upper()} for row in rows]\n"}
        nodes = [source("sheet", start={}), source("other", "sheet", start={}), step("total", "sheet", "other"),
                 check("enough", "total", rules=[{"rule": "rows_at_least", "value": 1000}, {"rule": "present", "field": "email"}]),
                 box("plans", "enough", how="replace")]
        world = World(self, nodes, files=steps, mode="runs", schedule={"at": "06:00"}, zone="UTC")
        before, sample = everything(world), {"rows": [{"email": "Ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": "basic"}]}
        said = world.engine.test_event("sheet", sample)
        self.assertEqual((said["rows"], said["trouble"]), ({"plans": [{"email": "ana@x.com", "plan": "GOLD"}, {"email": "bia@x.com", "plan": "BASIC"}]}, None))
        self.assertEqual([(stage["node"], len(stage["before"]), len(stage["after"])) for stage in said["stages"]],
                         [("sheet", 2, 2), ("total", 2, 2), ("enough", 2, 2), ("plans", 2, 2)])
        self.assertEqual((said, everything(world), world.code.did("fetch", "other")), (world.engine.test_event("sheet", sample), before, []))
        self.assertEqual(world.engine.test_event("sheet", {"rows": [{"plan": "gold"}]})["trouble"]["title"], "Sheet sent rows without email")

    def test_a_renewed_token_is_kept_because_the_old_one_is_gone(self):
        """O rascunho vale para tudo, menos para o login: quem renova gasta o token de verdade."""
        world = World(self, [source("shop"), box("orders", "shop", key=["order_id"])])
        doc = {**auth.typed("key", "test", {"access_token": "t"}, AT)}
        world.place.secrets.put("one", doc)
        world.state.put("lock", "sign-in/one", {"until": 0, "used": "x"})
        from racky.engine.trial import Trial
        state = Trial(world.engine)._engine.place.state
        state.put("lock", "sign-in/one", {"until": 9, "used": "y"})
        self.assertEqual(world.state.dump("lock")["sign-in/one"], {"until": 9, "used": "y"})


if __name__ == "__main__":
    unittest.main()
