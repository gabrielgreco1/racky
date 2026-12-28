"""O que o pensador e o juiz têm de igual nas três nuvens: as pastas, o tempo, a frase do plano e quem abre o código de cada um."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from racky.control.views import agent
from racky.places import repair
from racky.ports import PlaceError
from tests.fakes.repair import standing_in
from tests.memory_place import Clock, Faults, MemoryFiles


def pipeline(**limits):
    return SimpleNamespace(limits=limits)


class Words(unittest.TestCase):
    def test_no_number_and_zero_are_off(self):
        limits = ({}, {"repair_usd_per_day": 0}, {"repair_usd_per_day": 2})
        self.assertEqual([repair.cap(pipeline(**one)) for one in limits], [0, 0, 2])

    def test_the_plan_says_the_most_it_can_cost(self):
        self.assertEqual(repair.promise(pipeline(repair_usd_per_day=2)),
                         "Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks.")
        self.assertIn("Up to US$ 2.50 a day", repair.promise(pipeline(repair_usd_per_day=2.5)))
        self.assertIn("Up to US$ 100 a day", repair.promise(pipeline(repair_usd_per_day=100)))

    def test_what_stops_a_fix_from_going_live_has_the_name_that_is_on_the_screen(self):
        self.assertIn(f'"{agent._auto_fix(SimpleNamespace(seen=None, link=SimpleNamespace(agent="claude")))["title"]}"', repair.ALONE)


class Folders(unittest.TestCase):
    """A tabela "Três papéis" da spec 08."""

    EVERY = ("repair/in/a.zip", "repair/tried/a/1.zip", "repair/verdict/a/1.json", "repair/done/a.json", "code/1.zip", "raw/1",
             "racky/deployment.json", "repair/in", "repair/other/a", "repair/in/../../code/1.zip")

    def setUp(self):
        self.files = MemoryFiles(Clock(), Faults())
        for key in self.EVERY:
            self.files.put(key, key.encode())

    def reaches(self, role):
        """O que o papel lê e o que grava, de tudo que há."""
        drawer, found = repair.Drawer(self.files, role), ([], [])
        for key in self.EVERY:
            tries = (lambda key=key: drawer.get(key), lambda key=key: drawer.put(key, b"", if_absent=True))
            for does, act in zip(found, tries, strict=True):
                try:
                    act()
                except PlaceError:
                    continue
                does.append(key)
        return found

    def test_each_role_has_only_its_folders(self):
        self.assertEqual(self.reaches("@think"),
                         (["repair/in/a.zip", "repair/tried/a/1.zip", "repair/verdict/a/1.json", "code/1.zip"],
                          ["repair/tried/a/1.zip", "repair/done/a.json", "code/1.zip"]))
        self.assertEqual(self.reaches("@judge"), (["repair/in/a.zip", "repair/tried/a/1.zip"], ["repair/verdict/a/1.json"]))

    def test_neither_writes_over_what_is_there(self):
        for role, key in (("@think", "code/1.zip"), ("@judge", "repair/verdict/a/1.json")):
            with self.assertRaisesRegex(PlaceError, "only creates files"):
                repair.Drawer(self.files, role).put(key, b"new")
            self.assertFalse(repair.Drawer(self.files, role).put(key, b"new", if_absent=True))
            self.assertEqual(self.files.get(key), key.encode())

    def test_none_of_them_lists_or_erases(self):
        for role in ("@think", "@judge"):
            drawer = repair.Drawer(self.files, role)
            for act in (lambda drawer=drawer: drawer.list("repair/in/"), lambda drawer=drawer: drawer.delete(["repair/in/a.zip"])):
                with self.assertRaises(PlaceError):
                    act()
        self.assertEqual(self.files.get("repair/in/a.zip"), b"repair/in/a.zip")

    def test_a_file_that_is_not_there_yet_and_one_written_once(self):
        drawer = repair.Drawer(self.files, "@think")
        self.assertIsNone(drawer.get("repair/verdict/a/2.json"))
        self.assertEqual([drawer.put("repair/tried/a/began", b"", if_absent=True) for _ in range(2)], [True, False])


class Run(unittest.TestCase):
    def test_each_role_opens_its_own_code_with_the_time_it_has(self):
        files, job = MemoryFiles(Clock(), Faults()), {"repair": "a", "round": 1, "usd": 1.5}
        with standing_in() as ran:
            repair.run("@think", files, job, 900, "endpoint")
            repair.run("@judge", files, job, 500)
        self.assertEqual(ran, [("think", "endpoint", {**job, "seconds": 900}), ("verdict", None, {**job, "seconds": 500})])
        self.assertNotIn("seconds", job)


if __name__ == "__main__":
    unittest.main()
