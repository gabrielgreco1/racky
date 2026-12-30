"""Todo conector que vem com o Racky cumpre o mesmo padrão que ele cobra dos agentes."""
import unittest

from racky import model

try:
    from racky.connect import standard
except ImportError:  # clean.py ainda não existe
    standard = None


@unittest.skipIf(standard is None, "racky.clean is not here yet")
class LibraryTests(unittest.TestCase):
    def test_every_connector_follows_the_standard(self):
        for folder in sorted(p for p in model.LIBRARY.iterdir() if (p / "connector.json").is_file()):
            with self.subTest(folder.name):
                self.assertEqual([str(p) for p in standard.check(folder)], [])


if __name__ == "__main__":
    unittest.main()
