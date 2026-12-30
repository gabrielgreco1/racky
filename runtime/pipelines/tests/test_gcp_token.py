"""O token de cada pedido ao Google: o da conta de serviço, pelos metadados, e o do login da pessoa, pelo `gcloud`."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from racky import http, model
from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.places.gcp import entry
from racky.places.gcp.api import _QUOTA, _SERVICES, Google
from racky.places.gcp.names import names
from racky.places.gcp.token import Token, of_person, of_service
from racky.ports import Unavailable
from tests.fakes.gcp import shop
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION, FakeGoogle
from tests.fakes.gcp.wire import Raw, Wire, Wrong


def signed(token):
    """O que um pedido leva."""
    request = http.Request("GET", "https://storage.googleapis.com/", {}, b"")
    token(request)
    return request.headers["authorization"]


class OfTheService(unittest.TestCase):
    def setUp(self):
        self.cloud = self.enterContext(FakeGoogle())
        self.token = of_service(self.cloud.addresses()["metadata"], self.cloud.now)

    def test_it_is_asked_once_and_again_before_it_ends(self):
        self.assertEqual([signed(self.token), signed(self.token)], ["Bearer ya29.of-the-service"] * 2)
        self.cloud.tokens.append("ya29.newer")
        self.cloud.pass_time(3350)  # faltam 249 segundos
        self.assertEqual(signed(self.token), "Bearer ya29.of-the-service")
        self.cloud.pass_time(20)
        self.assertEqual(signed(self.token), "Bearer ya29.newer")
        self.assertEqual(len(self.cloud.seen), 2)

    def test_no_identity_is_a_problem_that_may_pass(self):
        with mock.patch.object(http.time, "sleep"), mock.patch.object(self.cloud, "_metadata", side_effect=Wrong(503, "UNAVAILABLE", "not yet")):
            with self.assertRaisesRegex(Unavailable, "Google Cloud did not give this pipeline its identity"):
                signed(self.token)
        self.assertEqual(signed(self.token), "Bearer ya29.of-the-service")


class OfThePerson(unittest.TestCase):
    def setUp(self):
        self.ran, self.now, self.answer = [], 1000.0, lambda: "ya29.of-the-person\n"
        self.command = Command("gcloud")
        self.enterContext(mock.patch.object(Command, "run", lambda _, *arguments, **options: self.ran.append((arguments, options)) or self.answer()))
        self.token = of_person(self.command, "ana@acme.com", lambda: self.now)

    def test_it_says_who_and_never_waits_for_a_question(self):
        self.assertEqual([signed(self.token), signed(self.token)], ["Bearer ya29.of-the-person"] * 2)
        self.assertEqual(self.ran, [(("auth", "print-access-token", "ana@acme.com", "--quiet"), {})])
        self.now += 241
        signed(self.token)
        self.assertEqual(len(self.ran), 2)

    def test_every_way_to_be_signed_out(self):
        for said in ("ERROR: (gcloud.auth.print-access-token) You do not currently have an active account selected.\nPlease run:\n\n  $ gcloud auth login",
                     "ERROR: (gcloud.auth.print-access-token) There was a problem refreshing your current auth tokens: Reauthentication failed.",
                     "ERROR: (gcloud.projects.list) ('invalid_grant: Bad Request', {'error': 'invalid_grant'})"):
            self.answer = mock.Mock(side_effect=CommandFailed("gcloud", 1, said))
            with self.assertRaises(SignInNeeded) as needed:
                signed(self.token)
            self.assertEqual(needed.exception.command, ["gcloud", "auth", "login"])

    def test_another_problem_is_said_as_it_is(self):
        self.answer = mock.Mock(side_effect=CommandFailed("gcloud", 1, "ERROR: gcloud crashed (OSError): No space left on device"))
        with self.assertRaisesRegex(CommandFailed, "No space left on device"):
            signed(self.token)


class Asking(unittest.TestCase):
    def setUp(self):
        self.wire = self.enterContext(Wire(lambda asked: (asked.path, Raw(b"{}", "application/json"))))
        self.addresses = {name: f"{self.wire.url}/{name}" for name in _SERVICES}

    def test_only_who_needs_it_is_told_which_project_pays(self):
        """Com o login da pessoa estes serviços recusam sem o projeto. Os outros recusariam com ele, se ainda não estivessem ligados."""
        google = Google(Token(lambda: ("x", 60)), self.addresses, PROJECT)
        self.addCleanup(google.close)
        for service in _SERVICES:
            google.call(service, "GET", "x")
        told = {asked.path.split("/")[1]: asked.headers.get("x-goog-user-project") for _, asked in self.wire.seen}
        self.assertEqual(told, {service: PROJECT if service in _QUOTA else None for service in _SERVICES})

    def test_the_account_of_the_pipeline_never_asks_what_it_cannot_see(self):
        cloud = self.enterContext(FakeGoogle())
        with tempfile.TemporaryDirectory() as folder:
            pipeline = model.load(shop.folder(Path(folder, "x")))
        env = {"RACKY_PIPELINE": pipeline.name, "RACKY_VERSION": "1", "RACKY_NAMES": json.dumps(names(pipeline, PROJECT, NUMBER, REGION)),
               "RACKY_ADDRESSES": json.dumps(cloud.addresses())}
        for role in ("receive", "work", "job"):
            here = entry.place(role, env)
            self.addCleanup(here.files._google.close)
            self.assertEqual((here.queue.depth().dead, here.info["version"], here.pipeline), (0, "1", "hotel-prices"))
        self.assertFalse([asked for _, asked in cloud.seen if asked.path.startswith("/monitoring") or "x-goog-user-project" in asked.headers])


if __name__ == "__main__":
    unittest.main()
