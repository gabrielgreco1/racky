"""Prova de webhook: os exemplos publicados por cada app, e tudo que tem que ser recusado.

De onde vem cada assinatura esperada: GitHub, Slack, HubSpot, Twilio (testes do twilio-python) e Standard Webhooks publicam as delas. Para
os outros apps ela foi calculada à parte, com `openssl dgst -hmac`, para o teste não conferir o código com ele mesmo.
"""

from __future__ import annotations

import base64
import hmac
import json
import unittest
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from racky.connect import signatures
from racky.connect.signatures import Refused, hello, verify

BODY = b'{"id":1}'
SECRET = "test-secret"
AT = 1798000000
SLACK_COMMAND = (
    b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow&channel_id=G8PSS9T3V&channel_name=foobar"
    b"&user_id=U2CERLKJA&user_name=roadrunner&command=%2Fwebhook-collect&text=&response_url=https%3A%2F%2Fhooks.slack.com%2Fcommands"
    b"%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c")
HUBSPOT_EVENT = (
    b'[{"eventId":531833541,"subscriptionId":3923621,"portalId":48807704,"appId":16111050,"occurredAt":1752613920733,'
    b'"subscriptionType":"contact.creation","attemptNumber":0,"objectId":138017612137,"changeFlag":"CREATED","changeSource":"CRM_UI",'
    b'"sourceId":"userId:76023669"}]')
TWILIO_FORM = b"CallSid=CA1234567890ABCDE&Digits=1234&From=%2B14158675309&To=%2B18005551212&Caller=%2B14158675309"
TWILIO_JSON = b'{"property": "value", "boolean": true}'
TWILIO_JSON_HASH = "0a1ff7634d9ab3b95db5c9a2dfe9416e41502b283a80c7cf19632632f96e6620"
FORM = "application/x-www-form-urlencoded"


@dataclass(frozen=True)
class Case:
    """Um aviso válido. Os testes estragam um pedaço de cada vez."""

    signature: Mapping[str, Any]
    secrets: Mapping[str, Any]
    headers: Mapping[str, Any]
    body: bytes = BODY
    now: float = AT
    window: float | None = None  # o app assina a hora
    method: str = "POST"
    query: Mapping[str, Any] = field(default_factory=dict)

    def verify(self) -> None:
        verify({"signature": self.signature}, self, self.secrets, self.now)


def twilio(signature: str, address: str = "https://mycompany.com/myapp.php?foo=1&bar=2", body: bytes = TWILIO_FORM, type: str = FORM,
           **more: Any) -> Case:
    return Case({"scheme": "twilio"}, {"fields": {"auth_token": "12345"}, "address": address},
                {"X-Twilio-Signature": signature, "Content-Type": type}, body, query={"foo": "1", "bar": "2", **more})


