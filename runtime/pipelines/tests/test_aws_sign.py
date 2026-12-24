"""A assinatura da AWS contra os vetores públicos dela, e a credencial que vem de cada lugar."""

import json
import math
import os
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from racky.http import Request
from racky.places.aws import sign
from racky.places.aws.sign import Keys, Login
from racky.places.base import Command, SignInNeeded
from racky.ports import PlaceError
from tests.helpers import FakeServer

VECTORS = json.loads((Path(__file__).parent / "fakes" / "aws" / "sigv4.json").read_text("utf-8"))
# O que o nosso cliente nunca manda: o mesmo cabeçalho duas vezes, valor em várias linhas, e caminho com "..", "." ou "//" para arrumar.
NEVER_SENT = {"get-header-key-duplicate", "get-header-value-order", "get-header-value-multiline",
              "get-relative-normalized", "get-relative-relative-normalized",
              "get-slash-dot-slash-normalized", "get-slash-pointless-dot-normalized", "get-slashes-normalized", "get-slash-normalized"}


def signature(request: Request) -> str:
    return request.headers["authorization"].rpartition("Signature=")[2]


class PublicVectors(unittest.TestCase):
    def test_every_public_vector_we_can_send(self):
        keys = Keys(VECTORS["id"], VECTORS["secret"])
        at = datetime.fromisoformat(VECTORS["at"]).timestamp()
        done = 0
        for case in VECTORS["cases"]:
            if case["name"] in NEVER_SENT:
                continue
            with self.subTest(case["name"]):
                headers = {name.lower(): value for name, value in case["headers"] if name.lower() != "host"}
                if case["sign_body"]:
                    headers["x-amz-content-sha256"] = sign.hashlib.sha256(case["body"].encode()).hexdigest()
                request = Request(case["method"], "https://example.amazonaws.com" + case["path"], headers, case["body"].encode())
                sign.sign(request, Keys(keys.id, keys.secret, case["token"]), VECTORS["service"], VECTORS["region"], at)
                self.assertEqual(signature(request), case["signature"], case["canonical"])
                done += 1
        self.assertEqual(done, len(VECTORS["cases"]) - len(NEVER_SENT))

    def test_the_examples_of_the_s3_guide(self):
        keys = Keys("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
        at = datetime.fromisoformat("2013-05-24T00:00:00Z").timestamp()
        address = "https://examplebucket.s3.amazonaws.com/"
        store = {"date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"}
        for method, path, headers, body, expected in (
            ("GET", "test.txt", {"range": "bytes=0-9"}, b"", "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"),
            ("PUT", "test%24file.text", store, b"Welcome to Amazon S3.",
             "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"),
            ("GET", "?lifecycle", {}, b"", "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"),
            ("GET", "?max-keys=2&prefix=J", {}, b"", "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"),
        ):
            with self.subTest(path):
                request = Request(method, address + path, dict(headers), body)
                sign.sign(request, keys, "s3", "us-east-1", at)
                self.assertEqual(signature(request), expected)

    def test_what_a_proxy_may_change_is_not_signed(self):
        request = Request("GET", "http://127.0.0.1:5000/", {"user-agent": "Racky", "accept-encoding": "gzip", "x-amz-target": "A.B"}, b"")
        sign.sign(request, Keys("id", "secret", "token"), "sqs", "us-east-1", 1_798_027_200)
        self.assertIn("SignedHeaders=host;x-amz-date;x-amz-security-token;x-amz-target,", request.headers["authorization"])
        self.assertEqual(request.headers["host"], "127.0.0.1:5000")


class WhereTheKeysComeFrom(unittest.TestCase):
    def test_the_secret_never_shows(self):
        self.assertNotIn("hidden", repr(Keys("id", "hidden-secret", "hidden-token")))

    def test_a_function_reads_its_environment(self):
        given = {"AWS_ACCESS_KEY_ID": "ASIA1", "AWS_SECRET_ACCESS_KEY": "s", "AWS_SESSION_TOKEN": "t"}
        with mock.patch.dict(os.environ, given, clear=True):
            self.assertEqual(sign.inside().keys(), Keys("ASIA1", "s", "t", math.inf))
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(PlaceError, "AWS_ACCESS_KEY_ID is not set"):
            sign.inside().keys()

    def test_a_task_asks_its_own_address(self):
        answer = {"RoleArn": "arn:aws:iam::123456789012:role/task", "AccessKeyId": "ASIA2", "SecretAccessKey": "s", "Token": "t",
                  "Expiration": "2026-12-23T20:00:00Z"}
        with FakeServer(lambda seen: (200, answer) if seen.path == "/v2/credentials/abc" else (404, "")) as server, \
                mock.patch.object(sign, "_TASK", server.url), \
                mock.patch.dict(os.environ, {"AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/abc"}, clear=True):
            self.assertEqual(sign.inside().keys(), Keys("ASIA2", "s", "t", datetime.fromisoformat("2026-12-23T20:00:00Z").timestamp()))

    def test_the_official_program_gives_a_short_login(self):
        command = Command("aws")
        answer = {"Version": 1, "AccessKeyId": "ASIA3", "SecretAccessKey": "s", "SessionToken": "t",
                  "Expiration": "2026-12-23T20:00:00+00:00"}
        with mock.patch.object(command, "json", return_value=answer) as asked:
            keys = sign.on_this_mac(command, "work").keys()
        self.assertEqual((keys.id, keys.until), ("ASIA3", datetime.fromisoformat("2026-12-23T20:00:00+00:00").timestamp()))
        self.assertEqual(asked.call_args.args, ("configure", "export-credentials", "--profile", "work", "--format", "process"))

    def test_a_dead_login_says_which_command_opens_the_official_one(self):
        for script, expected in (("exit 255", ["aws", "login", "--profile", "work"]),
                                 ('[ "$3" = sso_session ] && echo acme && exit 0; exit 255', ["aws", "sso", "login", "--profile", "work"])):
            with self.subTest(expected):
                command = Command("aws")
                with mock.patch.object(command, "run", side_effect=_shell(script)), self.assertRaises(SignInNeeded) as caught:
                    sign.on_this_mac(command, "work").keys()
                self.assertEqual(caught.exception.command, expected)

    def test_a_login_is_kept_until_shortly_before_it_ends(self):
        clock = [1000.0]
        asked = []

        def fetch():
            asked.append(clock[0])
            return Keys(f"k{len(asked)}", "s", "t", clock[0] + 3600)
        login = Login(fetch)
        with mock.patch.object(sign.time, "time", lambda: clock[0]):
            threads = [threading.Thread(target=login.keys) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(asked, [1000.0])
            clock[0] += 3299
            self.assertEqual(login.keys().id, "k1")
            clock[0] += 2
            self.assertEqual(login.keys().id, "k2")


def _shell(script):
    """`Command.run` com um programa de mentira de uma linha."""
    import subprocess
    from racky.places.base import CommandFailed

    def run(*arguments, ok=(0,), **_):
        done = subprocess.run(["/bin/sh", "-c", script, "aws", *arguments], capture_output=True, text=True)
        if done.returncode not in ok:
            raise CommandFailed("aws", done.returncode, "The login is not valid")
        return done.stdout
    return run


if __name__ == "__main__":
    unittest.main()
