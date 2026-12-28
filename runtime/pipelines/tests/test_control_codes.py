"""A forma dos códigos de verdade contra a história inventada."""

from __future__ import annotations

import unittest

from racky.control import codes

SHOP = [{"_table": "orders", "order_id": str(5700 + n), "customer": f"Ana {'x' * n}", "items": [{"sku": f"BK-{1000 + n}", "quantity": n}]} for n in range(20)]
CARRIER = [{"_table": "shipments", "order_id": f"NW-00{5000 + n}", "status": "Entregue"} for n in range(20)]
STORY = {"shop": {"orders": [{"order_id": "NW-1001", "items": [{"sku": "BK-1012", "quantity": 2}]}]}, "carrier": {"shipments": [{"order_id": "NW-1001"}]}}


class Codes(unittest.TestCase):
    known = {"shop": codes.of(SHOP), "carrier": codes.of(CARRIER)}

    def test_the_form_of_a_code(self):
        for text, form in (("5743", "9"), ("NW-005743", "A-0"), ("NW-5743", "A-9"), ("0", "9"), ("ab12", "a9"), ("#Ab 1", "#Aa 9"), ("2026-12-28", "9-9-9")):
            with self.subTest(text):
                self.assertEqual(codes.form(text), form)

    def test_what_real_rows_teach(self):
        self.assertEqual(self.known["shop"], {"orders.order_id": {"forms": ["9"], "like": "5700"}, "orders.items.sku": {"forms": ["A-9"], "like": "BK-1000"},
                                              "orders.items.quantity": {"forms": ["9"], "like": "0"}})
        self.assertEqual(self.known["carrier"], {"shipments.order_id": {"forms": ["A-0"], "like": "NW-005000"}})   # "Entregue" não é código

    def test_few_rows_or_no_steady_form_teach_nothing(self):
        random = [{"_table": "t", "id": id} for id in ("a1b2", "9f-3", "77ab8c", "Q1", "z-9-z", "1.2.3x", "00aa1", "b", "c3PO")]
        self.assertEqual((codes.of(SHOP[:4]), codes.of(random)), ({}, {}))

    def test_a_story_that_joins_what_is_not_equal(self):
        [said] = codes.apart(STORY, self.known)
        self.assertEqual(said, 'The story joins orders.order_id of shop with shipments.order_id of carrier, both "NW-1001". The real ones are not equal: shop sends '
                               '"5700" and carrier sends "NW-005000". Write each one in the story as its app sends it, and make the step turn both into the same '
                               'code.')

    def test_a_story_that_is_like_the_real_ones(self):
        stories = {"each as its app": {**STORY, "shop": {"orders": [{"order_id": 1001}]}}, "only one side was read": STORY, "equal forms": STORY,
                   "short numbers": {"shop": {"orders": [{"order_id": 12}]}, "carrier": {"shipments": [{"order_id": 12}]}}, "not a story": [], "half": {"shop": 3}}
        known = {"only one side was read": {"shop": self.known["shop"]}, "equal forms": {**self.known, "shop": {"orders.order_id": {"forms": ["9", "A-0"], "like": "1"}}}}
        for name, story in stories.items():
            with self.subTest(name):
                self.assertEqual(codes.apart(story, known.get(name, self.known)), [])


if __name__ == "__main__":
    unittest.main()