CASES: dict[str, Case] = {
    "github": Case({"scheme": "github"}, {"webhook_secret": "It's a Secret to Everybody"},
                   {"X-Hub-Signature-256": "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"}, b"Hello, World!"),
    "slack": Case({"scheme": "slack"}, {"webhook_secret": "8f742231b10e8888abcd99yyyzzz85a5"},
                  {"X-Slack-Request-Timestamp": "1531420618",
                   "X-Slack-Signature": "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"},
                  SLACK_COMMAND, now=1531420618, window=300),
    "hubspot": Case({"scheme": "hubspot"}, {"client_secret": "cfc68c0b-4b4e-4ef8-b764-95350e4ea479",
                                            "address": "https://webhook.site/335453f5-94b3-49d9-b684-a55354d4b8df"},
                    {"X-HubSpot-Signature-v3": "gbj1XPRvUt0noT7i7fXfTzOD4sLzQmf0VT28ZYq0EYg=",
                     "X-HubSpot-Request-Timestamp": "1752613922216"}, HUBSPOT_EVENT, now=1752613922.216, window=300),
    "twilio form": twilio("RSOYDt4T1cUTdK1PDd93/VVr8B8="),
    "twilio repeated fields": twilio("IK+Dwps556ElfBT0I3Rgjkr1wJU=",
                                     body=b"Sid=CA123&SidAccount=AC123&Digits=5678&Digits=1234&Digits=1234"),
    "twilio json": twilio("a9nBmqA0ju/hNViExpshrM61xv4=", body=TWILIO_JSON, type="application/json", bodySHA256=TWILIO_JSON_HASH),
    "twilio drops the port": twilio("RSOYDt4T1cUTdK1PDd93/VVr8B8=", "https://mycompany.com:1234/myapp.php?foo=1&bar=2"),
    "twilio keeps the port": twilio("Zmvh+3yNM1Phv2jhDCwEM3q5ebU=", "http://mycompany.com:1234/myapp.php?foo=1&bar=2"),
    "twilio adds the port of https": twilio("kvajT1Ptam85bY51eRf/AJRuM3w="),
    "twilio adds the port of http": twilio("0ZXoZLH/DfblKGATFgpif+LLRf4=", "http://mycompany.com/myapp.php?foo=1&bar=2"),
    "shopify": Case({"scheme": "shopify"}, {"client_secret": SECRET},
                    {"X-Shopify-Hmac-Sha256": "H19jdkTt0bdVHJbmH87mtfSa7ud+merMEAWsvbbRGkY="}),
    "shopify events": Case({"scheme": "shopify"}, {"client_secret": SECRET},
                           {"Shopify-Hmac-Sha256": "H19jdkTt0bdVHJbmH87mtfSa7ud+merMEAWsvbbRGkY="}),
    "stripe": Case({"scheme": "stripe"}, {"webhook_secret": SECRET},
                   {"Stripe-Signature": f"t={AT},v1=2867d4fe727ca3e90b062653e44639c40bcf816abba9bba21cedc146234357a5"}, window=300),
    "meta": Case({"scheme": "meta"}, {"fields": {"app_secret": SECRET}},
                 {"X-Hub-Signature-256": "sha256=1f5f637644edd1b7551c96e61fcee6b5f49aeee77e99eacc1005acbdb6d11a46"}),
    "notion": Case({"scheme": "notion"}, {"webhook_secret": SECRET},
                   {"X-Notion-Signature": "sha256=1f5f637644edd1b7551c96e61fcee6b5f49aeee77e99eacc1005acbdb6d11a46"}),
    "linear": Case({"scheme": "linear"}, {"webhook_secret": SECRET},
                   {"Linear-Signature": "230300c17c240a8779f429d4d40cc874138c6e0805be9cff464f4c8f94ebb03f"},
                   b'{"action":"create","webhookTimestamp":1798000000123}', now=1798000000.123, window=60),
    "google_channel": Case({"scheme": "google_channel"}, {"webhook_secret": SECRET}, {"X-Goog-Channel-Token": SECRET}),
    "microsoft": Case({"scheme": "microsoft"}, {"webhook_secret": SECRET}, {},
                      json.dumps({"value": [{"clientState": SECRET}] * 2}).encode()),
    "basic": Case({"scheme": "basic"}, {"webhook_secret": "ana:s3nha"}, {"Authorization": "Basic YW5hOnMzbmhh"}),
    "token": Case({"scheme": "token", "header": "Authorization", "prefix": "Bearer "}, {"webhook_secret": SECRET},
                  {"authorization": f"Bearer {SECRET}"}),
    # O esquema aberto diz como assinam apps que o Racky não conhece pelo nome.
    "hmac as Typeform": Case({"scheme": "hmac", "header": "typeform-signature", "prefix": "sha256=", "encoding": "base64"},
                             {"webhook_secret": SECRET},
                             {"Typeform-Signature": "sha256=H19jdkTt0bdVHJbmH87mtfSa7ud+merMEAWsvbbRGkY="}),
    "hmac as Calendly": Case({"scheme": "hmac", "header": "calendly-webhook-signature", "part": "v1", "time": "part:t",
                              "signs": "{time}.{body}", "window": 180}, {"webhook_secret": SECRET},
                             {"Calendly-Webhook-Signature":
                              f"t={AT},v1=2867d4fe727ca3e90b062653e44639c40bcf816abba9bba21cedc146234357a5"}, window=180),
    "hmac as Paddle": Case({"scheme": "hmac", "header": "paddle-signature", "part": "h1", "time": "part:ts", "signs": "{time}:{body}"},
                           {"webhook_secret": SECRET},
                           {"Paddle-Signature": f"ts={AT};h1=f610e1bc85a3aedfc5cdb1277b5c9a70e3f21f5e28965c4caf27cc44cddcbfdc"},
                           window=300),
    "hmac as Standard Webhooks": Case(
        {"scheme": "hmac", "header": "webhook-signature", "prefix": "v1,", "encoding": "base64", "key": "base64",
         "signs": "{header:webhook-id}.{time}.{body}", "time": "header:webhook-timestamp"},
        {"webhook_secret": "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"},
        {"webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "webhook-timestamp": "1614265330",
         "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="},
        b'{"test": 2432232314}', now=1614265330, window=300),
    "hmac as Microsoft Teams": Case({"scheme": "hmac", "header": "authorization", "prefix": "HMAC ", "encoding": "base64", "key": "base64"},
                                    {"webhook_secret": "dGVzdC1zZWNyZXQ="},
                                    {"Authorization": "HMAC H19jdkTt0bdVHJbmH87mtfSa7ud+merMEAWsvbbRGkY="}),
}
SIGNS_BODY = {name: case for name, case in CASES.items() if name not in ("google_channel", "microsoft", "basic", "token")}


