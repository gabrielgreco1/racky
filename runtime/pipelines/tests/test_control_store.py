"""O que o serviço guarda: volta igual, sobrevive a uma queda no meio, e nome nenhum sai da pasta."""
import contextlib
import errno
import json
import os
import stat
import tempfile
import threading
import unittest
import unittest.mock
from dataclasses import replace
from pathlib import Path

from racky.control import store as kept
from racky.control.server import Problem
from racky.control.store import Change, Link, Planned, Repair, Shelf, Store, Version, save
from racky.places.base import Account, Deployment, Item, Plan

ACCOUNT = Account("aws", "123456789012", "acme-data", "ana", "us-east-1", "acme")
PLAN = Plan("aws", "daily-orders", ACCOUNT, "us-east-1", "abc123abc123", (Item("aws_lambda", "Lambda", "racky-run", "Runs the 4 steps", public=True), Item("aws_s3", "S3", "racky-files", "Rows", "keep", keeps=True)),
            "Under US$ 1 a month", ("One warning",), files={"pipeline.yaml": "a: 1"}, facts={"stack": "racky"}, code="f" * 64)
MADE = Deployment("aws", "daily-orders", ACCOUNT, "us-east-1", "abc", 5.0, "https://x.example", {"bucket": "b"}, "creating", ({"kind": "aws_s3", "name": "b", "state": "made"},), "f" * 64)
CHANGE = Change("c-00000001", "fix", "Fix", "Prices moved", "claude", 5.0, "a" * 64, "b" * 64, "hotels", tested=({"text": "ok", "state": "ok"},))


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = [1000.0]
        self.store = Store(Path(folder.name) / "pipelines", now=lambda: self.clock[0])
        self.shelf = self.store.add("daily-orders", Link("/work/daily-orders", asked="Every order from the shop"))


