"""HubSpot contra uma conta de mentira, que filtra, ordena e pagina como a de verdade."""
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from unittest import mock

from racky.engine import worker
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

ACCESS = {"headers": {"Authorization": "Bearer test"}}
NOW, DAY = 1798027200, 86400
AGAIN = {"retry-after": "0"}
KEY = {"contacts": "contact_id", "companies": "company_id", "deals": "deal_id"}
STAGES = [{"id": "default", "label": "Sales Pipeline", "stages": [{"id": "contractsent", "label": "Contract Sent"}]},
          {"id": "36573451", "label": "Renewals", "stages": [{"id": "94823791", "label": "Signed"}]}]


def iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def refused(status, message, **more):
    return status, {"status": "error", "message": message, "correlationId": "c033cdaa-2c40-4a64-ae48-b4cec88dad24", **more}, AGAIN


def busy(policy):
    return refused(429, f"You have reached your {policy} limit.", errorType="RATE_LIMIT", policyName=policy)


class Account:
    """`links`: a empresa principal de cada um. `merged`: o id que ficou no lugar de cada um que foi juntado a outro. `falls`: depois de
    quantos pedidos ela para de responder."""

    def __init__(self, refuse=(), falls=999):
        self.records = {table: {} for table in KEY}
        self.archived = {table: [] for table in KEY}
        self.links, self.merged, self.stages, self.refuse, self.falls, self.asked = {}, {}, STAGES, list(refuse), falls, []

    def put(self, table, *ids, ago=DAY, **properties):
        for id in ids:
            known = self.records[table].get(id, {}).get("properties", {})
            changed = {"lastmodifieddate" if table == "contacts" else "hs_lastmodifieddate": iso(NOW - ago), "hs_object_id": id}
            self.records[table][id] = {"id": id, "properties": {**known, **changed, **properties}, "archived": False}
        return self

    def names(self, table):
        """Os pedidos já feitos, sem os da empresa, para contar quem foi perguntado."""
        return [path for path, _ in self.asked if path.startswith(f"/crm/objects/2026-09/{table}")]

    def answer(self, seen):
        assert seen.headers["authorization"] == "Bearer test"
        asked = seen.json() if seen.body else seen.query
        self.asked.append((seen.path, asked))
        if self.refuse:
            return self.refuse.pop(0)
        if len(self.asked) > self.falls:
            return refused(500, "internal error")
        if seen.path == "/account-info/2026-09/details":
            return 200, {"portalId": 62515, "accountType": "STANDARD", "companyCurrency": "USD", "portalName": "Acme"}
        if seen.path == "/crm/pipelines/2026-09/deals":
            return 200, {"results": self.stages}
        _, _, what, _, table, *rest = seen.path.split("/")
        if what == "associations":
            return self.companies(table, [one["id"] for one in asked["inputs"]])
        if rest == ["search"]:
            return self.search(table, asked)
        if rest == ["batch", "read"]:
            return self.read(table, asked)
        return self.deleted(table, asked)

    def search(self, table, asked):
        changed = "lastmodifieddate" if table == "contacts" else "hs_lastmodifieddate"
        assert asked["sorts"] == [{"propertyName": "hs_object_id", "direction": "ASCENDING"}]
        assert "after" not in asked and asked["limit"] <= 200
        after, *since = asked["filterGroups"][0]["filters"]
        assert (after["propertyName"], after["operator"]) == ("hs_object_id", "GT")
        assert all((one["propertyName"], one["operator"]) == (changed, "GTE") for one in since)
        least = iso(int(since[0]["value"]) / 1000) if since else ""
        found = [one for id, one in self.records[table].items() if int(id) > int(after["value"]) and one["properties"][changed] >= least]
        found = sorted(found, key=lambda one: int(one["id"]))
        more = {"paging": {"next": {"after": str(asked["limit"])}}} if len(found) > asked["limit"] else {}
        return 200, {"total": len(found), "results": [self.only(one, asked) for one in found[:asked["limit"]]], **more}

    def only(self, one, asked):
        return {**one, "properties": {name: one["properties"].get(name) for name in [*asked["properties"], "hs_object_id"]}}

    def read(self, table, asked):
        """Um id que foi juntado a outro traz o registro que ficou. O que não existe vem como erro, dentro de uma resposta que deu certo."""
        ids = [one["id"] for one in asked["inputs"]]
        assert 0 < len(ids) <= 100
        found = [self.records[table].get(self.merged.get(id, id)) for id in ids]
        lost = [id for id, one in zip(ids, found) if not one]
        errors = {"numErrors": 1, "errors": [{"status": "error", "category": "OBJECT_NOT_FOUND", "context": {"ids": lost}}]} if lost else {}
        return 207 if lost else 200, {"status": "COMPLETE", "results": [self.only(one, asked) for one in found if one], **errors}

    def deleted(self, table, asked):
        assert asked["archived"] == "true" and int(asked["limit"]) <= 100
        found = [id for id in self.archived[table] if int(id) > int(asked.get("after", 0))]
        page = found[:int(asked["limit"])]
        more = {"paging": {"next": {"after": page[-1]}}} if len(found) > len(page) else {}
        return 200, {"results": [{"id": id, "properties": {}, "archived": True, "archivedAt": iso(NOW - DAY)} for id in page], **more}

    def companies(self, table, ids):
        """Cada um tem também uma empresa que não é a principal, e um rótulo da conta com o mesmo número da principal."""
        main = {"contacts": 1, "deals": 5}[table]

        def kind(number, category="HUBSPOT_DEFINED"):
            return {"category": category, "typeId": number, "label": None}
        results = [{"from": {"id": id}, "to": [{"toObjectId": self.links[id], "associationTypes": [kind(279), kind(main)]},
                                               {"toObjectId": 77, "associationTypes": [kind(279), kind(main, "USER_DEFINED")]}]}
                   for id in ids if id in self.links]
        return 200 if len(results) == len(ids) else 207, {"status": "COMPLETE", "results": results}