class Proof(unittest.TestCase):
    def refused(self, case: Case, status: int = 401) -> str:
        with self.assertRaises(Refused) as caught:
            case.verify()
        self.assertEqual(caught.exception.status, status)
        return caught.exception.reason

    def test_what_the_apps_sign_is_accepted(self):
        for name, case in CASES.items():
            with self.subTest(name):
                case.verify()

    def test_every_named_scheme_has_a_case(self):
        self.assertEqual({case.signature["scheme"] for case in CASES.values()}, {*signatures._READY, *signatures._OPEN})

    def test_a_changed_body_is_refused(self):
        for name, case in SIGNS_BODY.items():
            with self.subTest(name):
                self.refused(replace(case, body=case.body + b" "))
                self.refused(replace(case, body=b""))
                self.refused(replace(case, body=b"", headers={**case.headers, "Content-Type": FORM}))

    def test_another_secret_is_refused(self):
        wrong = {"webhook_secret": "d3Jvbmc=", "address": "https://webhook.site/335453f5-94b3-49d9-b684-a55354d4b8df"}
        for name, case in CASES.items():
            with self.subTest(name):
                self.refused(replace(case, secrets=wrong))

    def test_a_missing_secret_never_accepts(self):
        for name, case in CASES.items():
            for empty in ({}, {"fields": None}, *({"webhook_secret": value} for value in ("", None, [], 7))):
                with self.subTest(name, empty=empty):
                    self.assertIn("missing", self.refused(replace(case, secrets={**empty, "address": case.secrets.get("address")}), 500))

    def test_every_header_is_needed_and_must_be_text(self):
        for name, case in CASES.items():
            for header, value in case.headers.items():
                if header == "Content-Type":  # não é prova: diz só como ler o corpo
                    continue
                for wrong in (None, 1, [value], value.encode(), "", "é\udcff"):
                    with self.subTest(name, header=header, wrong=wrong):
                        self.refused(replace(case, headers={**case.headers, header: wrong}))
                with self.subTest(name, without=header):
                    self.refused(replace(case, headers={n: v for n, v in case.headers.items() if n != header}))

    def test_an_old_or_future_time_is_refused(self):
        for name, case in CASES.items():
            if case.window is None:
                continue
            with self.subTest(name):
                for near in (-case.window + 1, case.window - 1):
                    replace(case, now=case.now + near).verify()
                for far in (-case.window - 1, case.window + 1):
                    self.assertIn("too old", self.refused(replace(case, now=case.now + far)))

    def test_the_time_cannot_be_changed_after_signing(self):
        later = AT + 1000
        moved = {"slack": {"X-Slack-Request-Timestamp": str(later)}, "hubspot": {"X-HubSpot-Request-Timestamp": f"{later}000"},
                 "stripe": {"Stripe-Signature": CASES["stripe"].headers["Stripe-Signature"].replace(str(AT), str(later))},
                 "hmac as Standard Webhooks": {"webhook-timestamp": str(later)}}
        for name, headers in moved.items():
            with self.subTest(name):
                self.assertIn("match", self.refused(replace(CASES[name], headers={**CASES[name].headers, **headers}, now=later)))

    def test_any_of_several_signatures_is_enough_but_only_of_the_right_kind(self):
        case, good = CASES["stripe"], CASES["stripe"].headers["Stripe-Signature"].split("v1=")[1]
        replace(case, headers={"stripe-signature": f"t={AT},v1=00,v1={good},v0=zz"}).verify()
        self.refused(replace(case, headers={"stripe-signature": f"t={AT},v0={good}"}))
        case = CASES["hmac as Standard Webhooks"]
        replace(case, headers={**case.headers, "webhook-signature": "v1,AAAA v2,BBBB " + case.headers["webhook-signature"]}).verify()

    def test_the_name_of_a_signed_header_in_any_case(self):
        case = CASES["hmac as Standard Webhooks"]
        replace(case, signature={**case.signature, "signs": "{header:Webhook-ID}.{time}.{body}", "time": "header:Webhook-Timestamp"}).verify()

    def test_a_hex_signature_in_capitals_is_the_same_number(self):
        case = CASES["meta"]
        header = case.headers["X-Hub-Signature-256"]
        replace(case, headers={"x-hub-signature-256": "sha256=" + header.removeprefix("sha256=").upper()}).verify()
        self.refused(replace(case, headers={"x-hub-signature-256": header.removeprefix("sha256=")}))

    def test_the_right_secret_in_the_wrong_kind_of_header_is_refused(self):
        self.refused(replace(CASES["basic"], headers={"Authorization": "Bearer YW5hOnMzbmhh"}))
        self.refused(replace(CASES["token"], headers={"Authorization": f"Digest {SECRET}"}))

    def test_during_a_change_of_secret_both_work(self):
        case = CASES["shopify"]
        replace(case, secrets={"webhook_secret": ["new", SECRET]}).verify()
        replace(case, secrets={"webhook_secret": "new", "client_secret": SECRET}).verify()

    def test_the_connector_says_where_the_secret_is(self):
        secret = CASES["github"].secrets["webhook_secret"]
        case = replace(CASES["github"], signature={"scheme": "github", "secret": "hook"}, secrets={"fields": {"hook": secret}})
        case.verify()
        self.refused(replace(case, secrets={"webhook_secret": secret}), 500)

    def test_the_address_comes_from_us_and_not_from_the_request(self):
        for name in ("hubspot", "twilio form"):
            case = CASES[name]
            forged = {**case.headers, "Host": "webhook.site", "X-Forwarded-Host": "webhook.site"}
            self.refused(replace(case, headers=forged, secrets={**case.secrets, "address": "https://other.example.com/in/a/b"}))
            self.assertIn("address", self.refused(replace(case, secrets={**case.secrets, "address": None}), 500))

    def test_a_query_that_is_not_text_is_only_refused(self):
        for name in ("hubspot", "twilio form"):
            self.refused(replace(CASES[name], query={**CASES[name].query, "x": "\udcff"}))

    def test_hubspot_decodes_only_some_signs_of_the_query(self):
        # openssl dgst -sha256 -hmac test-secret -binary sobre: POSThttps://a.example.com/in/x%3Ay?to=a:b%20c%26d{"id":1}1798000000000
        case = Case({"scheme": "hubspot"}, {"client_secret": SECRET, "address": "https://a.example.com/in/x%3Ay?to=a%3Ab%20c%26d"},
                    {"x-hubspot-signature-v3": "znWkqxmzCj8f94jctePFSynkxN3XOwRiVj5Pgekw+9k=",
                     "x-hubspot-request-timestamp": f"{AT}000"}, query={"to": "a:b c&d"})
        case.verify()

    def test_twilio_with_sha256_and_unknown_algorithms(self):
        case = CASES["twilio form"]
        settings = "X-Twilio-Webhooks-Signature-Settings"
        # openssl dgst -sha256 -hmac 12345 -binary sobre o endereço e os campos em ordem
        strong = {**case.headers, "X-Twilio-Signature": "033hgUJA9M/hXIZsYjwkerEP/DBm35nEri5FhCYjA5s=",
                  settings: " key=webhooks_sharedkey_1 , algorithm = HMAC_SHA256 "}
        replace(case, headers=strong).verify()
        self.refused(replace(case, headers={**case.headers, settings: "algorithm=HMAC_SHA256"}))
        self.assertIn("algorithm", self.refused(replace(case, headers={**case.headers, settings: "algorithm=HMAC_SHA512"})))
        replace(case, headers={**case.headers, settings: "key=k,algorithm="}).verify()

    def test_twilio_refuses_a_body_that_nothing_signed(self):
        empty = twilio("zYQTYrRWXE7LtzbG4PfP7/bkkGo=", body=b"", type="")  # openssl dgst -sha1 -hmac 12345 -binary só do endereço
        empty.verify()
        self.refused(replace(empty, body=TWILIO_JSON))
        self.refused(replace(CASES["twilio json"], query={**CASES["twilio json"].query, "bodySHA256": [TWILIO_JSON_HASH]}))

    def test_every_notice_of_microsoft_must_carry_the_secret(self):
        case = CASES["microsoft"]
        for body in ({"value": []}, {"value": [{"clientState": SECRET}, {}]}, {"value": [{"clientState": None}]}, {"value": "x"}, [], 1,
                     {"value": [{"clientState": SECRET}, {"clientState": "other"}]}):
            self.refused(replace(case, body=json.dumps(body).encode()))
        for body in (b"", b"{", b"\xff", b"[" * 200_000):
            self.refused(replace(case, body=body))

    def test_a_reason_never_shows_what_came_or_what_was_expected(self):
        for name, case in CASES.items():
            with self.subTest(name):
                wrong = {**case.headers, "Authorization": "Basic x", "X-Goog-Channel-Token": "x"}
                reason = self.refused(replace(case, body=b"[]", headers=wrong))
                for value in (*case.headers.values(), *case.secrets.values()):
                    self.assertNotIn(str(value), reason)


