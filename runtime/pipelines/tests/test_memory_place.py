import unittest

from racky.ports import ABSENT, Files, Jobs, PlaceError, Queue, Secrets, State, Unavailable
from tests.memory_place import Crash, memory_place
from tests.ports_contract import PortsContract


class MemoryPlaceTests(PortsContract, unittest.TestCase):
    def setUp(self):
        self.made = memory_place(jobs=True)

    def place(self):
        return self.made

    def wait(self, seconds):
        self.made.clock.pass_time(seconds)

    def test_is_a_place(self):
        for port, kind in ((self.made.files, Files), (self.made.state, State), (self.made.queue, Queue), (self.made.secrets, Secrets), (self.made.jobs, Jobs)):
            self.assertIsInstance(port, kind)


class FaultTests(unittest.TestCase):
    def setUp(self):
        self.place = memory_place()
        self.state, self.faults = self.place.state, self.place.faults

    def test_the_second_call_fails(self):
        self.faults.fail_call(2)
        self.state.put("a", "1", {})
        with self.assertRaises(Unavailable):
            self.state.put("a", "2", {})
        self.state.put("a", "3", {})
        self.assertEqual(list(self.state.dump("a")), ["1", "3"])

    def test_the_process_dies_right_after_a_write(self):
        self.faults.crash_after(write=2)
        self.state.put("a", "1", {})
        self.state.get("a", "1")
        with self.assertRaises(Crash):
            self.state.put("a", "2", {})
        with self.assertRaises(Crash):  # nem um `finally` consegue gravar depois
            self.state.put("a", "3", {})
        self.faults.restart()
        self.assertEqual([d.key for d in self.state.list("a")], ["1", "2"])

    def test_the_process_dies_right_before_a_write(self):
        self.faults.crash_before(write=1)
        with self.assertRaises(Crash):
            self.place.files.put("a", b"")
        self.faults.restart()
        self.assertIsNone(self.place.files.get("a"))

    def test_a_write_works_but_the_answer_is_lost(self):
        self.faults.lose_answer(write=1)
        with self.assertRaises(Unavailable):
            self.state.put("a", "1", {"n": 1}, expect=ABSENT)
        self.assertEqual(self.state.get("a", "1").data, {"n": 1})

    def test_a_message_arrives_twice(self):
        queue = self.place.queue
        queue.repeat = lambda: True
        queue.send([{"n": 1}])
        first = queue.receive(1, 60)[0]
        second = queue.receive(1, 60)[0]
        self.assertEqual((first.body, second.deliveries), (second.body, 2))
        queue.ack(first)  # o recibo da primeira entrega já não vale
        self.assertEqual(queue.depth().waiting, 1)
        queue.ack(second)
        self.assertEqual(queue.depth().waiting, 0)

    def test_gives_up_after_too_many_deliveries(self):
        queue = self.place.queue
        queue.limit = 2
        queue.send([{"n": 1}])
        for _ in range(3):
            queue.receive(1, 10)
            self.place.clock.pass_time(11)
        self.assertEqual((queue.depth().waiting, queue.depth().dead, queue.dead(5)[0].body), (0, 1, {"n": 1}))
        self.assertEqual((queue.redrive(5), queue.depth().waiting), (1, 1))

    def test_refuses_what_a_real_place_would_refuse(self):
        for wrong in (lambda: self.state.put("a", "x y", {}), lambda: self.state.put("a", "k" * 513, {}), lambda: self.state.put("a", "", {}),
                      lambda: self.state.put("a", "big", {"t": "x" * 400_000}), lambda: self.place.files.put("a\nb", b"")):
            with self.assertRaises(PlaceError):
                wrong()
        self.state.add("a", "count", {"n": 1})
        with self.assertRaises(PlaceError):
            self.state.put("a", "count", {"n": 1})


if __name__ == "__main__":
    unittest.main()
