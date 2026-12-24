"""WhatsApp: os avisos na forma das páginas da Meta, e um app de mentira para o cadastro."""
import hashlib
import hmac
import itertools
import json
import unittest
from datetime import UTC, datetime
from decimal import Decimal

from racky import clean
from racky.connect import signatures
from racky.engine.door import WebRequest
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

ACCOUNT, NUMBER = "102290129340398", "106540352242922"
ACCESS = {"headers": {"Authorization": "Bearer test"}, "values": {"account_id": ACCOUNT, "phone_number_id": NUMBER}}
ADDRESS = "https://hooks.example.com/in/whatsapp/k3y"
ANA = {"profile": {"name": "Ana Souza"}, "wa_id": "12125550142", "user_id": "US.1349"}
BIA = {"profile": {"name": "BIA LIMA", "username": "bia"}, "user_id": "US.2058"}
STEPS = ("sent", "delivered", "read", "played")
AGAIN = {"retry-after": "0"}


def at(seconds):
    return datetime.fromtimestamp(seconds, UTC)


def value(**more):
    return {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "13105550107", "phone_number_id": NUMBER}, **more}


def notice(*values, field="messages"):
    changes = [{"field": field, "value": one} for one in values]
    return {"object": "whatsapp_business_account", "entry": [{"id": ACCOUNT, "changes": changes}]}


def text(id, body, **more):
    return {"id": id, "timestamp": "1797955200", "type": "text", "text": {"body": body}, **more}


def refused(status, code, message):
    return status, {"error": {"message": message, "type": "OAuthException", "code": code, "fbtrace_id": "AXsgnV2Cm3ZMGF3dF_cfYIn"}}, AGAIN


class Meta:
    """`sends_to`: os endereços que o app já tem, como a Meta responde. `subscribed`: as contas que mandam as mensagens para ele."""

    def __init__(self, refuse=(), **sends_to):
        self.sends_to, self.refuse, self.subscribed, self.asked = sends_to, list(refuse), [], []

    def answer(self, seen):
        assert seen.headers["authorization"] == "Bearer test"
        self.asked.append(f"{seen.method} {seen.path}")
        if self.refuse:
            return self.refuse.pop(0)
        match seen.method, seen.path, seen.query.get("fields"):
            case "GET", "/v27.0/106540352242922", "webhook_configuration":
                return 200, {**({"webhook_configuration": self.sends_to} if self.sends_to else {}), "id": NUMBER}
            case "GET", "/v27.0/102290129340398", "name":
                return 200, {"name": "Acme", "id": ACCOUNT}
            case "POST", "/v27.0/102290129340398/subscribed_apps", None:
                self.subscribed = [ACCOUNT]
                return 200, {"success": True}
            case "DELETE", "/v27.0/102290129340398/subscribed_apps", None if self.subscribed:
                self.subscribed = []
                return 200, {"success": True}
        return refused(404, 803, "WhatsApp Business Account not found or not subscribed")