class Setup(unittest.TestCase):
    """Um conector mal escrito é avisado quando é criado, e enquanto isso recusa tudo."""

    def wrong(self, signature: Any, text: str, hello: Any = None) -> None:
        receives = {"signature": signature, "hello": hello}
        with self.assertRaises(Refused) as caught:
            signatures.check(receives)
        self.assertIn(text, caught.exception.reason)
        self.assertEqual(caught.exception.status, 500)

    def test_the_ready_ones_are_right(self):
        for case in CASES.values():
            signatures.check({"signature": case.signature})

    def test_unknown_or_missing_schemes(self):
        for signature in ({}, None, "slack", ["slack"], 7, {"scheme": "acme"}, {"scheme": None}, {"scheme": ["hmac"]}, {"scheme": {}}):
            self.wrong(signature, "scheme")
            self.assertIsNone(hello({"signature": signature}, CASES["github"], {}))
        with self.assertRaises(Refused):
            verify({}, CASES["github"], {"webhook_secret": "x"}, AT)

    def test_options_that_would_accept_a_forged_request(self):
        base = {"scheme": "hmac", "header": "x-sign"}
        self.wrong({**base, "signs": "{time}", "time": "header:x-time"}, "{body}")
        self.wrong({**base, "time": "header:x-time"}, "{time}")
        self.wrong({**base, "signs": "{time}{body}"}, "which header")
        self.wrong({**base, "signs": "{time}{body}", "time": "body:at"}, "which header")

    def test_options_with_a_wrong_name_type_or_value(self):
        base = {"scheme": "hmac", "header": "x-sign"}
        self.wrong({"scheme": "hmac"}, "header")
        self.wrong({"scheme": "token"}, "header")
        self.wrong({**base, "algorithm": "sha1"}, '"algorithm" is not an option')
        self.wrong({**base, "hash": "md5"}, "hash")
        self.wrong({**base, "encoding": "hexa"}, "encoding")
        self.wrong({**base, "time": "x-time"}, "time")
        self.wrong({**base, "window": "300"}, "window")
        self.wrong({**base, "window": True}, "window")
        self.wrong({**base, "prefix": 1}, "prefix")
        for name in ("acme", ["meta"], {}, 7):
            self.wrong({"scheme": "github"}, "hello", hello=name)
        self.assertIsNone(hello({"hello": ["meta"]}, CASES["github"], {}))

    def test_a_text_to_sign_with_a_piece_that_does_not_exist(self):
        for signs in ("{timestamp}.{body}", "{header:}{body}", "{header:x acme}{body}", "{{body}}", "{body}{"):
            self.wrong({"scheme": "hmac", "header": "x-sign", "signs": signs}, '"signs" can only have')

    def test_a_base64_secret_that_gives_no_key(self):
        case = CASES["hmac as Standard Webhooks"]
        replace(case, secrets={"webhook_secret": "whsec_" + case.secrets["webhook_secret"]}).verify()  # muita gente copia com o começo
        message = b"msg_p5jXN8AQM9LWM0D4loKWxJek.1614265330." + case.body
        forged = "v1," + base64.b64encode(hmac.new(b"", message, "sha256").digest()).decode()  # quem não tem o segredo assina com nada
        for secret in ("whsec_", "whsec_MfKQ-9r8G", "whsec_é"):
            with self.subTest(secret), self.assertRaises(Refused) as caught:
                replace(case, secrets={"webhook_secret": secret}, headers={**case.headers, "webhook-signature": forged}).verify()
            self.assertEqual((caught.exception.status, caught.exception.reason), (500, "The signing secret is not valid base64."))


    def test_a_secret_that_is_broken_does_not_stop_the_other(self):
        """Durante uma troca há dois, e o antigo pode ter sido colado pela metade."""
        case = CASES["hmac as Standard Webhooks"]
        good = case.secrets["webhook_secret"]
        for both in ([good, "whsec_"], ["not base64!", good], ["", good]):
            with self.subTest(both):
                replace(case, secrets={"webhook_secret": both}).verify()
        with self.assertRaises(Refused):
            replace(case, secrets={"webhook_secret": ["whsec_", "whsec_b3RoZXI="]}).verify()

    def test_what_everybody_knows_is_not_a_secret(self):
        for name in ("client_id", "webhook_secret | provider", "Account", "address"):
            self.wrong({"scheme": "hmac", "header": "x-sign", "secret": name}, "is not a secret")


