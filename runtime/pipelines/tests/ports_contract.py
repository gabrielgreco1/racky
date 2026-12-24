"""O que TODO lugar tem que cumprir. Cada lugar cria uma classe de teste que herda `PortsContract` e devolve o `Place` dele em `place()`.

Não é um teste sozinho (o nome não começa com test_). Rode com o serviço de mentira do lugar, ou com o emulador em `tests/live/`.
"""

from __future__ import annotations

import threading
import time

from racky.ports import ABSENT, ANY, Conflict, Place, newest_first_key


class PortsContract:
    """`wait(seconds)`: como passar o tempo neste lugar (relógio de mentira ou espera de verdade)."""

    small_lease = 2  # segundos

    def place(self) -> Place:
        raise NotImplementedError

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)

    # Files -----------------------------------------------------------------------------------------------------------------------
    def test_files_put_get_and_only_if_absent(self):
        files = self.place().files
        self.assertIsNone(files.get("raw/none.json"))
        self.assertTrue(files.put("raw/shop/a b=1.json", b"one", if_absent=True, type="application/json"))
        self.assertFalse(files.put("raw/shop/a b=1.json", b"two", if_absent=True))
        self.assertEqual(files.get("raw/shop/a b=1.json"), b"one")
        self.assertTrue(files.put("raw/shop/a b=1.json", b"\x00\xff" * 1000))
        self.assertEqual(files.get("raw/shop/a b=1.json"), b"\x00\xff" * 1000)
        files.put("raw/empty", b"")
        self.assertEqual(files.get("raw/empty"), b"")

    def test_files_list_in_order_and_delete(self):
        files = self.place().files
        for name in ("stage/c/2", "stage/c/10", "stage/c/1", "stage/d/1"):
            files.put(name, name.encode())
        self.assertEqual([f.key for f in files.list("stage/c/")], ["stage/c/1", "stage/c/10", "stage/c/2"])
        self.assertEqual([f.key for f in files.list("stage/c/", after="stage/c/1", limit=1)], ["stage/c/10"])
        self.assertEqual(files.list("stage/c/")[0].size, 9)
        self.assertLess(abs(files.list("stage/c/")[0].modified - time.time()), 120)
        files.delete(["stage/c/1", "stage/c/never"])
        self.assertEqual([f.key for f in files.list("stage/c/")], ["stage/c/10", "stage/c/2"])
        self.assertEqual(files.list("nothing/"), [])

    # State -----------------------------------------------------------------------------------------------------------------------
    def test_state_versions(self):
        state = self.place().state
        self.assertIsNone(state.get("row:customers", "ana@example.com"))
        data = {"name": "Ana Ção", "n": 1, "deep": {"a": [1, None, True, "x"]}, "price": "249.90", "empty": ""}
        first = state.put("row:customers", "ana@example.com", data, expect=ABSENT)
        self.assertEqual(state.get("row:customers", "ana@example.com").data, data)
        self.assertEqual(state.get("row:customers", "ana@example.com").version, first)
        with self.assertRaises(Conflict):
            state.put("row:customers", "ana@example.com", {}, expect=ABSENT)
        second = state.put("row:customers", "ana@example.com", {"n": 2}, expect=first)
        self.assertNotEqual(first, second)
        with self.assertRaises(Conflict):
            state.put("row:customers", "ana@example.com", {"n": 3}, expect=first)
        with self.assertRaises(Conflict):
            state.delete("row:customers", "ana@example.com", expect=first)
        self.assertEqual(state.get("row:customers", "ana@example.com").data, {"n": 2})
        state.put("row:customers", "ana@example.com", {"n": 4}, expect=ANY)
        state.delete("row:customers", "ana@example.com")
        state.delete("row:customers", "ana@example.com")
        self.assertIsNone(state.get("row:customers", "ana@example.com"))
        with self.assertRaises(Conflict):
            state.put("row:customers", "ana@example.com", {"n": 5}, expect=second)

    def test_state_adds_without_losing(self):
        state = self.place().state
        self.assertEqual(state.add("count", "day:2026-12-23", {"events": 1, "rows": 3}), {"events": 1, "rows": 3})
        errors = []

        def many():
            try:
                for _ in range(10):
                    state.add("count", "day:2026-12-23", {"events": 1, "held": 1})
            except Exception as error:
                errors.append(error)
        workers = [threading.Thread(target=many) for _ in range(4)]
        [w.start() for w in workers]
        [w.join() for w in workers]
        self.assertEqual(errors, [])
        self.assertEqual(state.get("count", "day:2026-12-23").data, {"events": 41, "rows": 3, "held": 40})

    def test_state_one_winner(self):
        state = self.place().state
        won = []

        def grab(who):
            try:
                state.put("lock", "flush", {"owner": who}, expect=ABSENT)
                won.append(who)
            except Conflict:
                pass
        workers = [threading.Thread(target=grab, args=(i,)) for i in range(6)]
        [w.start() for w in workers]
        [w.join() for w in workers]
        self.assertEqual(len(won), 1)
        self.assertEqual(state.get("lock", "flush").data, {"owner": won[0]})

    def test_state_list_newest_first(self):
        state = self.place().state
        now = 1798027200.0
        for i in range(5):
            state.put("feed", newest_first_key(now + i, f"e{i}"), {"i": i})
        state.put("feeds", "other", {"i": 9})
        got = state.list("feed", limit=3)
        self.assertEqual([d.data["i"] for d in got], [4, 3, 2])
        self.assertEqual([d.data["i"] for d in state.list("feed", after=got[-1].key)], [1, 0])
        self.assertEqual([d.data["i"] for d in state.list("feed", until=newest_first_key(now + 3, "e3"))], [4, 3])
        self.assertEqual(state.list("nothing"), [])

    def test_state_things_expire(self):
        state = self.place().state
        state.put("slot", "daily@1", {"a": 1}, ttl=1)
        state.put("slot", "daily@2", {"a": 2}, ttl=3600)
        self.assertEqual(state.get("slot", "daily@1").data, {"a": 1})
        self.wait(2.1)
        self.assertIsNone(state.get("slot", "daily@1"))
        self.assertEqual([d.key for d in state.list("slot")], ["daily@2"])
        state.put("slot", "daily@1", {"a": 3}, expect=ABSENT)
        state.tidy(time.time())
        self.assertEqual(state.get("slot", "daily@1").data, {"a": 3})

    # Queue -----------------------------------------------------------------------------------------------------------------------
    def test_queue_gives_each_message_once_until_the_lease_ends(self):
        queue = self.place().queue
        queue.send([{"t": "event", "n": i} for i in range(3)])
        got = self.drain(queue, 3)
        self.assertEqual(sorted(m.body["n"] for m in got), [0, 1, 2])
        self.assertEqual({m.deliveries for m in got}, {1})
        self.assertEqual(queue.receive(10, self.small_lease), [])
        queue.ack(got[0])
        queue.ack(got[1])
        self.wait(self.small_lease + 0.5)
        again = self.drain(queue, 1)
        self.assertEqual([m.body["n"] for m in again], [got[2].body["n"]])
        self.assertEqual(again[0].deliveries, 2)
        queue.ack(again[0])
        self.assertEqual(queue.depth().waiting + queue.depth().working, 0)

    def test_queue_retry_and_delay(self):
        queue = self.place().queue
        queue.send([{"n": 1}], delay=2)
        self.assertEqual(queue.receive(10, 30), [])
        self.wait(2.2)
        got = self.drain(queue, 1, lease=30)
        queue.retry(got[0], 1)
        self.assertEqual(queue.receive(10, 30), [])
        self.wait(1.2)
        again = self.drain(queue, 1, lease=30)
        self.assertEqual(again[0].body, {"n": 1})
        queue.ack(again[0])

    def test_queue_counts_what_was_put_back_too(self):
        """O motor desiste por esta conta: um lugar que recomeça do 1 a cada `retry` deixaria a mesma mensagem dando voltas para sempre."""
        queue = self.place().queue
        queue.send([{"n": 1}])
        seen = []
        for _ in range(11):
            [message] = self.drain(queue, 1, lease=30)
            seen.append(message.deliveries)
            queue.retry(message, 0)
        self.assertEqual(seen, list(range(1, 12)))

    def test_queue_carries_big_messages(self):
        queue = self.place().queue
        big = {"t": "event", "body": "ã" * 400_000}
        queue.send([big, {"n": 1}])
        got = {len(m.body): m for m in self.drain(queue, 2, lease=30)}
        self.assertEqual(got[2].body, big)
        for message in got.values():
            queue.ack(message)

    def drain(self, queue, count, lease=None):
        """Uma fila de verdade pode entregar em partes."""
        got, tries = [], 0
        while len(got) < count and tries < 20:
            got += queue.receive(count - len(got), lease or self.small_lease)
            tries += 1
        self.assertEqual(len(got), count)
        return got

    # Secrets ---------------------------------------------------------------------------------------------------------------------
    def test_secrets(self):
        secrets = self.place().secrets
        self.assertIsNone(secrets.get("nobody"))
        secrets.put("google-acme", {"access_token": "a", "refresh_token": "r" * 2000, "expires_at": 1798027200})
        self.assertEqual(secrets.get("google-acme")["refresh_token"], "r" * 2000)
        secrets.put("google-acme", {"access_token": "b"})
        self.assertEqual(secrets.get("google-acme"), {"access_token": "b"})
        big = {"cookies": [{"name": f"c{i}", "value": f"{i:04d}" + "ã" * 95} for i in range(270)]}  # um login de navegador: uns 60 KB
        secrets.put("site-acme", big)
        self.assertEqual(secrets.get("site-acme"), big)