class HubSpotTests(LibraryCase):
    app = "hubspot"

    @property
    def module(self):
        return worker._module(str(self.folder), "connector.py")

    def run_at(self, account, do, page=200, read=100, **job):
        with mock.patch.multiple(self.module, PAGE=page, READ=read), FakeServer(account.answer) as server, \
             self.at({"api.hubapi.com": server}):
            return self.call(do, access=ACCESS, **job)

    def came(self, account, *body):
        event = {"type": body[0].get("subscriptionType", ""), "body": list(body)}
        return self.good(self.run_at(account, "rows", event=event))

    def whole(self):
        """Uma conta com os registros dos exemplos, na forma em que o HubSpot guarda: a empresa e os nomes ficam fora do registro."""
        account = Account()
        for table in KEY:
            for one in self.sample(f"{table}.json"):
                if one.pop("company_id", None):
                    account.links[one["id"]] = 5790939450
                one.pop("names", None)
                account.records[table][one["id"]] = one
        return account

    # A pergunta ------------------------------------------------------------------------------------------------------------------
    def test_the_samples_are_what_the_connector_brings(self):
        got = self.good(self.run_at(self.whole(), "fetch"))
        for table in KEY:
            self.assertEqual(got.raw(table), self.sample(f"{table}.json"))

    def test_clean_columns(self):
        got = self.good(self.run_at(self.whole(), "fetch"))
        ana, liam = got.rows("contacts")
        self.assertEqual(ana, {
            "contact_id": "151", "email": "ana.souza@example.com", "first_name": "Ana", "last_name": "Souza", "phone": "(11) 5550-0134",
            "company_id": "5790939450", "company_name": "Acme Brasil", "job_title": "Head of Data", "lifecycle_stage": "customer",
            "lead_status": "CONNECTED", "source": "ORGANIC_SEARCH", "city": "São Paulo", "state": "SP", "country": "Brazil",
            "owner_id": "910901", "created_at": datetime(2026, 12, 1, 12, 30, 0, 415000, tzinfo=UTC),
            "updated_at": datetime(2026, 12, 20, 18, 0, 28, 877000, tzinfo=UTC)})
        self.assertEqual((liam["last_name"], liam["phone"], liam["company_id"]), ("O'Brien", "+353 20 910 1234", None))
        acme, holding = got.rows("companies")
        self.assertEqual((acme["company_id"], acme["parent_company_id"], acme["annual_revenue"], acme["employees"]),
                         ("5790939450", "6675245424", Decimal("12000000.00"), Decimal(250)))
        self.assertEqual((holding["company_name"], holding["annual_revenue"]), ("Acme Holding", None))
        plan, renewal = got.rows("deals")
        sent = {"deal_id": "7891023", "amount": Decimal("1500.00"), "currency": "USD", "pipeline": "Sales Pipeline",
                "stage": "Contract Sent", "stage_id": "contractsent", "probability": Decimal(90), "closed": False, "won": False}
        self.assertEqual({name: plan[name] for name in sent}, sent)
        self.assertEqual((renewal["amount"], renewal["amount_in_company_currency"], renewal["pipeline"], renewal["stage"], renewal["won"]),
                         (Decimal("42000.50"), Decimal("7770.0925"), "Renewals", "Signed", True))
        self.assertEqual(renewal["company_id"], "5790939450")
        self.assertEqual(renewal["closes_at"], datetime(2026, 12, 19, 13, 37, 55, 212000, tzinfo=UTC))

    def test_every_column_is_asked_for(self):
        for table, what in self.connector().gives.items():
            used = {path.strip().removeprefix("properties.") for how in what["fields"].values() for path in how.get("from", "").split("|")
                    if path.strip().startswith("properties.")}
            self.assertEqual({*used, "hs_merged_object_ids"}, set(self.module.PROPERTIES[table]))

    def test_pages_follow_the_ids_and_then_only_what_changed(self):
        account = Account().put("contacts", "9", "10", "100", "57156923994", "60250000103")  # como texto, "9" viria depois de "10"
        first = self.good(self.run_at(account, "fetch", page=2))
        self.assertEqual([one["id"] for one in first.raw("contacts")], ["9", "10", "100", "57156923994", "60250000103"])
        since = (NOW - 300) * 1000
        self.assertEqual([page["cursor"]["contacts"] for page in first.pages[:3]], [
            {"since": None, "id": "10", "next": since}, {"since": None, "id": "57156923994", "next": since}, {"since": since}])
        account.put("contacts", "10", ago=301).put("contacts", "100", ago=299)
        news = self.good(self.run_at(account, "fetch", cursor=first.cursor, now=NOW + 900))
        self.assertEqual([one["id"] for one in news.raw("contacts")], ["100"])
        self.assertEqual(news.cursor["contacts"], {"since": (NOW + 600) * 1000})

    def test_a_stop_at_any_point_loses_nothing(self):
        for falls in range(1, 17):  # dezesseis pedidos leem tudo
            with self.subTest(falls=falls):
                account = Account(falls=falls).put("contacts", "1", "2", "3", "4", "5").put("deals", "7", "8", "9").put("companies", "6")
                account.archived["contacts"] = ["11", "12", "13"]
                first = self.run_at(account, "fetch", page=2, read=2)
                self.assertEqual(first.error and first.error["kind"], "retry" if falls < 16 else None)
                account.falls = 999
                account.put("contacts", "1", ago=-1, firstname="New")  # muda depois que a leitura já passou por ele
                rest = self.good(self.run_at(account, "fetch", page=2, read=2, cursor=first.cursor))
                last = self.good(self.run_at(account, "fetch", page=2, read=2, cursor=rest.cursor, now=NOW + 900))
                pages = [*first.pages, *rest.pages, *last.pages]
                came = {(table, row["id"]) for page in pages for table, some in page["tables"].items() for row in some["rows"]}
                self.assertEqual(came, {*(("contacts", id) for id in ("1", "2", "3", "4", "5", "11", "12", "13")), ("companies", "6"),
                                        *(("deals", id) for id in ("7", "8", "9"))})
                names = [row["properties"]["firstname"] for got in (first, rest, last) for row in got.raw("contacts") if row["id"] == "1"]
                self.assertEqual(names[-1], "New")

    def test_an_empty_account(self):
        account = Account()
        got = self.good(self.run_at(account, "fetch"))
        self.assertEqual([page["tables"] for page in got.pages], [{}] * 6)
        self.assertFalse([path for path, _ in account.asked if "associations" in path])
        again = self.good(self.run_at(account.put("contacts", "1", ago=0), "fetch", cursor=got.cursor))
        self.assertEqual([one["id"] for one in again.raw("contacts")], ["1"])

    def test_a_record_with_almost_nothing(self):
        account = Account()
        for table in KEY:
            account.put(table, "1")
        got = self.good(self.run_at(account, "fetch"))
        for table, key in KEY.items():
            filled = {name: value for name, value in got.rows(table)[0].items() if value is not None}
            self.assertEqual(filled, {key: "1", "updated_at": datetime.fromtimestamp(NOW - DAY, UTC)})

    def test_numbers_lose_the_trace_of_the_floating_point(self):
        account = Account().put("deals", "1", amount="1049.9999999999998863131622783839702606201171875", hs_deal_stage_probability=(
            "0.299999999999999988897769753748434595763683319091796875"), amount_in_home_currency="0")
        row = self.good(self.run_at(account, "fetch")).rows("deals")[0]
        self.assertEqual((row["amount"], row["probability"]), (Decimal("1050.00"), Decimal(30)))
        self.assertEqual(row["amount_in_company_currency"], 0)

    def test_a_stage_with_a_new_name_brings_the_deals_again(self):
        account = Account().put("deals", "1", dealstage="contractsent", pipeline="default").put("contacts", "2")
        first = self.good(self.run_at(account, "fetch"))
        quiet = self.good(self.run_at(account, "fetch", cursor=first.cursor))
        self.assertEqual((quiet.raw("deals"), quiet.raw("contacts")), ([], []))
        account.stages = [{**STAGES[0], "stages": [{"id": "contractsent", "label": "Waiting for signature"}]}]
        again = self.good(self.run_at(account, "fetch", cursor=quiet.cursor))
        self.assertEqual(([one["stage"] for one in again.rows("deals")], again.raw("contacts")), (["Waiting for signature"], []))
        lost = self.good(self.run_at(account.put("deals", "1", dealstage="gone"), "fetch")).rows("deals")[0]
        self.assertEqual((lost["stage"], lost["stage_id"]), ("gone", "gone"))

    def test_what_was_deleted_leaves_once_a_day(self):
        account = Account().put("contacts", "1")
        account.archived.update(contacts=["2", "3", "4"], deals=["5"])
        first = self.good(self.run_at(account, "fetch", read=2))
        self.assertEqual(first.raw("contacts")[1:], [{"id": id, "_deleted": True} for id in ("2", "3", "4")])
        self.assertEqual(first.raw("deals"), [{"id": "5", "_deleted": True}])
        soon = self.good(self.run_at(account, "fetch", cursor=first.cursor, now=NOW + DAY / 2 - 1))
        self.assertFalse(soon.raw("deals"))
        tomorrow = self.good(self.run_at(account, "fetch", cursor=soon.cursor, now=NOW + DAY / 2))
        self.assertEqual(len(tomorrow.raw("deals")), 1)

    def test_what_was_merged_into_another_leaves(self):
        account = Account().put("contacts", "60250000103", hs_merged_object_ids=";148;149;60250000103")
        kept, *gone = self.good(self.run_at(account, "fetch")).raw("contacts")
        self.assertEqual((kept["id"], gone), ("60250000103", [{"id": "148", "_deleted": True}, {"id": "149", "_deleted": True}]))

    def test_it_starts_where_the_person_asked(self):
        """Meia-noite de 24 de outubro em São Paulo são três da manhã em UTC, 60,375 dias antes do meio-dia de 23 de dezembro."""
        account = Account().put("contacts", "1", ago=DAY * 60.375 + 1).put("contacts", "2", ago=DAY * 60.375)
        for asked in ("60d", "2026-10-24"):
            got = self.good(self.run_at(account, "fetch", config={"start_from": asked}, zone="America/Sao_Paulo"))
            self.assertEqual([one["id"] for one in got.raw("contacts")], ["2"])

    def test_only_the_chosen_tables_are_asked(self):
        account = self.whole()
        got = self.good(self.run_at(account, "fetch", tables=["companies"]))
        self.assertEqual({table for page in got.pages for table in page["tables"]}, {"companies"})
        self.assertTrue(all(path.startswith("/crm/objects/2026-09/companies") for path, _ in account.asked), account.asked)
        account.asked.clear()
        body = [{"subscriptionType": "deal.creation", "objectId": 7891023}, {"subscriptionType": "company.creation", "objectId": 5790939450}]
        got = self.good(self.run_at(account, "rows", event={"type": "deal.creation", "body": body}, tables=["companies"]))
        self.assertEqual((list(got.value), [path for path, _ in account.asked]), (["companies"], ["/crm/objects/2026-09/companies/batch/read"]))

    # Os avisos -------------------------------------------------------------------------------------------------------------------
    def test_every_event_becomes_clean_columns(self):
        account = self.whole().put("contacts", "60250000103", email="ana@example.com")
        account.merged = dict.fromkeys(("148", "149"), "60250000103")
        gone = {"_deleted": True}
        expected = {
            "object.creation": {"contacts": [{"contact_id": "57156923994", "first_name": "Liam"}],
                                "deals": [{"deal_id": "7891023", "stage": "Contract Sent", "company_id": "5790939450"}]},
            "object.propertyChange": {"deals": [{"deal_id": "7891023", "amount": Decimal("1500.00")}]},
            "object.associationChange": {"contacts": [{"contact_id": "151", "company_id": "5790939450"}]},
            "object.deletion": {"companies": [{"company_id": "8842120917", **gone}]},
            "object.merge": {"contacts": [{"contact_id": "60250000103", "email": "ana@example.com"},
                                          {"contact_id": "148", **gone}, {"contact_id": "149", **gone}]},
            "object.restore": {"companies": [{"company_id": "6675245424", "company_name": "Acme Holding"}]},
            "contact.privacyDeletion": {"contacts": [{"contact_id": "102", **gone}]},
        }
        self.assertEqual(list(expected), list(self.connector().receives["events"]))
        for type, tables in expected.items():
            with self.subTest(type):
                got = self.came(account, *self.sample(type.replace(".", "-").lower() + ".json")["body"])
                self.assertEqual(set(got.value), set(tables))
                for table, wanted in tables.items():
                    rows = {row[KEY[table]]: {**row, **({"_deleted": True} if raw.get("_deleted") else {})}
                            for raw, row in zip(got.raw(table), got.rows(table))}
                    self.assertEqual([{name: rows[one[KEY[table]]].get(name) for name in one} for one in wanted], wanted)
                    self.assertEqual({id for id, row in rows.items() if row.get("_deleted")},
                                     {one[KEY[table]] for one in wanted if one.get("_deleted")})

    def test_the_older_names_of_the_events_work_too(self):
        account = self.whole()
        for type, id, table, count in (
            ("contact.creation", 151, "contacts", 1), ("company.propertyChange", 5790939450, "companies", 1),
            ("deal.restore", 7891023, "deals", 1), ("deal.deletion", 5, "deals", 1), ("contact.creation", 5, "contacts", 0),
        ):
            for name in ("subscriptionType", "eventType"):  # a documentação mostra os dois
                with self.subTest(type, name=name):
                    self.assertEqual(len(self.came(account, {name: type, "objectId": id}).raw(table)), count)

    def test_what_counts_is_how_the_record_is_now(self):
        """O aviso de que apagaram pode chegar atrasado, depois que o registro voltou; ou junto de outros sobre o mesmo registro."""
        account = Account().put("contacts", "1", firstname="Ana")
        late = {"subscriptionType": "object.deletion", "objectTypeId": "0-1", "objectId": 1}
        self.assertEqual([one.get("_deleted") for one in self.came(account, late).raw("contacts")], [None])
        change = {"subscriptionType": "object.propertyChange", "objectTypeId": "0-1", "objectId": 2, "propertyName": "email"}
        for body in ([change, {**late, "objectId": 2}], [{**late, "objectId": 2}, change]):
            self.assertEqual(self.came(account, *body).raw("contacts"), [{"id": "2", "_deleted": True}])

    def test_a_hundred_events_ask_little(self):
        account = Account().put("contacts", *map(str, range(1, 251)))
        change = {"subscriptionType": "object.propertyChange", "objectTypeId": "0-1", "propertyName": "email"}
        got = self.came(account, *({**change, "objectId": id} for id in [*range(1, 251), *range(1, 251)]))
        self.assertEqual((len(got.raw("contacts")), len(account.names("contacts"))), (250, 3))
        account.asked.clear()
        ticket = {"subscriptionType": "object.creation", "objectTypeId": "0-5", "objectId": 1}
        self.assertEqual((self.came(account, ticket).value, account.asked), ({}, []))

    # As recusas ------------------------------------------------------------------------------------------------------------------
    def test_too_many_requests(self):
        account = Account(refuse=[busy("TEN_SECONDLY_ROLLING")] * 3).put("contacts", "1")
        self.assertEqual(len(self.good(self.run_at(account, "fetch")).raw("contacts")), 1)
        self.assertEqual(self.run_at(Account(refuse=[busy("TEN_SECONDLY_ROLLING")] * 9), "fetch").error["kind"], "retry")
        account = Account(refuse=[(200, {"results": STAGES}), refused(502, "internal error")]).put("contacts", "1")
        self.assertEqual(len(self.good(self.run_at(account, "fetch")).raw("contacts")), 1)
        spent = self.run_at(Account(refuse=[busy("DAILY")] * 9), "fetch").error
        self.assertEqual((spent["kind"], spent["text"], spent["after"]), ("retry", "HubSpot's daily limit is used up.", 3600))

    def test_what_passes_by_itself_is_asked_again(self):
        """423: muita coisa em pouco tempo, dois segundos bastam. 477: a conta está mudando de lugar, e o HubSpot diz quanto esperar."""
        for refusal, after in ((refused(423, "Locked"), 0), ((477, {"message": "Migration in progress"}, {"retry-after": "7200"}), 7200)):
            error = self.run_at(Account(refuse=[refusal]), "fetch").error
            self.assertEqual((error["kind"], error["after"]), ("retry", after), error)

    def test_a_refusal_tells_what_to_do(self):
        scopes = refused(403, "This app hasn't been granted all required scopes to make this call.", category="MISSING_SCOPES")
        got = self.run_at(Account(refuse=[scopes]), "fetch").error
        self.assertEqual((got["kind"], got["text"]), ("stop", (
            "HubSpot refused: This app hasn't been granted all required scopes to make this call. "
            "The key needs crm.objects.contacts.read, crm.objects.companies.read and crm.objects.deals.read.")))
        for table, needs in ("companies", "crm.objects.companies.read"), ("deals", "crm.objects.companies.read and crm.objects.deals.read"):
            text = self.run_at(Account(refuse=[scopes]), "fetch", tables=[table]).error["text"]
            self.assertTrue(text.endswith(f"make this call. The key needs {needs}."), text)
        got = self.run_at(Account(refuse=[refused(400, "There was a problem with the request.")]), "fetch").error
        self.assertEqual((got["kind"], got["text"]), ("stop", "HubSpot refused: There was a problem with the request."))
        self.assertEqual(self.run_at(Account(refuse=[refused(401, "The key is expired.")]), "fetch").error["kind"], "sign_in")

    def test_the_account_has_a_name_even_when_the_key_cannot_read_it(self):
        bare = 200, {"portalId": 62515, "accountType": "STANDARD"}
        for answers, name in ([], "Acme"), ([bare], "HubSpot 62515"), ([refused(403, "No.")], "HubSpot"):
            self.assertEqual(self.good(self.run_at(Account(answers), "test")).value, {"account": name})
        self.assertEqual(self.run_at(Account([refused(401, "No.")]), "test").error["kind"], "sign_in")


if __name__ == "__main__":
    unittest.main()
