"""A nossa assinatura contra a do botocore, a biblioteca oficial da AWS: chaves do S3 com letras estranhas, perguntas e login curto."""

import json
import unittest
import urllib.parse
from datetime import datetime

from racky.http import Client, Request
from racky.places.aws.sign import Keys, sign
from tests.fakes.aws import live

KEYS = ["plain", "raw/shop/a b=1.json", "ação/São Paulo", "a+b", "a&b=c", "100%", "x%20y", "日本/🙂", "a//b", "a/./b/../c", "~tilde-_.",
        "(1)*!'", "@:,;$", 'quote"\\', "queue/0a1b.json", "tab\there", "#hash?question", " lead and trail ", "[x]{y}^`|<>"]
LISTS = [{"Prefix": "raw/shop/", "StartAfter": "raw/shop/a b=1.json", "MaxKeys": 5},
         {"Prefix": "ação+&=/", "ContinuationToken": "1/abc+def=="}]
OURS = [{"list-type": "2", "prefix": "raw/shop/", "start-after": "raw/shop/a b=1.json", "max-keys": "5"},
        {"list-type": "2", "prefix": "ação+&=/", "continuation-token": "1/abc+def=="}]
HOST = "https://racky-test-1.s3.us-east-1.amazonaws.com/"

# O botocore monta e assina de verdade; só o envio é trocado por uma resposta pronta.
OFFICIAL = """
import io, json, sys, botocore.session, botocore.awsrequest, botocore.auth, botocore.config, botocore.credentials
given, caught = json.load(sys.stdin), []
who = {"region_name": "us-east-1", "aws_access_key_id": given["id"], "aws_secret_access_key": given["secret"],
       "aws_session_token": given["token"]}
style = {"addressing_style": "virtual", "payload_signing_enabled": True, "us_east_1_regional_endpoint": "regional"}
s3 = botocore.session.get_session().create_client(
    "s3", config=botocore.config.Config(s3=style, request_checksum_calculation="when_required"), **who)
class Raw(io.BytesIO):
    def stream(self, *_, **__): yield self.read()
def stop(request, **_):
    caught.append(request)
    return botocore.awsrequest.AWSResponse(request.url, 200, {}, Raw(b"<ListBucketResult></ListBucketResult>"))
s3.meta.events.register("before-send.s3", stop)
for key in given["keys"]:
    s3.put_object(Bucket="racky-test-1", Key=key, Body=b"body", IfNoneMatch="*")
for ask in given["lists"]:
    s3.list_objects_v2(Bucket="racky-test-1", **ask)
keys = botocore.credentials.Credentials(given["id"], given["secret"], given["token"])
for service, path in (("sqs", "/"), ("lambda", "/2015-03-31/functions/arn%3Aaws%3Alambda%3Aus-east-1%3A1%3Afunction%3Ax/invocations")):
    request = botocore.awsrequest.AWSRequest("POST", f"https://{service}.us-east-1.amazonaws.com{path}", data=b"{}",
                                             headers={"content-type": "application/x-amz-json-1.0", "x-amz-target": "AmazonSQS.X"})
    botocore.auth.SigV4Auth(keys, service, "us-east-1").add_auth(request)
    caught.append(request.prepare())
text = lambda value: value.decode() if isinstance(value, bytes) else value
print(json.dumps([{"method": one.method, "url": one.url, "headers": {name: text(value) for name, value in one.headers.items()}}
                  for one in caught]))
"""


@unittest.skipIf(live.missing(), live.missing())
class AgainstBotocore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = Keys("ASIAFAKE", "fake/secret+key", "fake/token+with/signs==")
        given = {"id": cls.keys.id, "secret": cls.keys.secret, "token": cls.keys.token, "keys": KEYS, "lists": LISTS}
        cls.official = json.loads(live.python(OFFICIAL, json.dumps(given), live.BOTOCORE))

    def test_we_write_the_same_address(self):
        self.assertEqual([one["url"] for one in self.official[:len(KEYS)]], [HOST + urllib.parse.quote(key) for key in KEYS])
        for one, query in zip(self.official[len(KEYS):], OURS):  # a ordem das perguntas não importa: a assinatura as põe em ordem
            theirs = sorted(pair for pair in one["url"].partition("?")[2].split("&") if not pair.startswith("encoding-type"))
            self.assertEqual(theirs, sorted(Client()._address(HOST, query).partition("?")[2].split("&")))

    def test_we_sign_the_same(self):
        self.assertEqual(len(self.official), len(KEYS) + len(LISTS) + 2)
        for one in self.official:
            with self.subTest(one["url"]):
                headers = {name.lower(): value for name, value in one["headers"].items()}
                theirs = headers.pop("authorization")
                scope, names, _ = (part.partition("=")[2] for part in theirs.removeprefix("AWS4-HMAC-SHA256 ").split(", "))
                service = scope.split("/")[3]
                at = datetime.strptime(headers["x-amz-date"] + "+0000", "%Y%m%dT%H%M%SZ%z").timestamp()
                body = b"body" if one["method"] == "PUT" else b"{}" if one["method"] == "POST" else b""
                signed = {name: headers[name] for name in names.split(";") if name != "host"}
                request = Request(one["method"], one["url"], signed, body)
                sign(request, self.keys, service, "us-east-1", at)
                self.assertEqual(request.headers["authorization"], theirs)


if __name__ == "__main__":
    unittest.main()