class KeptTests(StoreCase):
    def test_everything_comes_back_equal(self):
        again = Store(self.store.root).of("daily-orders")
        self.assertEqual((again.link.asked, again.link.created, again.link.agent), ("Every order from the shop", 1000.0, "claude"))
        self.assertIsNone(again.deployment)
        self.shelf.deployment = MADE
        self.assertEqual(again.deployment, MADE)
        self.shelf.deployment = None
        self.assertIsNone(again.deployment)
        planned = Planned(self.shelf.new_id("p"), PLAN, 5.0, "agent", rows={"racky-run": "doing"}, undoes=("Undoes the fix of Dec 23",), keep_data=True, missing=("shop",))
        change = Change(self.shelf.new_id("c"), "fix", "Fix", "Prices moved", "claude", 5.0, "a" * 64, "b" * 64, "hotels", tested=({"text": "ok", "state": "ok"},), files=({"file": "a.py", "note": "", "lines": []},))
        repair = Repair(self.shelf.new_id("r"), "i-1", "hotels", "codex", 5.0, round=2)
        for thing, read in ((planned, again.plan), (change, again.change), (repair, again.repair)):
            self.shelf.keep(thing)
            self.assertEqual(read(thing.id), thing)
        self.assertEqual(again.plan(planned.id).plan.hash, PLAN.hash, "the hash the person approves must survive the disk")
        self.assertEqual(([p.id for p in again.plans], [c.id for c in again.changes], [r.id for r in again.repairs]), ([planned.id], [change.id], [repair.id]))

    def test_the_newest_comes_first(self):
        ids = []
        for at in (10.0, 9999.0, 1_798_000_000.0):
            self.clock[0] = at
            ids.append(self.shelf.new_id("c"))
            self.shelf.keep(Change(ids[-1], "change", "", "", "claude", at, "", ""))
        self.assertEqual([change.id for change in self.shelf.changes], ids[::-1])

    def test_the_newest_comes_first_also_inside_the_same_millisecond(self):
        ids = [self.shelf.new_id("p") for _ in range(50)]
        self.assertEqual(ids, sorted(ids), "the plan on the screen is the first of the list")

    def test_what_changed_on_the_disk_is_seen(self):
        """A leitura guardada nunca responde pelo arquivo de antes."""
        other = Store(self.store.root).of("daily-orders")
        for n in range(20):
            self.shelf.keep(replace(CHANGE, title=f"Fix {n}"))
            self.shelf.deployment = replace(MADE, version=str(n))
            self.shelf.log("note", title=str(n))
            self.assertEqual((other.changes[0].title, other.deployment.version, other.lines("build.jsonl")[-1]["title"]), (f"Fix {n}", str(n), str(n)))
        (self.shelf.folder / "build.jsonl").write_text('{"title": "another file"}\n')
        self.assertEqual(other.lines("build.jsonl"), [{"title": "another file"}])
        (self.shelf.folder / "build.jsonl").unlink()
        (self.shelf.folder / "changes" / "c-00000001.json").unlink()
        self.assertEqual((other.lines("build.jsonl"), other.changes), ([], []))

    def test_versions_get_their_number_even_from_many_threads(self):
        threads = [threading.Thread(target=self.shelf.add_version, args=(Version(0, "v", "s", 1.0, "app", "x"),)) for _ in range(20)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual([version.number for version in self.shelf.versions], list(range(1, 21)))

    def test_positions_and_choices_add_up(self):
        self.shelf.move("a", 1, 2)
        self.shelf.move("b", 3, 4)
        self.shelf.choose(claude={"a": {"runs": "function", "why": "short"}})
        self.shelf.choose(mine={"a": {"runs": "job", "why": ""}})
        self.assertEqual(self.shelf.positions, {"a": [1, 2], "b": [3, 4]})
        self.assertEqual((self.shelf.choice["claude"]["a"]["runs"], self.shelf.choice["mine"]["a"]["runs"], self.shelf.choice["account"]), ("function", "job", None))


class Dies:
    """Um processo que morre na chamada `at` ao disco, com metade da escrita já feita."""

    CALLS = ("open", "write", "replace", "rename", "unlink", "mkdir", "rmdir", "close")

    def __init__(self, at):
        self.left = at
        self.real = {name: getattr(os, name) for name in self.CALLS}

    def __enter__(self):
        for name in self.CALLS:
            setattr(os, name, self.call(name))

    def __exit__(self, *_):
        for name, real in self.real.items():
            setattr(os, name, real)

    def call(self, name):
        def run(*args, **more):
            self.left -= 1
            if self.left < 0:
                if name == "write":
                    self.real["write"](args[0], bytes(args[1])[:len(args[1]) // 2])
                os._exit(9)
            return self.real[name](*args, **more)
        return run


class KilledTests(unittest.TestCase):
    """O serviço morre em cada chamada ao disco de uma vida inteira. O que sobra é o de antes ou o de depois daquele passo, nunca outra coisa."""

    LIFE = (lambda s: s.add("daily-orders", Link("/work/daily-orders", asked="Every order, in São Paulo", created=1.0)),
            lambda s: s.of("daily-orders").log("note", title="São Paulo, ação"),
            lambda s: s.of("daily-orders").keep(Planned("p-00000001", PLAN, 5.0, "person")),
            lambda s: setattr(s.of("daily-orders"), "deployment", replace(MADE, things=({"name": "b", "state": "making"},))),
            lambda s: setattr(s.of("daily-orders"), "deployment", MADE),
            lambda s: s.of("daily-orders").keep(Planned("p-00000001", PLAN, 5.0, "person", state="done")),
            lambda s: s.of("daily-orders").add_version(Version(0, "abc", "f" * 64, 5.0, "app", "Olá")),
            lambda s: s.of("daily-orders").who("app", "approved"),
            lambda s: s.of("daily-orders").keep(CHANGE),
            lambda s: s.of("daily-orders").keep(Repair("r-00000001", "i-1", "hotels", "codex", 5.0)),
            lambda s: s.of("daily-orders").move("clean", 3, 4),
            lambda s: s.of("daily-orders").choose(account={"id": "1"}),
            lambda s: setattr(s.of("daily-orders"), "deployment", None),
            lambda s: s.forget("daily-orders"),
            lambda s: s.add("daily-orders", Link("/work/other", asked="Another one", created=2.0)))

    def seen(self, root):
        """Tudo que as telas leriam."""
        house = Store(root)
        found = {}
        for name in house.names():
            shelf = house.of(name)
            found[name] = (shelf.link, shelf.deployment, shelf.plans, shelf.changes, shelf.repairs, shelf.versions, shelf.positions, shelf.choice,
                           [line["title"] for line in shelf.lines("build.jsonl")], [line["did"] for line in shelf.lines("who.jsonl")])
        return found

    def live(self, root, steps, at=10**9, said=None):
        house = Store(root, now=lambda: 1000.0)
        with Dies(at):
            for step in self.LIFE[:steps]:
                step(house)
                said and said()

    def test_killed_at_every_call(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(kept, "_sync"):   # morrer não apaga a memória do disco: não espera por ele
            after = []
            for steps in range(len(self.LIFE) + 1):
                root = Path(folder) / f"whole-{steps}"
                self.live(root, steps)
                after.append(self.seen(root))
            for at in range(10**6):
                root, (heard, tell) = Path(folder) / f"cut-{at}", os.pipe()
                child = os.fork()
                if not child:
                    self.live(root, len(self.LIFE), at, lambda: os.writev(tell, [b"."]))
                    os._exit(0)
                os.close(tell)
                _, how = os.waitpid(child, 0)
                with os.fdopen(heard, "rb") as pipe:
                    done = len(pipe.read())
                self.assertIn(self.seen(root), after[done:done + 2], f"killed in call {at}, after {done} steps")
                if not how:
                    break
            self.assertGreater(at, 70, "the calls to the disk are not being counted")
            self.assertFalse([one.name for one in root.iterdir() if one.name.startswith(".")])


class CrashTests(StoreCase):
    def test_a_letter_cut_in_half_loses_only_its_line(self):
        """Metade de um "ã" não é UTF-8: o registro inteiro deixaria de abrir, e com ele toda tela do pipeline."""
        self.shelf.log("note", title="one")
        with (self.shelf.folder / "build.jsonl").open("ab") as file:
            file.write('{"title": "São'.encode()[:-2])
        self.shelf.log("note", title="three")
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["one", "three"])
        self.assertEqual([line["title"] for line in Store(self.store.root).of("daily-orders").lines("build.jsonl")], ["one", "three"])

    def test_a_record_of_what_was_created_is_never_taken_for_nothing(self):
        """Lido como "nada criado", a pessoa pagaria por algo que a tela diz que não existe."""
        self.shelf.deployment = MADE
        file = self.shelf.folder / "deployment.json"
        whole = file.read_bytes()
        for cut in (*range(0, len(whole), 7), len(whole) - 1):
            file.write_bytes(whole[:cut])
            self.assertEqual(self.shelf.deployment, MADE, f"cut at {cut}")
        for junk in (b"\x00" * 400, b"[]", b"5", b'{"place": "aws"}', b"[" * 200_000):
            file.write_bytes(junk)
            self.assertEqual(Store(self.store.root).of("daily-orders").deployment, MADE, junk[:10])
        for one in self.shelf.folder.glob("deployment*"):
            one.write_bytes(b"\x00" * 400)
        with self.assertRaisesRegex(Problem, "cannot read its record of what it created for daily-orders"):
            self.shelf.deployment
        self.shelf.deployment = MADE
        self.assertEqual(self.shelf.deployment, MADE, "bringing it here again writes the record again")

    def test_one_broken_file_does_not_close_the_others(self):
        self.shelf.keep(CHANGE)
        self.shelf.keep(replace(CHANGE, id="c-00000002"))
        self.shelf.keep(Planned("p-00000001", PLAN, 5.0, "person"))
        self.shelf.keep(Repair("r-00000001", "i-1", "hotels", "codex", 5.0))
        self.shelf.keep(Repair("r-00000002", "i-1", "hotels", "codex", 5.0))
        self.shelf.add_version(Version(0, "abc", "f" * 64, 5.0, "app", "First"))
        self.shelf.move("a", 1, 2)
        for junk in (b"", b"\x00\x00", b"[]", b"7", b'{"id": 3}', "ã".encode()[:1], b"null"):
            for name in ("link.json", "view.json", "choice.json", "changes/c-00000001.json", "plans/p-00000001.json", "repairs/r-00000001.json"):
                (self.shelf.folder / name).write_bytes(junk)
            with (self.shelf.folder / "versions.jsonl").open("ab") as file:
                file.write(junk + b"\n")
            with self.subTest(junk):
                shelf = Store(self.store.root).of("daily-orders")
                self.assertEqual((shelf.link.folder, [c.id for c in shelf.changes], shelf.plans, [r.id for r in shelf.repairs]), ("", ["c-00000002"], [], ["r-00000002"]))
                self.assertEqual((shelf.positions if junk != b'{"id": 3}' else {}, shelf.choice["mine"], [v.why for v in shelf.versions]), ({}, {}, ["First"]))
                self.assertRaisesRegex(Problem, "not here any more", shelf.change, "c-00000001")
        self.assertEqual(self.shelf.add_version(Version(0, "abc", "f" * 64, 5.0, "app", "Second")).number, 2)

    def test_files_of_a_newer_racky_still_open(self):
        """Quem voltou para uma versão antiga do app não perde a tela: o que ela não conhece fica de fora."""
        planned = Planned("p-00000001", PLAN, 5.0, "person")
        self.shelf.deployment = MADE
        for thing in (planned, CHANGE, Repair("r-00000001", "i-1", "hotels", "codex", 5.0)):
            self.shelf.keep(thing)
        self.shelf.add_version(Version(0, "abc", "f" * 64, 5.0, "app", "First"))

        def newer(value):
            return {**{name: newer(one) for name, one in value.items()}, "from_tomorrow": 1} if isinstance(value, dict) else value
        for file in self.shelf.folder.rglob("*.json*"):
            data = [json.loads(line) for line in file.read_text().splitlines()] if file.suffix == ".jsonl" else [json.loads(file.read_text())]
            file.write_text("\n".join(json.dumps(newer(one)) for one in data))
        shelf = Store(self.store.root).of("daily-orders")
        self.assertEqual((shelf.link.asked, shelf.deployment.account, shelf.changes[0].title, shelf.repairs[0].agent, shelf.versions[0].why), ("Every order from the shop", ACCOUNT, "Fix", "codex", "First"))
        self.assertEqual((shelf.plan("p-00000001").plan.items, shelf.plan("p-00000001").plan.cost), (PLAN.items, PLAN.cost))

    def test_half_an_emoji_does_not_stop_a_note(self):
        """Quem corta texto em JavaScript manda metade de um emoji, e ela não cabe em UTF-8."""
        self.shelf.log("note", title="Done \ud83d")
        self.shelf.keep(replace(CHANGE, title="Fix \ud83d"))
        self.assertEqual((self.shelf.lines("build.jsonl")[0]["title"], self.shelf.changes[0].title), ("Done ?", "Fix ?"))

    def test_a_full_disk_says_so_and_keeps_what_there_was(self):
        self.shelf.deployment = MADE
        self.shelf.log("note", title="one")
        full = OSError(errno.ENOSPC, "No space left on device")
        real = os.write
        with unittest.mock.patch("os.write", side_effect=lambda file, data: real(file, data[:9])):
            self.shelf.log("note", title="written in small pieces")
        with unittest.mock.patch.object(kept, "_sync", side_effect=full), self.assertRaisesRegex(Problem, "no space left"):
            kept.save(self.shelf.pack("plans", "p-0123456789ab"), b"a frozen plan")
        self.assertFalse(self.shelf.pack("plans", "p-0123456789ab").exists())
        with unittest.mock.patch("os.write", side_effect=[4, full]), self.assertRaisesRegex(Problem, "no space left"):
            self.shelf.add_version(Version(0, "abc", "f" * 64, 5.0, "app", "Lost"))
        with unittest.mock.patch.object(kept, "_sync", side_effect=full), self.assertRaisesRegex(Problem, "no space left"):
            self.shelf.deployment = replace(MADE, version="new")
        self.assertEqual((self.shelf.deployment, self.shelf.versions), (MADE, []))
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["one", "written in small pieces"])
        self.assertEqual([file.name for file in self.shelf.folder.iterdir() if file.name.startswith(".")], [])

    def test_a_new_file_reaches_the_disk_before_it_takes_the_place_of_the_old_one(self):
        """Uma queda de luz depois da troca de nome acharia um arquivo vazio."""
        done = []
        real = os.replace
        with unittest.mock.patch.object(kept, "_sync", side_effect=lambda handle: done.append(os.fstat(handle).st_size)), \
                unittest.mock.patch("os.replace", side_effect=lambda a, b: (done.append("replace"), real(a, b))):
            save(self.shelf.folder / "x.json", b"12345")
        self.assertEqual(done, [5, "replace"])
    def test_a_line_cut_in_the_middle_loses_only_itself(self):
        self.shelf.log("note", title="one")
        with (self.shelf.folder / "build.jsonl").open("ab") as file:
            file.write(b'{"id": "m-2", "title": "cu')
        self.shelf.log("note", title="three")
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["one", "three"])

    def test_a_line_break_inside_a_text_is_not_a_new_line(self):
        self.shelf.log("note", title="a\nb\u2028c")
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["a\nb\u2028c"])

    def test_a_failed_write_keeps_the_old_file_and_no_leftover(self):
        file = self.shelf.folder / "x.json"
        save(file, b"old")
        with unittest.mock.patch("os.replace", side_effect=OSError("disk full")):
            self.assertRaises(OSError, save, file, b"new")
        self.assertEqual((file.read_bytes(), [f.name for f in self.shelf.folder.iterdir() if f.name.startswith(".")]), (b"old", []))

    def test_a_broken_document_counts_as_missing(self):
        (self.shelf.folder / "choice.json").write_text("{")
        self.assertEqual(self.shelf.choice, {"claude": {}, "mine": {}, "account": None})


