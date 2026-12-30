"""O pacote que vai para a nuvem: igual para o mesmo conteúdo, e nunca com uma chave dentro."""
import tempfile
import unittest
from pathlib import Path

from racky.model import Pipeline
from racky.places import package

PRIVATE = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIE"


class PackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "pipeline.json").write_text("{}")
        self.pipeline = Pipeline("daily-orders", "aws", "live", (), folder=self.folder)

    def test_the_same_folder_gives_the_same_package(self):
        one, two = (package.files(self.pipeline, "aws") for _ in range(2))
        self.assertEqual((package.digest(one), package.pack(one)), (package.digest(two), package.pack(two)))
        (self.folder / "steps.py").write_text("x = 1")
        self.assertNotEqual(package.digest(package.files(self.pipeline, "aws")), package.digest(one))

    def test_a_key_never_leaves_this_mac(self):
        for name, text in (("service-account.json", "{}"), ("client_secret_1234.json", "{}"), ("credentials.json", "{}"), ("id_ed25519", "x"), ("AuthKey.p8", "x"), ("keys/store.p12", "x"),
                           (".npmrc", "x"), ("steps/clean.py", f'KEY = """{PRIVATE}"""'), ("google.json", '{"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----x"}'), ("ca.pem", PRIVATE)):
            file = self.folder / name
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
            with self.subTest(name), self.assertRaisesRegex(ValueError, "looks like a key"):
                package.files(self.pipeline, "aws")
            file.unlink()

    def test_code_that_python_reads_and_the_person_does_not_is_never_frozen(self):
        """Em UTF-7 o que aparece como comentário é uma linha de código."""
        (self.folder / "steps").mkdir()
        for first in ("# -*- coding: utf-7 -*-", "#!/usr/bin/env python\n# vim: set fileencoding=raw_unicode_escape :", "# coding: nothing-like-this"):
            (self.folder / "steps/clean.py").write_text(f"{first}\nx = 1  # rounds the total +AAo-import os\n")
            with self.subTest(first), self.assertRaisesRegex(ValueError, "steps/clean.py is not written in UTF-8"):
                package.files(self.pipeline, "aws")
        (self.folder / "steps/clean.py").write_text("# coding: utf-8\nx = 1\n")
        self.assertIn("pipeline/steps/clean.py", package.files(self.pipeline, "aws"))

    def test_what_only_looks_a_bit_like_one_goes(self):
        for name, text in (("ca.pem", "-----BEGIN CERTIFICATE-----"), ("steps/credentials.py", "x = 1"), ("samples/accounts.json", "{}"), ("identity.py", "x = 1")):
            file = self.folder / name
            file.parent.mkdir(exist_ok=True)
            file.write_text(text)
        self.assertTrue({"pipeline/ca.pem", "pipeline/steps/credentials.py", "pipeline/samples/accounts.json", "pipeline/identity.py"} <= set(package.files(self.pipeline, "aws")))

    def test_what_stays_here(self):
        for name in (".env", ".env.local", ".git/config", "tests/orders.json"):
            (self.folder / name).parent.mkdir(exist_ok=True)
            (self.folder / name).write_text("SECRET=1")
        (self.folder / "link").symlink_to("/etc/hosts")
        found = package.files(self.pipeline, "aws")
        self.assertEqual([name for name in found if name.startswith("pipeline/")], ["pipeline/pipeline.json"])
        self.assertFalse([name for name in found if name.startswith(("racky/control/", "racky/library/", "racky/places/gcp/"))])
        self.assertIn("racky/engine/core.py", found)


if __name__ == "__main__":
    unittest.main()
