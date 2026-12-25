"""Como o motor começa num lugar: o que um passo morto deixou no disco não fica para o próximo processo."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from racky.engine import start
from racky.engine.hands import SCRATCH


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.disk = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.disk)))

    def left(self, name: str, minutes: float) -> Path:
        folder = self.disk / name
        folder.mkdir()
        (folder / "page.html").write_bytes(b"x" * 1000)
        then = time.time() - minutes * 60
        os.utime(folder, (then, then))
        return folder

    def test_only_what_a_dead_step_left_is_cleared(self):
        dead, working, other = self.left(f"{SCRATCH}dead", 16), self.left(f"{SCRATCH}now", 14), self.left("racky-code", 500)
        start.sweep()
        self.assertEqual([one.exists() for one in (dead, working, other)], [False, True, True])

    def test_two_processes_may_start_together(self):
        self.left(f"{SCRATCH}dead", 60)
        stat = Path.stat

        def gone(path: Path, **how: bool) -> os.stat_result:
            if path.name.startswith(SCRATCH):  # o outro apagou entre a lista e a pergunta
                raise FileNotFoundError(path)
            return stat(path, **how)
        with mock.patch.object(Path, "stat", gone):
            start.sweep()
        start.sweep()
        self.assertEqual(list(self.disk.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