class Hello(unittest.TestCase):
    def ask(self, scheme: str, secrets: Mapping[str, Any], **request: Any):
        case = replace(Case({"scheme": scheme}, secrets, {}, b""), **request)
        return hello({"signature": case.signature}, case, case.secrets, case.now)

    def test_slack_gets_its_challenge_back_only_when_signed(self):
        # printf 'v0:1798000000:<corpo>' | openssl dgst -sha256 -hmac test-secret
        body = b'{"token":"x","challenge":"3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P","type":"url_verification"}'
        headers = {"X-Slack-Request-Timestamp": str(AT),
                   "X-Slack-Signature": "v0=ed02ecc004d17c7745a5d3e18a845d597c22bd43e84bf7c357ec3e17d1b5302b"}
        answer = self.ask("slack", {"webhook_secret": SECRET}, body=body, headers=headers)
        self.assertEqual((answer.status, answer.body), (200, b"3eZbrw1aBm2rZgRNFdxV2595E9CY3gmdALWMmHkvFXO7tYXAYM8P"))
        self.assertTrue(answer.headers["content-type"].startswith("text/plain"))
        for broken in ({"headers": {}}, {"body": body + b" "}, {"now": AT + 301}):
            with self.assertRaises(Refused):
                self.ask("slack", {"webhook_secret": SECRET}, **{"body": body, "headers": headers, **broken})

    def test_slack_events_are_not_a_handshake(self):
        case = CASES["slack"]
        self.assertIsNone(hello({"signature": case.signature}, case, case.secrets, case.now))

    def test_meta_confirms_the_verify_token(self):
        query = {"hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": "vibecoding"}
        for secrets in ({"verify_token": "vibecoding"}, {"fields": {"verify_token": "vibecoding"}}):
            self.assertEqual(self.ask("meta", secrets, method="GET", query=query).body, b"1158201444")
        for secrets, status in (({"verify_token": "other"}, 401), ({}, 500), ({"verify_token": ""}, 500)):
            with self.assertRaises(Refused) as caught:
                self.ask("meta", secrets, method="GET", query=query)
            self.assertEqual(caught.exception.status, status)
        with self.assertRaises(Refused):
            self.ask("meta", {"verify_token": "vibecoding"}, method="GET", query={"hub.mode": "subscribe"})
        self.assertIsNone(self.ask("meta", {}, method="GET", query={}))
        self.assertIsNone(self.ask("meta", {}, method="POST", query=query))

    def test_microsoft_gets_the_token_as_plain_text(self):
        answer = self.ask("microsoft", {}, query={"validationToken": "Validation: <b>x</b> 1"})
        self.assertEqual((answer.status, answer.body), (200, b"Validation: <b>x</b> 1"))
        self.assertEqual(answer.headers["x-content-type-options"], "nosniff")
        self.assertIsNone(self.ask("microsoft", {}))
        self.assertIsNone(self.ask("microsoft", {}, method="GET", query={"validationToken": "x"}))
        for bad in ("", "x" * 5000):
            with self.assertRaises(Refused):
                self.ask("microsoft", {}, query={"validationToken": bad})

    def test_the_first_message_of_a_google_channel(self):
        sync = {"X-Goog-Resource-State": "sync", "X-Goog-Channel-Token": SECRET}
        self.assertEqual(self.ask("google_channel", {"webhook_secret": SECRET}, headers=sync).status, 200)
        self.assertIsNone(self.ask("google_channel", {"webhook_secret": SECRET}, headers={**sync, "X-Goog-Resource-State": "exists"}))
        with self.assertRaises(Refused):
            self.ask("google_channel", {"webhook_secret": SECRET}, headers={**sync, "X-Goog-Channel-Token": "other"})

    def test_notion_gives_the_secret_once(self):
        first = b'{"verification_token": "secret_like_the_one_in_the_page_of_notion"}'
        answer = self.ask("notion", {}, body=first)
        self.assertEqual((answer.status, answer.secret), (200, "secret_like_the_one_in_the_page_of_notion"))
        self.assertNotIn(answer.secret, repr(answer))
        known = {"webhook_secret": [answer.secret]}
        self.assertIsNone(self.ask("notion", known, body=first))  # quem descobrir o endereço não troca o segredo
        with self.assertRaises(Refused):
            replace(CASES["notion"], secrets=known, body=first).verify()
        for body in (b"broken", b"[]", b'{"type":"page.created"}', b'{"verification_token":5}', b'{"verification_token":"short"}',
                     b'{"verification_token":"with a space"}', json.dumps({"verification_token": "x" * 501}).encode()):
            with self.subTest(body[:40]):
                self.assertIsNone(self.ask("notion", {}, body=body))

    def test_an_app_without_a_handshake_and_one_that_borrows_it(self):
        self.assertIsNone(self.ask("github", {}, method="GET", query={"hub.mode": "subscribe"}))
        receives = {"signature": {"scheme": "hmac", "header": "x-sign"}, "hello": "meta"}
        request = replace(CASES["github"], method="GET", query={"hub.mode": "subscribe", "hub.challenge": "7", "hub.verify_token": "v"})
        self.assertEqual(hello(receives, request, {"verify_token": "v"}).body, b"7")


if __name__ == "__main__":
    unittest.main()