class TogetherTests(StoreCase):
    def all_at_once(self, count, work):
        """`count` threads na mesma linha de partida. Devolve o que cada uma disse, ou o erro."""
        start, said = threading.Barrier(count), []

        def run(n):
            start.wait()
            try:
                said.append(work(n))
            except Problem as no:
                said.append(no)
        threads = [threading.Thread(target=run, args=(n,)) for n in range(count)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        return said

    def test_thirty_threads_on_one_pipeline_lose_nothing(self):
        def work(n):
            self.shelf.log("note", title=str(n))
            self.shelf.who("app", str(n))
            self.shelf.move(f"node-{n}", n, n)
            self.shelf.keep(replace(CHANGE, id=self.shelf.new_id("c"), title=str(n)))
            return self.shelf.add_version(Version(0, "v", "s", 1.0, "app", str(n))).number
        self.assertEqual(sorted(self.all_at_once(30, work)), list(range(1, 31)))
        every = {str(n) for n in range(30)}
        self.assertEqual(({line["title"] for line in self.shelf.lines("build.jsonl")}, {line["did"] for line in self.shelf.lines("who.jsonl")}), (every, every))
        self.assertEqual(({change.title for change in self.shelf.changes}, len(self.shelf.positions)), (every, 30))

    def test_thirty_people_want_the_same_name(self):
        said = self.all_at_once(30, lambda n: self.store.add("hotel-prices", Link(f"/work/{n}")))
        won = [one for one in said if not isinstance(one, Problem)]
        self.assertEqual((len(won), {no.status for no in said if isinstance(no, Problem)}), (1, {409}))
        self.assertEqual(sum(not isinstance(one, Problem) for one in self.all_at_once(30, lambda n: self.store.forget("hotel-prices"))), 1)
        said = self.all_at_once(30, lambda n: self.store.add(f"pipe-{n}", Link(f"/work/{n}")).name)
        self.assertEqual(self.store.names(), sorted(["daily-orders", *said]))

    def test_who_reads_never_sees_a_gap(self):
        """A tela lê quatro vezes por segundo enquanto a criação grava antes e depois de cada recurso."""
        over, wrong = threading.Event(), []
        self.shelf.deployment = MADE

        def read():
            while not over.is_set():
                if self.shelf.deployment is None or not self.shelf.link.folder:
                    wrong.append("gone")
        readers = [threading.Thread(target=read) for _ in range(4)]
        [reader.start() for reader in readers]
        for n in range(60):
            self.shelf.deployment = replace(MADE, version=str(n))
            self.shelf.link = replace(self.shelf.link, session=str(n))
        over.set()
        [reader.join() for reader in readers]
        self.assertEqual(wrong, [])


class SafeTests(StoreCase):
    def test_only_the_person_can_open(self):
        self.shelf.log("note", title="x")
        self.shelf.choose(account={"id": "1"})
        for file in self.shelf.folder.rglob("*"):
            self.assertEqual(stat.S_IMODE(os.stat(file).st_mode) & 0o077, 0, file)
        self.assertEqual(stat.S_IMODE(os.stat(self.shelf.folder).st_mode), 0o700)

    def test_no_name_leaves_the_folder(self):
        for name in ("..", "../x", "a/b", "", "A", "daily-orders/", "daily-orders\n", ".hidden", "x" * 60):
            with self.subTest(name):
                self.assertRaises(Problem, self.store.of, name)
                self.assertRaises(Problem, self.store.add, name, Link("/x"))
        for id in ("../link", "p-../../x", "p-1", "", "p-abc123/..", "p-ABCDEF123"):
            for read in (self.shelf.plan, self.shelf.change, self.shelf.repair):
                self.assertRaises(Problem, read, id)
            self.assertRaises(Problem, self.shelf.pack, "plans", id)

    def test_a_name_that_only_looks_the_same_is_told_apart(self):
        with self.assertRaises(Problem) as no:
            self.store.of("d\u0430ily-orders")
        self.assertEqual(no.exception.text, "There is no pipeline called d\\u0430ily-orders.")
        with self.assertRaises(Problem) as no:
            self.store.of("daily\u202eorders" + "x" * 200)
        self.assertTrue(no.exception.text.isascii() and len(no.exception.text) < 90, no.exception.text)

    def test_no_pipeline_takes_a_folder_of_racky(self):
        """`runtime` é a cópia do serviço que está rodando: esquecer um pipeline com esse nome a apagaria."""
        for name in ("runtime", "locks", "tmp", "data", "connections"):
            with self.subTest(name), self.assertRaisesRegex(Problem, "Racky uses the name"):
                self.store.add(name, Link("/x"))
        self.assertEqual(self.store.names(), ["daily-orders"])

    def test_what_still_costs_money_is_not_forgotten(self):
        self.shelf.deployment = MADE
        with self.assertRaisesRegex(Problem, "still exists in AWS"):
            self.store.forget("daily-orders")
        self.assertEqual(self.store.of("daily-orders").deployment, MADE)
        (self.shelf.folder / "link.json").unlink()                  # alguém apagou à mão: quem volta com o nome acha o que está criado
        self.assertEqual(self.store.add("daily-orders", Link("/work/again")).deployment, MADE)

    def test_what_exists_in_another_place_is_not_forgotten_either(self):
        self.shelf.others = [MADE]
        with self.assertRaisesRegex(Problem, "still exists in AWS"):
            self.store.forget("daily-orders")
        (self.shelf.folder / "others.json").write_text("{")
        self.assertRaises(Problem, lambda: self.shelf.others)
        self.assertRaises(Problem, self.store.forget, "daily-orders")

    def test_racky_closed_at_any_point_of_a_change_of_place(self):
        """Os dois estão sempre no registro, e um só vale."""
        new = replace(MADE, place="gcp", region="us-central1")
        write = Shelf.write
        for left in range(5):
            with self.subTest(writes=left):
                self.shelf.deployment, self.shelf.others = MADE, [new]
                self.writes = left

                def dying(shelf, name, data):
                    if not self.writes:
                        raise KeyboardInterrupt
                    self.writes -= 1
                    write(shelf, name, data)
                with unittest.mock.patch.object(Shelf, "write", dying), contextlib.suppress(KeyboardInterrupt):
                    self.shelf.moved(new)
                there = [self.shelf.deployment, *self.shelf.others]
                self.assertEqual(sorted(one.place for one in there), ["aws", "gcp"])
        self.assertEqual((self.shelf.deployment, self.shelf.others), (new, (MADE,)))

    def test_a_new_pipeline_has_nothing_of_an_old_one_with_its_name(self):
        old = self.shelf
        old.keep(CHANGE)
        self.store.forget("daily-orders")
        old.log("fact", title="The one who removed it was still writing")
        new = self.store.add("daily-orders", Link("/work/new"))
        self.assertEqual((new.changes, new.lines("build.jsonl"), new.versions, new.link.folder), ([], [], [], "/work/new"))

    def test_a_folder_that_is_a_link_leaves_and_the_other_side_stays(self):
        there = self.store.root.parent / "other disk"
        os.rename(self.shelf.folder, there)
        self.shelf.folder.symlink_to(there)
        self.shelf.keep(CHANGE)
        self.assertEqual(self.store.of("daily-orders").changes, [CHANGE])
        self.store.forget("daily-orders")
        self.assertEqual((self.store.names(), os.path.lexists(self.shelf.folder), (there / "link.json").exists()), ([], False, True))

    def test_a_folder_that_disappears(self):
        os.rename(self.shelf.folder, self.store.root.parent / "elsewhere")
        self.assertEqual(self.store.names(), [])
        for read in (lambda: self.store.of("daily-orders"), lambda: self.shelf.link, lambda: self.store.forget("daily-orders")):
            with self.assertRaises(Problem) as no:
                read()
            self.assertEqual(no.exception.status, 404)
        self.assertEqual((self.shelf.deployment, self.shelf.plans, self.shelf.repairs, self.shelf.lines("build.jsonl")), (None, [], [], []))

    def test_one_name_one_pipeline(self):
        self.assertRaises(Problem, self.store.add, "daily-orders", Link("/other"))
        self.assertEqual(self.store.names(), ["daily-orders"])
        self.store.forget("daily-orders")
        self.assertEqual((self.store.names(), self.shelf.folder.exists()), ([], False))
        self.assertRaises(Problem, self.store.of, "daily-orders")

    def test_the_file_says_nothing_strange(self):
        self.assertEqual(json.loads((self.shelf.folder / "link.json").read_text())["folder"], "/work/daily-orders")


if __name__ == "__main__":
    unittest.main()
