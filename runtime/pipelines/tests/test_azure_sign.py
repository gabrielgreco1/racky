"""De onde vem o token: a identidade do pipeline dentro da nuvem, o login da pessoa no Mac. O `az` aqui é um programa de mentira."""

from __future__ import annotations

import functools
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from racky.http import Client, Request
from racky.places.azure import sign
from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.ports import PlaceError, Unavailable
from tests.fakes.azure.cloud import FakeAzure, read
from tests.fakes.azure.wire import Answer


class TheSigner(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.given: list[str] = []

        def ask(resource):
            self.given.append(resource)
            return sign.Token(f"{resource}#{len(self.given)}", self.now + 3600)
        self.signer = sign.Signer(ask, lambda: self.now)

    def test_keeps_one_token_for_each_service_and_renews_before_it_ends(self):
        self.assertEqual([self.signer.token(sign.STORAGE), self.signer.token(sign.STORAGE)], [f"{sign.STORAGE}#1"] * 2)
        self.assertEqual(self.signer.token(sign.VAULT), f"{sign.VAULT}#2")
        self.now += 3600 - 301
        self.assertEqual(self.signer.token(sign.STORAGE), f"{sign.STORAGE}#1")
        self.now += 2
        self.assertEqual(self.signer.token(sign.STORAGE), f"{sign.STORAGE}#3")

    def test_many_threads_ask_once(self):
        workers = [threading.Thread(target=self.signer.token, args=(sign.STORAGE,)) for _ in range(20)]
        [worker.start() for worker in workers]
        [worker.join() for worker in workers]
        self.assertEqual(self.given, [sign.STORAGE])

    def test_signs_the_header_and_never_shows_the_value(self):
        request = Request("GET", "https://x.blob.core.windows.net/files/a", {}, b"")
        self.signer.bearer(sign.STORAGE)(request)
        self.assertEqual(request.headers, {"authorization": f"Bearer {sign.STORAGE}#1"})
        self.assertNotIn("hidden", repr(sign.Token("hidden", 1)))


class InsideTheCloud(unittest.TestCase):
    def setUp(self):
        self.cloud = FakeAzure()
        self.enterContext(self.cloud)
        self.enterContext(mock.patch.object(sign, "Client", functools.partial(Client, sleep=lambda seconds: None)))

    def test_asks_the_local_address_with_the_header_of_this_process(self):
        given = sign.managed(self.cloud.identity)(sign.VAULT)
        self.assertEqual(read(given.value)["aud"], sign.VAULT)
        self.assertGreater(given.expires, self.cloud.now() + 3600)
        asked = self.cloud.seen[0]
        self.assertEqual(asked.query, {
            "resource": sign.VAULT, "api-version": "2019-08-01", "client_id": self.cloud.identity["AZURE_CLIENT_ID"]})

    def test_a_refusal_is_final_and_a_stumble_is_not(self):
        wrong = {**self.cloud.identity, "AZURE_CLIENT_ID": "someone-else"}
        with self.assertRaisesRegex(PlaceError, r"did not give the pipeline a sign-in \(400\)") as said:
            sign.managed(wrong)(sign.VAULT)
        self.assertNotIsInstance(said.exception, Unavailable)
        with mock.patch.object(FakeAzure, "answer", return_value=Answer(500)), self.assertRaises(Unavailable):
            sign.managed(self.cloud.identity)(sign.VAULT)
        with self.assertRaisesRegex(Unavailable, "the connection was refused"):
            sign.managed({**self.cloud.identity, "IDENTITY_ENDPOINT": "http://127.0.0.1:9/token"})(sign.VAULT)


class OnTheMac(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.az = Command("az", {**sign.AZ, "PATH": f"{self.folder}:/usr/bin:/bin", "AZURE_CONFIG_DIR": str(self.folder / "config")})
        patch = mock.patch.dict(os.environ, {"PATH": f"{self.folder}:/usr/bin:/bin"})
        patch.start()
        self.addCleanup(patch.stop)

    def program(self, text):
        path = self.folder / "az"
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)

    def test_uses_the_sign_in_of_the_official_program(self):
        said = json.dumps({"accessToken": "a.b.c", "expires_on": 1798030000,
                           "expiresOn": "2026-12-23 21:00:00.000000", "tokenType": "Bearer"})
        self.program(f"cat <<'EOF'\n{said}\nEOF")
        given = sign.signed_in(self.az, "sub-1")(sign.STORAGE)
        self.assertEqual((given.value, given.expires), ("a.b.c", 1798030000.0))
        self.assertEqual(self.az.ran[0]["command"], ["az", "account", "get-access-token", "--resource", sign.STORAGE,
                                                     "--subscription", "sub-1", "--output", "json"])
        self.assertNotIn("a.b.c", json.dumps(self.az.ran))

    def test_an_old_sign_in_says_how_to_sign_in(self):
        for text in ("ERROR: Please run 'az login' to setup account.",
                     "ERROR: AADSTS700082: The refresh token has expired due to inactivity.\n"
                     "Interactive authentication is needed. Please run:\naz login"):
            self.program(f"cat >&2 <<'EOF'\n{text}\nEOF\nexit 1")
            with self.assertRaises(SignInNeeded) as said:
                sign.signed_in(self.az, "sub-1")(sign.STORAGE)
            self.assertEqual((said.exception.command, str(said.exception)), (["az", "login"], "Sign in to Azure again."))

    def test_another_problem_is_not_a_sign_in_problem(self):
        self.program("echo 'ERROR: The subscription was not found.' >&2; exit 3")
        with self.assertRaisesRegex(CommandFailed, "The subscription was not found"):
            sign.signed_in(self.az, "sub-1")(sign.STORAGE)

    def test_the_program_never_asks_never_installs_and_sends_no_statistics(self):
        self.program('printf \'{"telemetry": "%s", "extension": "%s", "config": "%s"}\' "$AZURE_CORE_COLLECT_TELEMETRY" '
                     '"$AZURE_EXTENSION_USE_DYNAMIC_INSTALL" "$AZURE_CONFIG_DIR"')
        self.assertEqual(sign.ask_az(self.az, "version"), {"telemetry": "no", "extension": "no", "config": str(self.folder / "config")})


if __name__ == "__main__":
    unittest.main()