class WhatsAppTests(LibraryCase):
    app = "whatsapp"

    def run_at(self, meta, do, access=ACCESS, **job):
        with FakeServer(meta.answer) as server, self.at({"graph.facebook.com": server}):
            return self.call(do, access=access, **job)

    def came(self, body, **job):
        with self.at({}):  # nada é perguntado à Meta
            return self.good(self.call("rows", event={"body": body}, **job))

    def one(self, table, body):
        rows = self.came(body).rows(table)
        self.assertEqual(len(rows), 1)
        return rows[0]

    # As mensagens que chegam ---------------------------------------------------------------------------------------------------------
    def test_every_message_becomes_clean_columns(self):
        """O que cada tipo tem de seu. Quem mandou, quando e para qual número é igual em todos."""
        sent = "wamid.HBgLMTIxMjU1NTAxNDIVAgARGBI5QTNDQTVCM0Q0Q0Q2RTY3RTcA"
        for type, own in {
            "image": {"text": "This is the one I got", "media_id": "1003383421387256", "media_type": "image/jpeg"},
            "video": {"text": "It makes this noise", "media_id": "731675419373506", "media_type": "video/mp4"},
            "audio": {"media_id": "1908647269898587", "media_type": "audio/ogg; codecs=opus"},
            "document": {"text": "The receipt", "file_name": "receipt.pdf", "media_id": "622684793477189", "media_type": "application/pdf"},
            "sticker": {"media_id": "1908647269898611", "media_type": "image/webp"},
            "location": {"text": "Acme Paulista", "latitude": Decimal("-23.561414"), "longitude": Decimal("-46.655881")},
            "contacts": {"text": "Bruno Lima", "shared_phone": "+12125550163"},
            "button": {"text": "Stop offers", "choice_id": "stop-offers", "reply_to": sent},
            "interactive": {"text": "Priority Express", "choice_id": "priority_express", "reply_to": sent},
            "reaction": {"text": "👍", "reply_to": sent},
            "unsupported": {"error": "Message type is currently not supported."},
        }.items():
            with self.subTest(type):
                row = self.one("messages", self.sample(f"{type}.json")["body"])
                shared = {"type": type, "name": "Ana Souza", "phone": "+12125550142", "user_id": "US.13491208655302741918",
                          "business_phone": "13105550107", "message_id": row["message_id"], "sent_at": row["sent_at"]}
                self.assertEqual(row, {**shared, **own})
                self.assertRegex(row["message_id"], r"^wamid\.\w+=$")
                self.assertEqual(row["sent_at"].date(), at(1797955200).date())

    def test_someone_without_a_phone(self):
        """Quem usa um nome de usuário pode não mostrar o telefone: quem diz de quem é a mensagem é `user_id`. O telefone só chega quando
        a pessoa toca no botão que o pede, e vem sem nome nenhum."""
        self.assertEqual(self.one("messages", self.sample("text.json")["body"]), {
            "message_id": "wamid.HBgLMTIxMjU1NTAxNDIVAgASGBQzQTRBNjU5OUFFRTAzODEwMTQ0RgA=", "type": "text", "sent_at": at(1797955200),
            "text": "Does the blue one come in size M?", "name": "Liam O'Brien", "username": "liam.obrien",
            "user_id": "US.20586174390917263405", "business_phone": "13105550107"})
        phone = {"origin": "contact_request", "phones": [{"phone": "+1 212 555 0142", "type": "CELL"}]}
        asked = {"id": "1", "timestamp": "1797955200", "type": "contacts", "from_user_id": "US.2058", "contacts": [phone]}
        row = self.one("messages", notice(value(contacts=[BIA], messages=[asked])))
        self.assertEqual((row["user_id"], row["shared_phone"]), ("US.2058", "+12125550142"))
        self.assertFalse({"phone", "text"} & set(row))

    def test_an_order(self):
        row = self.one("messages", self.sample("order.json")["body"])
        self.assertEqual(row["text"], "Can it arrive by Friday?")
        self.assertEqual(row["order_items"], [
            {"product_retailer_id": "TSHIRT-BLUE-M", "quantity": 2, "item_price": "49.9", "currency": "BRL"},
            {"product_retailer_id": "MUG-01", "quantity": 1, "item_price": 25, "currency": "BRL"}])

    def test_a_form_a_product_an_ad_a_group_and_a_choice(self):
        form = {"name": "flow", "body": "Sent", "response_json": '{"flow_token": "t1", "email": "ana@example.com", "size": "M"}'}
        got = self.came(notice(value(contacts=[ANA], messages=[
            {"id": "1", "timestamp": "1797955200", "type": "interactive", "interactive": {"type": "nfm_reply", "nfm_reply": form}},
            {"id": "2", "timestamp": "1797955200", "type": "interactive", "interactive": {
                "type": "product", "product": {"retailer_id": "MUG-01", "title": "Mug", "currency_code": "USD", "price_amount": 1000}}},
            text("3", "Still have it?", context={"from": "13105550107", "id": "9", "referred_product": {
                "catalog_id": "194836987003835", "product_retailer_id": "TSHIRT-BLUE-M"}}),
            text("4", "Tell me more", referral={"source_id": "120226305854810726", "source_type": "ad", "ctwa_clid": "Aff-n8ZTODiE79d22"}),
            text("5", "Hello all", group_id="HBgLMTY1MDM4"),
            {"id": "6", "timestamp": "1797955200", "type": "interactive", "interactive": {
                "type": "button_reply", "button_reply": {"id": "yes", "title": "Yes, please"}}}])))
        form, mug, shirt, ad, group, yes = got.rows("messages")
        self.assertEqual((form["text"], form["form"]), ("Sent", {"flow_token": "t1", "email": "ana@example.com", "size": "M"}))
        self.assertEqual((mug["text"], mug["product_id"]), ("Mug", "MUG-01"))
        self.assertEqual((shirt["reply_to"], shirt["product_id"]), ("9", "TSHIRT-BLUE-M"))
        self.assertEqual((ad["ad_id"], ad["ad_click_id"]), ("120226305854810726", "Aff-n8ZTODiE79d22"))
        self.assertEqual(group["group_id"], "HBgLMTY1MDM4")
        self.assertEqual((yes["text"], yes["choice_id"]), ("Yes, please", "yes"))

    def test_a_change_goes_to_the_row_of_the_first_message(self):
        """A hora e a resposta da original não vêm na mudança, e ficam como estavam."""
        first, changed = (self.one("messages", self.sample(name)["body"]) for name in ("image.json", "edit.json"))
        self.assertEqual(changed, {"message_id": first["message_id"], "type": "image", "text": "This is the one I got, in blue",
                                   "media_id": first["media_id"], "media_type": "image/jpeg", "edited_at": at(1797955900)})

    def test_a_deleted_message_leaves(self):
        gone = self.came(self.sample("revoke.json")["body"]).raw("messages")
        self.assertEqual(gone, [{"id": self.one("messages", self.sample("video.json")["body"])["message_id"], "_deleted": True}])

    def test_someone_who_changed_numbers(self):
        row = self.one("messages", self.sample("system.json")["body"])
        self.assertEqual((row["text"], row["phone"]), ("User Ana Souza changed from 12125550142 to 12125550188", "+12125550142"))
        self.assertNotIn("name", row)

    # As que saem ---------------------------------------------------------------------------------------------------------------------
    def test_every_step_fills_its_own_time(self):
        shared = {"name": "Ana Souza", "phone": "+12125550142", "user_id": "US.13491208655302741918", "business_phone": "13105550107"}
        for step, own in {
            "sent": {"sent_at": at(1797950073), "category": "marketing", "price_type": "regular", "callback_data": "campaign-42"},
            "delivered": {"delivered_at": at(1797950075), "callback_data": "campaign-42"},
            "read": {"read_at": at(1797950310), "callback_data": "campaign-42"},
            "played": {"played_at": at(1797950340)},
        }.items():
            with self.subTest(step):
                row = self.one("statuses", self.sample(f"{step}.json")["body"])
                self.assertEqual(row, {"status_id": row["message_id"], "message_id": row["message_id"], **shared, **own})

    def test_steps_out_of_order_end_the_same(self):
        rows = [self.one("statuses", self.sample(f"{step}.json")["body"]) for step in STEPS]
        ends = [{name: value for row in some for name, value in row.items()} for some in itertools.permutations(rows)]
        self.assertTrue(all(end == ends[0] for end in ends))
        self.assertEqual([ends[0][f"{step}_at"] for step in STEPS], [at(1797950000 + more) for more in (73, 75, 310, 340)])

    def test_a_message_that_failed(self):
        self.assertEqual(self.one("statuses", self.sample("failed.json")["body"]), {
            "status_id": "wamid.HBgLMTIxMjU1NTAxNDIVAgARGBI0QUQ2MjA4NEYyRkExNjMyREUA", "failed_at": at(1797950073), "error_code": "131049",
            "message_id": "wamid.HBgLMTIxMjU1NTAxNDIVAgARGBI0QUQ2MjA4NEYyRkExNjMyREUA", "business_phone": "13105550107",
            "phone": "+12125550142", "error": "In order to maintain a healthy ecosystem engagement, the message failed to be delivered."})

    def test_in_a_group_each_person_has_a_row(self):
        """Todas as pessoas do grupo dividem o id da mensagem. Quem não mostra o telefone vem só com o `user_id`."""
        group = {"id": "wamid.1", "recipient_id": "HBgLMTY1", "recipient_type": "group"}
        ana = {"recipient_participant_id": "12125550142", "recipient_participant_user_id": "US.1349"}
        got = self.came(notice(value(contacts=[ANA, BIA], statuses=[
            {**group, "status": "sent", "timestamp": "1797950000"},
            {**group, "status": "delivered", "timestamp": "1797950001", **ana},
            {**group, "status": "read", "timestamp": "1797950002", "recipient_participant_user_id": "US.2058"},
            {**group, "status": "failed", "timestamp": "1797950003", "recipient_participant_id": "12125550163"}])))
        shared = {"message_id": "wamid.1", "group_id": "HBgLMTY1", "business_phone": "13105550107"}
        ana = {"name": "Ana Souza", "phone": "+12125550142", "user_id": "US.1349"}
        self.assertEqual(got.rows("statuses"), [
            {**shared, "status_id": "wamid.1", "sent_at": at(1797950000)},
            {**shared, "status_id": "wamid.1:US.1349", "delivered_at": at(1797950001), **ana},
            {**shared, "status_id": "wamid.1:US.2058", "read_at": at(1797950002), "name": "Bia Lima", "user_id": "US.2058"},
            {**shared, "status_id": "wamid.1:12125550163", "failed_at": at(1797950003), "phone": "+12125550163"}])
        self.assertNotIn("recipient_id", got.raw("statuses")[0])  # o id do grupo não é um telefone

    # O aviso -------------------------------------------------------------------------------------------------------------------------
    def test_one_webhook_with_many_things(self):
        two = [text("2", "Hi", from_user_id="US.2058"), text("1", "Hello", **{"from": "12125550142"})]
        body = notice(value(contacts=[ANA, BIA], messages=two),
                      value(statuses=[{"id": "3", "status": "sent", "timestamp": "1797950000", "recipient_id": "12125550142"}]))
        body["entry"] += notice(value(contacts=[BIA], messages=[text("4", "Bye")]))["entry"]
        got = self.came(body)
        names = [(row["message_id"], row["name"]) for row in got.rows("messages")]
        self.assertEqual(names, [("2", "Bia Lima"), ("1", "Ana Souza"), ("4", "Bia Lima")])
        self.assertEqual([row["status_id"] for row in got.rows("statuses")], ["3"])
        for table in ("messages", "statuses"):
            self.assertEqual(list(self.came(body, tables=[table]).value), [table])

    def test_what_is_not_a_message(self):
        """O vazio, o que usa `statuses` para outra coisa (ligação e pagamento) e um tipo que ainda não existe."""
        call = {"id": "wacid.1", "type": "call", "status": "RINGING", "timestamp": "1797950000", "recipient_id": "12125550142"}
        paid = {"id": "gBGGFlB5", "type": "payment", "status": "failed", "timestamp": "1797950000", "recipient_id": "12125550142"}
        for body in (notice(), notice(value()), notice(value(statuses=[call]), field="calls"), notice(value(statuses=[paid])),
                     {"object": "page", "entry": [{"id": "1", "messaging": []}]}):
            got = self.came(body)
            self.assertEqual((got.raw("messages"), got.raw("statuses"), got.log), ([], [], []))
        row = self.one("messages", notice(value(messages=[{"id": "1", "timestamp": "1797955200", "type": "hologram"}])))
        self.assertEqual(row, {"message_id": "1", "type": "hologram", "sent_at": at(1797955200), "business_phone": "13105550107"})

    def test_a_problem_of_the_account_goes_to_the_log(self):
        problems = [{"code": 130429, "title": "Rate limit hit", "error_data": {"details": "Too many messages sent from this number."}},
                    {"code": 131000, "title": "Something went wrong"}]
        got = self.came(notice(value(errors=problems)))
        self.assertEqual(got.log, ["WhatsApp: Too many messages sent from this number.", "WhatsApp: Something went wrong"])
        self.assertEqual(got.raw("messages"), [])

    def test_the_type_and_the_time_come_from_the_body(self):
        receives = self.connector().receives
        for name in receives["events"]:
            body = self.sample(f"{name}.json")["body"]
            type, time = (clean.pick(body, receives[what].removeprefix("body:")) for what in ("type", "time"))
            self.assertEqual((type, clean.time(time).year), (name, 2026))
        self.assertEqual(clean.pick(notice({}, field="flows"), receives["type"].removeprefix("body:")), "flows")
        self.assertLessEqual(set(self.connector().says), {*receives["events"], *self.connector().gives})

    def test_the_proof_and_the_handshake(self):
        receives, secrets = self.connector().receives, {"webhook_secret": "app secret", "verify_token": "made up", "address": ADDRESS}
        body = json.dumps(self.sample("text.json")["body"]).encode()
        proof = {"X-Hub-Signature-256": "sha256=" + hmac.new(b"app secret", body, hashlib.sha256).hexdigest()}
        signatures.verify(receives, WebRequest("POST", "/", {}, proof, body), secrets, 1798027200)
        with self.assertRaises(signatures.Refused):
            signatures.verify(receives, WebRequest("POST", "/", {}, proof, body + b" "), secrets, 1798027200)
        asked = {"hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": "made up"}
        self.assertEqual(signatures.hello(receives, WebRequest("GET", "/", asked), secrets).body, b"1158201444")
        with self.assertRaises(signatures.Refused):
            signatures.hello(receives, WebRequest("GET", "/", {**asked, "hub.verify_token": "guess"}), secrets)

    # O cadastro ----------------------------------------------------------------------------------------------------------------------
    def test_registering_twice_makes_one(self):
        meta = Meta(application=ADDRESS)
        for _ in range(2):
            made = self.good(self.run_at(meta, "register", address=ADDRESS)).value
            self.assertEqual((made, meta.subscribed), ({"id": ACCOUNT}, [ACCOUNT]))
        for _ in range(2):  # a segunda vez já não há o que tirar
            self.good(self.run_at(meta, "unregister", registered=made))
            self.assertEqual(meta.subscribed, [])

    def test_an_account_that_is_gone_has_nothing_to_take_back(self):
        """A Meta não responde 404 pelo que não existe mais: é um 400 com o código 100. Sem isto, tirar a fonte ficaria pendente para sempre."""
        said = "Unsupported delete request. Object with ID '102290129340398' does not exist, cannot be loaded due to missing permissions"
        with FakeServer(lambda seen: (400, {"error": {"message": said, "type": "GraphMethodException", "code": 100}})) as server:
            with self.at({"graph.facebook.com": server}):
                self.good(self.call("unregister", access=ACCESS, registered={"id": ACCOUNT}))
                self.assertEqual(self.call("register", access=ACCESS, address=ADDRESS).error["kind"], "stop")

    def test_what_the_person_does_at_meta(self):
        """O endereço do app só muda na tela da Meta. O de outro sistema não é trocado, nem aparece inteiro: ele pode levar uma chave."""
        for sends_to, extra in (
            ({}, ""), ({"application": ""}, ""), ({"application": "https://bot.example.com/hook?key=abc"}, "bot.example.com"),
            ({"application": ADDRESS, "whatsapp_business_account": "https://crm.example.com/k3y"}, "crm.example.com"),
            ({"application": ADDRESS, "phone_number": "https://crm.example.com/k3y"}, "crm.example.com"),
        ):
            with self.subTest(sends_to):
                meta = Meta(**sends_to)
                error = self.run_at(meta, "register", address=ADDRESS).error
                self.assertEqual((error["kind"], meta.asked), ("stop", ["GET /v27.0/106540352242922"]))
                self.assertIn("Use cases, Customize, Configuration. Set the callback URL to the address of this source", error["text"])
                self.assertIn(f"It sends to {extra} now" if extra else 'turn on "messages".$', f"{error['text']}$")
                self.assertNotIn("k3y", error["text"])
                self.assertNotIn("key=abc", error["text"])

    # O login -------------------------------------------------------------------------------------------------------------------------
    def test_the_account_has_a_name(self):
        self.assertEqual(self.good(self.run_at(Meta(), "test")).value, {"account": "Acme"})
        self.assertEqual([one["on"] for one in self.connector().settings], ["connection"])  # o id vem em `ctx.values`

    def test_an_account_typed_wrong(self):
        for typed in ("", "Acme", "102290129340398/subscribed_apps?x="):
            meta = Meta()
            error = self.run_at(meta, "test", access={**ACCESS, "values": {"account_id": typed}}).error
            self.assertEqual((error["kind"], meta.asked), ("stop", []))
            self.assertIn("has only numbers", error["text"])

    def test_what_meta_refuses(self):
        """A Meta diz o que houve no código do erro: com o login vencido ou com pedidos demais o status também pode ser 400."""
        for answer, kind, said in (
            (refused(400, 190, "Error validating access token: Session has expired"), "sign_in", "Make a new one"),
            (refused(401, 0, "We were unable to authenticate the app user."), "sign_in", "Make a new one"),
            (refused(400, 80007, "The WhatsApp Business Account has reached its rate limit."), "retry", "Meta is busy"),
            (refused(403, 4, "Application request limit reached"), "retry", "Meta is busy"),
            (refused(403, 200, "You do not have the necessary permissions"), "stop", "Meta refused: You do not have the"),
            (refused(400, 100, "Unsupported get request. Object with ID '1' does not exist"), "stop", "does not exist"),
        ):
            error = self.run_at(Meta(refuse=[answer]), "test").error
            self.assertEqual(error["kind"], kind, answer)
            self.assertIn(said, error["text"])
        busy = Meta(refuse=[refused(429, 4, "Application request limit reached"), refused(503, 2, "Service temporarily unavailable")])
        self.assertEqual(self.good(self.run_at(busy, "test")).value, {"account": "Acme"})


if __name__ == "__main__":
    unittest.main()
