"""O conector do S3 contra um bucket de mentira que confere a assinatura, as condições e as listas como o de verdade."""

import base64
import csv
import datetime as dt
import gzip
import hashlib
import hmac
import io
import json
import re
import time
import tracemalloc
import unittest
import urllib.parse
import zipfile
import zoneinfo
from decimal import Decimal
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

from racky import values
from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase

HOST = "acme-archive.s3.us-east-1.amazonaws.com"
NOW = 1798027200  # 23 de dezembro de 2026, 12:00 UTC
UTC = dt.timezone.utc


class Bucket:
    """`files[nome] = {"body", "etag", "at", "note", "type", "class"}`. `before(seen)` roda antes de cada pedido e pode responder por ele."""

    def __init__(self, keys=None, **files):
        self.keys = keys or {"key-id": "key-secret"}
        self.files, self.clock, self.page, self.before = {}, NOW, 1000, lambda seen: None
        for name, body in files.items():
            self.put(name, body)

    def put(self, name, body, at=None, **more):
        body = body.encode() if isinstance(body, str) else body
        self.files[name] = {"body": body, "etag": f'"{hashlib.md5(body).hexdigest()}"', "at": self.clock if at is None else at, **more}

    def answer(self, seen):
        return self.before(seen) or self._signed(seen) or getattr(self, f"_{seen.method.lower()}")(seen, seen.path[1:])

    def _get(self, seen, key):
        if not key:
            return self._list(seen.query)
        file = self.files.get(key)
        if file is None:
            return refusal(404, "NoSuchKey", "The specified key does not exist.")
        if file.get("class") in ("GLACIER", "DEEP_ARCHIVE") or file.get("archived"):
            return refusal(403, "InvalidObjectState", "The operation is not valid for the object's access tier")
        encoding = seen.query.get("response-content-encoding") or file.get("encoding")
        return 200, file["body"], {"etag": file["etag"], **file.get("note", {}), **({"content-encoding": encoding} if encoding else {})}

    def _put(self, seen, key):
        old, wanted, absent = self.files.get(key), seen.headers.get("if-match"), seen.headers.get("if-none-match")
        if wanted and old is None:
            return refusal(404, "NoSuchKey", "The specified key does not exist.")
        if wanted and old["etag"] != wanted or absent == "*" and old:
            return refusal(412, "PreconditionFailed", "At least one of the pre-conditions you specified did not hold")
        if base64.b64decode(seen.headers["x-amz-checksum-sha256"]) != hashlib.sha256(seen.body).digest():
            return refusal(400, "BadDigest", "The sha256 you specified did not match")
        note = {name: value for name, value in seen.headers.items() if name.startswith("x-amz-meta-")}
        if sum(len(name) - len("x-amz-meta-") + len(value) for name, value in note.items()) > 2048:
            return refusal(400, "MetadataTooLarge", "Your metadata headers exceed the maximum allowed metadata size")
        self.put(key, seen.body, note=note, type=seen.headers["content-type"])
        return 200, "", {"etag": self.files[key]["etag"]}

    def _list(self, query):
        if query["encoding-type"] != "url" or query["list-type"] != "2":
            return refusal(400, "InvalidArgument", "bad list")
        names = sorted((name for name in self.files if name.startswith(query["prefix"])), key=str.encode)
        start = int(query.get("continuation-token", "0-token").partition("-")[0])
        size = min(int(query["max-keys"]), self.page)
        some, more = names[start:start + size], start + size < len(names)
        items = "".join(
            f"<Contents><Key>{escape(urllib.parse.quote_plus(name, safe='/'))}</Key><LastModified>{stamp(self.files[name]['at'])}</LastModified>"
            f"<ETag>{escape(self.files[name]['etag'])}</ETag><Size>{len(self.files[name]['body'])}</Size>"
            f"<StorageClass>{self.files[name].get('class', 'STANDARD')}</StorageClass></Contents>" for name in some)
        token = f"<NextContinuationToken>{start + size}-token/+=</NextContinuationToken>" if more else ""
        return 200, (f'<?xml version="1.0" encoding="UTF-8"?>\n<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>acme-archive'
                     f"</Name><IsTruncated>{str(more).lower()}</IsTruncated>{token}{items}</ListBucketResult>"), {"content-type": "application/xml"}

    def _signed(self, seen):
        """A conta da página "Authenticating Requests: Using the Authorization Header", refeita sem o nosso código."""
        told = re.fullmatch(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([a-z0-9-]+)/s3/aws4_request, ?SignedHeaders=([a-z0-9;-]+), ?"
                            r"Signature=([0-9a-f]{64})", seen.headers.get("authorization", ""))
        if not told or seen.headers["x-amz-content-sha256"] != hashlib.sha256(seen.body).hexdigest():
            return refusal(403, "AccessDenied", "Access Denied")
        if abs(dt.datetime.strptime(seen.headers["x-amz-date"] + "+0000", "%Y%m%dT%H%M%SZ%z").timestamp() - time.time()) > 900:
            return refusal(403, "RequestTimeTooSkewed", "The difference between the request time and the current time is too large.")
        id, day, region, names, signature = told.groups()
        if id not in self.keys:
            return refusal(403, "InvalidAccessKeyId", "The AWS Access Key Id you provided does not exist in our records.")
        must = {name for name in seen.headers if name == "host" or name.startswith("x-amz-")}
        if must - set(names.split(";")) or region != "us-east-1" or not seen.headers["x-amz-date"].startswith(day):
            return refusal(403, "SignatureDoesNotMatch", "The request signature we calculated does not match")
        query = "&".join(sorted(f"{urllib.parse.quote(name, safe='')}={urllib.parse.quote(value, safe='')}" for name, value in seen.query.items()))
        lines = [f"{name}:{' '.join(seen.headers[name].split())}" for name in names.split(";")]
        asked = "\n".join([seen.method, urllib.parse.quote(seen.path, safe="/-_.~"), query, *lines, "", names, seen.headers["x-amz-content-sha256"]])
        text = "\n".join(["AWS4-HMAC-SHA256", seen.headers["x-amz-date"], f"{day}/{region}/s3/aws4_request", hashlib.sha256(asked.encode()).hexdigest()])
        key = f"AWS4{self.keys[id]}".encode()
        for part in (day, region, "s3", "aws4_request", text):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        return None if key.hex() == signature else refusal(403, "SignatureDoesNotMatch", "The request signature we calculated does not match")


def stamp(at):
    return dt.datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def refusal(status, code, message, **headers):
    text = escape(message, {'"': "&quot;"})
    return status, f'<?xml version="1.0"?>\n<Error><Code>{code}</Code><Message>{text}</Message></Error>', headers


def table(text):
    """Um CSV lido por outro programa: o módulo do Python."""
    return list(csv.DictReader(io.StringIO(text.decode(), newline="")))


class Case(LibraryCase):
    app = "s3"

    def setUp(self):
        self.bucket = Bucket()

    def ask(self, do, *, config=None, place=None, keys=True, **job):
        """`self.seen` fica com os pedidos que saíram. O bucket vem da conexão; sem uma, dentro da AWS, vem do pipeline."""
        where, config = {"bucket": "acme-archive", "region": "us-east-1", **(place or {})}, config or {}
        if keys:
            job |= {"connection": "aws-acme", "access": {"values": {**where, "access_key_id": "key-id", "secret_access_key": "key-secret"}}}
        with FakeServer(self.bucket.answer) as server, self.at({HOST: server}):
            got = self.call(do, config=config if keys else {**where, **config}, **job)
        self.seen: list[Seen] = server.seen
        return got

    def module(self):
        return worker._module(str(self.folder), "connector.py")

    def puts(self):
        return [one for one in self.seen if one.method == "PUT"]


HOTELS = [{"hotel": "Copacabana Palace", "price": Decimal("2490.90"), "stars": 5, "collected_on": dt.date(2026, 12, 23)},
          {"hotel": "Ibis, Botafogo", "price": Decimal("309.00"), "stars": None, "collected_on": dt.date(2026, 12, 23)}]


class Write(Case):
    path = "hotels/{date}.csv"

    def send(self, rows, *, run=45, how="append", ids=None, columns=None, at=NOW, now=NOW + 3 * 86400, zone="UTC", **config):
        """Como o motor manda: `_v` é a hora dos dados e `day` o dia da corrida, que não são os de agora, e o id de uma linha é o conteúdo dela
        mais a corrida."""
        batch = values.encode({"_v": at * 1000, **row} for row in rows)
        types = columns or {name: kind for name, kind in batch["types"].items() if name[0] != "_"}
        ids = ids if ids is not None else [values.dumps([run, row]) for row in rows]
        day = dt.datetime.fromtimestamp(now if run is None else at, zoneinfo.ZoneInfo(zone)).date().isoformat()
        return self.ask("write", config={"path": self.path, **config}, run=run, now=now, day=day, zone=zone, batch=batch,
                        table={"name": "archive", "key": [], "how": how, "columns": types, "ids": ids})

    def file(self, name="hotels/2026-12-23.csv"):
        return self.bucket.files[name]["body"]

    def column(self, column="hotel", name="hotels/2026-12-23.csv"):
        return [row[column] for row in table(self.file(name))]

    def test_replace_makes_one_clean_csv(self):
        rows = [{**HOTELS[0], "open": True, "seen_at": dt.datetime(2026, 12, 23, 9, 4, 31, tzinfo=dt.timezone(dt.timedelta(hours=-3))),
                 "tags": ["sea", "pool"], "note": 'He said "nice"\nand left'}, {**HOTELS[1], "open": False, "note": " spaces "}]
        self.good(self.send(rows, how="replace"))
        self.assertEqual(self.file().decode(), (
            "hotel,price,stars,collected_on,open,seen_at,tags,note\n"
            'Copacabana Palace,2490.90,5,2026-12-23,true,2026-12-23T12:04:31Z,"[""sea"",""pool""]","He said ""nice""\nand left"\n'
            '"Ibis, Botafogo",309.00,,2026-12-23,false,,," spaces "\n'))
        self.assertEqual(self.column("note")[0], 'He said "nice"\nand left')
        self.assertEqual(self.bucket.files["hotels/2026-12-23.csv"]["type"], "text/csv; charset=utf-8")
        self.assertEqual([one.method for one in self.seen], ["GET", "PUT"])

    def test_append_ends_each_line_with_its_id(self):
        self.good(self.send(HOTELS, ids=["a", "b"]))
        head, one, two, end = self.file().decode().split("\n")
        self.assertEqual((head, end), ("hotel,price,stars,collected_on,_id", ""))
        self.assertRegex(one, r"^Copacabana Palace,2490\.90,5,2026-12-23,[0-9a-f]{16}$")
        self.assertNotEqual(one[-16:], two[-16:])

    def test_a_repeated_batch_changes_nothing(self):
        for how in ("append", "replace"):
            self.good(self.send(HOTELS, how=how))
            first = self.file()
            self.good(self.send(HOTELS, how=how))
            self.assertEqual(self.file(), first)
            self.assertEqual(self.puts(), [])

    def test_the_batches_of_a_run_go_in_one_file_even_when_all_of_them_repeat(self):
        batches = [[{"hotel": f"Hotel {b}-{i}"} for i in range(3)] for b in range(4)]
        for how in ("append", "replace"):
            for batch in [*batches[:2], *batches]:  # parou depois do segundo, e a corrida recomeçou do primeiro
                self.good(self.send(batch, how=how))
            self.assertEqual(self.column(), [row["hotel"] for batch in batches for row in batch])

    def test_append_adds_another_run_and_a_late_repeat_of_the_first_adds_nothing(self):
        self.good(self.send(HOTELS, run=45))
        self.good(self.send(HOTELS[:1], run=46))
        self.good(self.send(HOTELS, run=45))
        self.assertEqual(self.column(), ["Copacabana Palace", "Ibis, Botafogo", "Copacabana Palace"])

    def test_a_run_made_again_another_day_goes_to_the_file_of_its_data(self):
        """O motor refaz a corrida 45 como 61, com a hora e os ids da 45. Um passo consertado mudou só o preço do segundo hotel."""
        fixed = [HOTELS[0], {**HOTELS[1], "price": Decimal("319.00")}]
        again = {"run": 61, "ids": [values.dumps([45, row]) for row in fixed], "now": NOW + 9 * 86400}
        self.good(self.send(HOTELS))
        self.good(self.send(fixed, **again))
        self.assertEqual(self.column("price"), ["2490.90", "309.00", "319.00"])
        self.good(self.send(HOTELS, how="replace"))
        self.good(self.send(fixed, how="replace", **again))
        self.assertEqual(self.column("price"), ["2490.90", "319.00"])
        self.assertEqual(list(self.bucket.files), ["hotels/2026-12-23.csv"])

    def test_replace_keeps_only_the_last_run(self):
        self.good(self.send(HOTELS, run=45, how="replace"))
        self.good(self.send([{"hotel": "Fasano"}], run=46, how="replace"))
        self.good(self.send([{"hotel": "Emiliano"}], run=46, how="replace"))
        self.assertEqual(self.file().decode(), "hotel\nFasano\nEmiliano\n")

    def test_replace_with_an_empty_run_leaves_the_header(self):
        self.good(self.send(HOTELS, run=45, how="replace"))
        for _ in range(2):
            self.good(self.send([], run=46, how="replace", columns={"hotel": "text", "price": "decimal"}))
            self.assertEqual(self.file(), b"hotel,price\n")
        self.assertEqual(self.puts(), [])

    def test_append_with_no_rows_does_not_make_a_file(self):
        self.good(self.send([], columns={"hotel": "text"}))
        self.assertEqual(self.bucket.files, {})

    def test_equal_rows_are_kept_when_they_are_different_rows(self):
        self.good(self.send([HOTELS[0], HOTELS[0]], ids=["a", "b"]))
        self.good(self.send([HOTELS[0]], ids=["c"]))
        self.assertEqual(len(table(self.file())), 3)

    def test_a_new_column_goes_empty_in_the_rows_that_were_there(self):
        self.good(self.send([{"hotel": "A\nB", "price": Decimal("1.5")}, {"hotel": 'C"D', "price": None}]))
        self.good(self.send([{"price": Decimal("2"), "stars": 4, "hotel": "E"}]))
        self.assertEqual([[row[name] for name in ("hotel", "price", "stars")] for row in table(self.file())],
                         [["A\nB", "1.5", ""], ['C"D', "", ""], ["E", "2", "4"]])
        self.assertTrue(self.file().startswith(b"hotel,price,stars,_id\n"))
        self.assertTrue(all(len(row["_id"]) == 16 for row in table(self.file())))

    def test_a_row_with_one_empty_column_is_still_a_row(self):
        self.good(self.send([{"hotel": None}, {"hotel": "Fasano"}], columns={"hotel": "text"}, how="replace"))
        self.assertEqual(self.file(), b'hotel\n""\nFasano\n')

    def test_json_lines_keep_every_digit_of_a_number(self):
        self.path = "hotels/{date}.jsonl"
        self.good(self.send([{**HOTELS[0], "tags": {"a": 1}, "note": "é \u2028"}, HOTELS[1]], how="replace"))
        lines = self.file("hotels/2026-12-23.jsonl").decode().split("\n")
        self.assertEqual(lines[0], '{"hotel":"Copacabana Palace","price":2490.90,"stars":5,"collected_on":"2026-12-23","tags":{"a":1},"note":"é \u2028"}')
        self.assertEqual(json.loads(lines[1]), {"hotel": "Ibis, Botafogo", "price": 309.0, "stars": None, "collected_on": "2026-12-23", "tags": None,
                                                "note": None})
        self.assertEqual(lines[2:], [""])

    def test_the_date_in_the_path_is_of_the_time_zone_of_the_person(self):
        late = NOW + 13 * 3600  # 24 de dezembro, 01:00 UTC; em São Paulo ainda é dia 23
        self.path = "y={year}/m={month}/d={day}/{hour}h-{run}-{date}.csv"
        self.good(self.send(HOTELS, at=late, zone="America/Sao_Paulo"))
        self.good(self.send(HOTELS, at=late))
        self.assertEqual(sorted(self.bucket.files), ["y=2026/m=12/d=23/22h-45-2026-12-23.csv", "y=2026/m=12/d=24/01h-45-2026-12-24.csv"])

    def test_the_day_of_a_run_is_the_one_the_engine_says(self):
        """A corrida das 23:50 grava depois da meia-noite: o arquivo é o do dia em que ela abriu, também sem linha nenhuma."""
        for how, rows in (("append", HOTELS), ("replace", [])):
            self.bucket.files.clear()
            self.good(self.ask("write", config={"path": self.path}, run=45, day="2026-12-23", zone="America/Sao_Paulo", now=NOW + 15.5 * 3600,
                               batch=values.encode({**row, "_v": int(NOW + 15.5 * 3600) * 1000} for row in rows),
                               table={"name": "archive", "key": [], "how": how, "columns": {"hotel": "text"}}))
            self.assertEqual(list(self.bucket.files), ["hotels/2026-12-23.csv"])

    def test_live_the_day_of_a_row_is_counted_where_the_person_is(self):
        self.good(self.send([{"n": 1, "_v": (NOW + 14 * 3600) * 1000}, {"n": 2, "_v": (NOW + 15 * 3600) * 1000}], run=None, zone="America/Sao_Paulo"))
        self.assertEqual((self.column("n"), self.column("n", "hotels/2026-12-24.csv")), (["1"], ["2"]))

    def test_live_each_row_goes_to_the_file_of_its_own_day(self):
        self.good(self.send([{"n": 1, "_v": (NOW - 86400) * 1000}, {"n": 2, "_v": NOW * 1000}, {"n": 3, "_v": NOW * 1000}], run=None))
        self.assertEqual(self.column("n", "hotels/2026-12-22.csv"), ["1"])
        self.assertEqual(self.column("n"), ["2", "3"])

    def test_live_a_batch_that_comes_back_split_differently_adds_only_what_was_missing(self):
        for self.path, name in (("a/{date}.csv", "a/2026-12-23.csv"), ("a/{date}.jsonl", "a/2026-12-23.jsonl")):
            rows = [{"n": n} for n in range(6)]
            ids = [f"events/{n}" for n in range(6)]
            self.good(self.send(rows[:4], run=None, ids=ids[:4]))
            self.good(self.send(rows[2:], run=None, ids=ids[2:]))
            self.good(self.send(rows[1:3], run=None, ids=ids[1:3]))
            self.assertEqual(self.puts(), [])
            body = self.file(name)
            found = table(body) if name.endswith("csv") else [json.loads(line) for line in body.splitlines()]
            self.assertEqual([int(row["n"]) for row in found], [0, 1, 2, 3, 4, 5], name)
            self.assertEqual(len({row["_id"] for row in found}), 6)
            self.assertEqual(list(found[0])[-1], "_id")
            last = self.good(self.ask("read", config={"path": self.path}, table={"columns": {"n": "integer"}}, limit=1))
            self.assertEqual(last.value["rows"], [{"n": 5}])

    def test_a_new_column_does_not_break_the_ids(self):
        self.good(self.send([{"n": 1}], ids=["a"]))
        self.good(self.send([{"n": 2, "city": "Rio"}], ids=["b"]))
        self.good(self.send([{"n": 1}, {"n": 2, "city": "Rio"}], ids=["a", "b"]))
        self.assertEqual([(row["n"], row["city"]) for row in table(self.file())], [("1", ""), ("2", "Rio")])
        self.assertTrue(self.file().startswith(b"n,city,_id\n"))

    def test_the_person_can_change_how_it_writes(self):
        self.good(self.send([{"n": 1}], run=1, how="replace"))
        self.good(self.send([{"n": 2, "city": "Rio"}], run=2, ids=["b"]))
        self.good(self.send([{"n": 2, "city": "Rio"}], run=2, ids=["b"]))
        self.assertEqual([(row["n"], row["city"], bool(row["_id"])) for row in table(self.file())], [("1", "", False), ("2", "Rio", True)])
        self.good(self.send([{"n": 3}], run=3, how="replace"))
        self.assertEqual(self.file(), b"n\n3\n")

    def test_live_refuses_what_only_a_run_can_do(self):
        self.assertIn('"replace" needs a pipeline that runs on a schedule', self.send(HOTELS, run=None, how="replace").error["text"])
        self.assertIn("{run}", self.send(HOTELS, run=None, path="a/{run}.csv").error["text"])
        self.assertEqual(self.seen, [])

    def test_a_deleted_row_does_not_take_a_line_out_of_a_record(self):
        self.good(self.send([{"n": 1, "_deleted": True}, {"n": 2}], columns={"n": "integer"}))
        self.assertEqual(self.column("n"), ["2"])

    def test_a_file_racky_did_not_write_is_never_touched(self):
        self.bucket.put("hotels/2026-12-23.csv", "my,own,file\n")
        for how in ("append", "replace"):
            error = self.send(HOTELS, how=how).error
            self.assertEqual(error["kind"], "stop")
            self.assertIn("Racky did not write it", error["text"])
            self.assertEqual(self.puts(), [])

    def test_two_writers_never_lose_a_row(self):
        """Outro pipeline grava no mesmo arquivo entre a leitura e a troca: na primeira vez cria o arquivo, na segunda põe mais uma linha."""
        name, note, rivals = "hotels/2026-12-23.csv", {"x-amz-meta-racky": '{"how":"append"}'}, iter([f"x,{'1' * 16}\n", f"y,{'2' * 16}\n"])

        def meanwhile(seen):
            if seen.method == "PUT" and (line := next(rivals, None)):
                self.bucket.put(name, self.bucket.files.get(name, {"body": b"hotel,_id\n"})["body"] + line.encode(), note=note)
        self.bucket.before = meanwhile
        self.good(self.send([{"hotel": "a"}]))
        self.assertEqual(self.column(), ["x", "y", "a"])
        self.assertEqual([one.method for one in self.seen], ["GET", "PUT"] * 3)

    def test_a_file_deleted_in_the_middle_starts_again(self):
        self.good(self.send([{"hotel": "a"}]))
        self.bucket.before = lambda seen: self.bucket.files.clear() if seen.method == "PUT" and "if-match" in seen.headers else None
        self.good(self.send([{"hotel": "b"}]))
        self.assertEqual(self.column(), ["b"])

    def test_a_write_whose_answer_got_lost_is_not_repeated(self):
        """O S3 gravou e a resposta foi um erro: o cliente repete, e a condição faz a repetição não valer."""
        lost = iter([True])

        def breaks(seen):
            if seen.method == "PUT" and next(lost, False):
                self.bucket._put(seen, seen.path[1:])
                return 500, "", {"retry-after": "0"}
        self.bucket.before = breaks
        self.good(self.send(HOTELS))
        self.assertEqual(len(table(self.file())), 2)
        self.assertEqual([one.method for one in self.seen], ["GET", "PUT", "PUT", "GET"])

    def test_a_file_that_never_stops_changing_waits(self):
        self.bucket.before = lambda seen: refusal(409, "ConditionalRequestConflict", "try again") if seen.method == "PUT" else None
        error = self.send(HOTELS).error
        self.assertEqual((error["kind"], error["after"]), ("retry", 60))

    def test_a_full_file_says_how_to_split_it(self):
        self.good(self.send(HOTELS))
        with mock.patch.object(self.module(), "MAX_FILE", 200):
            error = self.send([{"hotel": "x" * 200}], run=46).error
            self.assertEqual(error["kind"], "stop")
            self.assertIn("{hour} or {run}", error["text"])
            self.assertEqual(self.puts(), [])

    def test_too_many_batches_stop_instead_of_repeating_rows(self):
        with mock.patch.object(self.module(), "PIECES", 2):
            self.good(self.send([{"n": 1}], how="replace"))
            self.good(self.send([{"n": 2}], how="replace"))
            self.assertEqual(self.send([{"n": 3}], how="replace").error["kind"], "stop")
            self.good(self.send([{"n": 2}], how="replace"))
            self.assertEqual(self.column("n"), ["1", "2"])
            self.good(self.send([{"n": 4}], run=46, how="replace"))
            self.assertEqual(self.column("n"), ["4"])

    def test_the_note_of_a_long_run_fits_in_the_metadata(self):
        self.bucket.put("hotels/2026-12-23.csv", "n\n1\n", note={"x-amz-meta-racky": json.dumps({"run": 45, "done": "1234567_" * 239})})
        self.good(self.send([{"n": 2}], how="replace"))  # o bucket de mentira recusa mais de 2 KB
        self.assertEqual(len(json.loads(self.bucket.files["hotels/2026-12-23.csv"]["note"]["x-amz-meta-racky"])["done"]), 240 * 8)
        self.assertEqual(self.column("n"), ["1", "2"])

    def test_a_huge_cell_survives(self):
        big = 'line "one"\n' * 20_000
        self.good(self.send([{"note": big}]))
        self.good(self.send([{"note": "b", "n": 1}]))
        got = self.good(self.ask("read", config={"path": self.path}, table={"columns": {"note": "text", "n": "integer"}}, limit=5))
        self.assertEqual(values.decode(got.value), [{"note": "b", "n": 1}, {"note": big, "n": None}])

    def test_the_path_is_checked_before_anything_is_sent(self):
        for path, why in ((None, "must end in"), ("a/b.parquet", "must end in"), ("a/{day_of_week}.csv", "does not know"), ("a/{date.csv", "does not know"),
                          ("a//b.csv", "not a valid"), ("a/../b.csv", "not a valid"), ("a\nb.csv", "not a valid"), ("x" * 1000 + ".csv", "not a valid")):
            for do in ("prepare", "write"):
                got = self.ask(do, config={"path": path}, table={"how": "append", "columns": {}, "ids": []}, run=1, batch={"rows": []})
                self.assertIn(why, got.error["text"], path)
                self.assertEqual(self.seen, [])
        self.good(self.ask("prepare", config={"path": "/a/{date}.csv"}, table={"columns": {}}))

    def test_strange_names_are_signed_the_way_s3_checks(self):
        self.good(self.send(HOTELS, path="preços do dia/(a+b) = 50%&~*'!/{date}.csv"))
        self.assertEqual(list(self.bucket.files), ["preços do dia/(a+b) = 50%&~*'!/2026-12-23.csv"])

    def test_the_last_rows_come_back_typed_and_newest_first(self):
        types = {"hotel": "text", "price": "decimal", "stars": "integer", "collected_on": "date", "open": "boolean", "tags": "json"}
        rows = [{**HOTELS[0], "open": True, "tags": ["sea"]}, {**HOTELS[1], "open": False, "tags": None}]
        for self.path in ("hotels/{date}.csv", "hotels/{date}.jsonl"):
            self.good(self.send(rows, at=NOW - 5 * 86400, columns=types))
            self.good(self.send(rows, at=NOW - 86400, columns=types))
        self.bucket.put("hotels/notes.csv", "not,ours\n", at=NOW + 9)
        for self.path in ("hotels/{date}.csv", "hotels/{date}.jsonl", "hotels/{year}-{month}-{day}.csv"):
            got = self.good(self.ask("read", config={"path": self.path}, table={"columns": types}, limit=1))
            self.assertEqual(values.decode(got.value), [rows[1]])
            self.assertEqual(self.seen[-1].path[:17], "/hotels/2026-12-2")
            got = self.good(self.ask("read", config={"path": self.path}, table={"columns": types}, limit=50))
            self.assertEqual(values.decode(got.value), [rows[1], rows[0]])

    def test_reading_before_the_first_file_is_empty(self):
        got = self.good(self.ask("read", config={"path": "a/{run}.csv"}, table={"columns": {}}, limit=5))
        self.assertEqual(got.value["rows"], [])
        self.assertEqual(self.ask("count", config={"path": "a.csv"}, table={"columns": {}}).error["kind"], "stop")


class Aws(Case):
    def test_the_connection_is_proved_with_one_small_list(self):
        self.bucket = Bucket(**{"a.csv": "x\n1\n", "b.csv": "x\n1\n"})
        self.assertEqual(self.good(self.ask("test")).value, {"account": "acme-archive"})
        self.assertEqual([one.query["max-keys"] for one in self.seen], ["1"])

    def test_each_refusal_says_what_to_do(self):
        denied = 'User: arn:aws:iam::123456789012:user/racky is not authorized to perform: s3:ListBucket on resource: "arn:aws:s3:::acme-archive"'
        for answer, kind, text in (
                (refusal(404, "NoSuchBucket", "The specified bucket does not exist"), "stop", 'S3 has no bucket called "acme-archive"'),
                (refusal(301, "PermanentRedirect", "Use the right endpoint", **{"x-amz-bucket-region": "sa-east-1"}), "stop", "is in sa-east-1, not in us-east-1"),
                ((400, "<Error><Code>AuthorizationHeaderMalformed</Code><Message>m</Message><Region>eu-west-1</Region></Error>"), "stop", "is in eu-west-1"),
                (refusal(403, "AccessDenied", denied), "stop", denied),
                (refusal(403, "InvalidAccessKeyId", "no such key"), "sign_in", "did not accept this key"),
                (refusal(403, "SignatureDoesNotMatch", "wrong"), "sign_in", "did not accept this key"),
                (refusal(403, "RequestTimeTooSkewed", "late"), "retry", "clock"),
                (refusal(400, "KMS.DisabledException", "The key is disabled"), "stop", "S3 refused: The key is disabled"),
                ((503, "<Error><Code>SlowDown</Code></Error>", {"retry-after": "0"}), "retry", "")):
            self.bucket.before = lambda seen: answer
            error = self.ask("test").error
            self.assertEqual(error["kind"], kind, error)
            self.assertIn(text, error["text"])
            self.assertNotIn("key-secret", json.dumps(error))

    def test_a_missing_bucket_is_not_taken_for_a_missing_file(self):
        self.bucket.before = lambda seen: refusal(404, "NoSuchBucket", "The specified bucket does not exist")
        got = self.ask("write", config={"path": "a.csv"}, run=1, batch=values.encode([{"n": 1, "_v": 1}]),
                       table={"how": "append", "columns": {"n": "integer"}})
        self.assertIn("no bucket called", got.error["text"])

    def test_a_wrong_secret_is_refused_by_the_signature(self):
        self.bucket.keys = {"key-id": "another-secret"}
        self.assertEqual(self.ask("test").error["kind"], "sign_in")

    def test_without_a_connection_only_a_pipeline_inside_aws_works(self):
        role = {"AWS_ACCESS_KEY_ID": "role-id", "AWS_SECRET_ACCESS_KEY": "role-secret", "AWS_SESSION_TOKEN": "role-token"}
        self.bucket.keys = {"role-id": "role-secret"}
        with mock.patch.dict("os.environ", role):
            error = self.ask("test", keys=False).error  # neste Mac a conta aberta não é usada sem a pessoa escolher
            self.assertIn("needs a connection", error["text"])
            self.assertEqual(self.seen, [])
        with mock.patch.dict("os.environ", {**role, "RACKY_PLACE": "aws"}):
            self.good(self.ask("test", keys=False))
        self.assertEqual(self.seen[0].headers["x-amz-security-token"], "role-token")

    def test_the_bucket_and_the_region_must_be_names(self):
        for wrong in ({"bucket": "a/b"}, {"bucket": ""}, {"region": "us-east"}, {"region": "evil.example.com/"}):
            self.assertEqual(self.ask("test", place=wrong).error["kind"], "stop")
            self.assertEqual(self.seen, [])

    def test_the_pipeline_cannot_send_the_key_to_another_bucket(self):
        self.good(self.ask("test", config={"bucket": "somebody-else", "region": "eu-west-1"}))
        self.assertEqual([one.path for one in self.seen], ["/"])  # `at` só conhece o endereço do bucket da conexão
        error = self.ask("test", config={"bucket": "acme-archive"}, place={"bucket": ""}).error
        self.assertEqual((error["kind"], self.seen), ("stop", []))


def excel(rows):
    """Um .xlsx pequeno, com texto dentro da célula."""
    lines = "".join("<row>" + "".join(f'<c t="inlineStr"><is><t>{escape(cell)}</t></is></c>' for cell in row) + "</row>" for row in rows)
    main, office = "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    link = "http://schemas.openxmlformats.org/package/2006/relationships"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as book:
        book.writestr("_rels/.rels", f'<Relationships xmlns="{link}"><Relationship Id="a" Type="{office}/officeDocument" Target="xl/workbook.xml"/>'
                                     "</Relationships>")
        book.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{office}"><sheets><sheet name="S" sheetId="1" r:id="a"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{link}"><Relationship Id="a" Type="{office}/worksheet" Target="s.xml"/>'
                                                    "</Relationships>")
        book.writestr("xl/s.xml", f'<worksheet xmlns="{main}"><sheetData>{lines}</sheetData></worksheet>')
    return out.getvalue()


class Read(Case):
    def fetch(self, cursor=None, run=None, now=NOW, zone="UTC", **config):
        return self.ask("fetch", config={"folder": "in/", **config}, cursor=cursor, run=run, now=now, zone=zone)

    def opened(self):
        return [one.path[1:] for one in self.seen if one.path != "/"]

    def test_every_kind_of_file_becomes_rows(self):
        put = self.bucket.put
        put("in/a.csv", "Order;Total\n1001;129,90\n\n1002;58,00\n", at=NOW + 1)
        put("in/b.jsonl", '{"id": 1, "total": 249.90}\n\n{"id": 2, "tags": ["x"]}\n', at=NOW + 2)
        put("in/c.json", '[{"id": 3},\n {"id": 4}]', at=NOW + 3)
        put("in/d.json", '{\n "id": 5,\n "deep": {"a": null}\n}', at=NOW + 4)
        put("in/e.CSV.gz", gzip.compress(b"sku\nA1\n"), at=NOW + 5)
        put("in/f.csv", gzip.compress(b"sku\nB2\n"), at=NOW + 6, encoding="gzip")
        put("in/g.xlsx", excel([["Name", "City"], ["Ana", "Rio"]]), at=NOW + 7)
        put("in/", b"", at=NOW)
        put("in/_SUCCESS", b"", at=NOW)
        put("in/nothing.csv", b"", at=NOW)
        put("in/h.pdf", b"%PDF-1.7", at=NOW + 8)
        put("in/i.parquet", b"PAR1", at=NOW + 9)
        put("in/j.csv", b"old\n1\n", at=NOW + 9, **{"class": "GLACIER"})
        put("out/k.csv", b"other\n1\n")
        got = self.good(self.fetch())
        self.assertEqual([(row["file"], row["line"], row["data"]) for row in got.rows("rows")], [
            ("in/a.csv", 2, {"Order": "1001", "Total": "129,90"}), ("in/a.csv", 4, {"Order": "1002", "Total": "58,00"}),
            ("in/b.jsonl", 1, {"id": 1, "total": "249.90"}), ("in/b.jsonl", 3, {"id": 2, "tags": ["x"]}),
            ("in/c.json", 1, {"id": 3}), ("in/c.json", 2, {"id": 4}), ("in/d.json", 1, {"id": 5, "deep": {"a": None}}),
            ("in/e.CSV.gz", 2, {"sku": "A1"}), ("in/f.csv", 2, {"sku": "B2"}), ("in/g.xlsx", 2, {"Name": "Ana", "City": "Rio"})])
        self.assertEqual(got.log, ["Racky reads CSV, Excel and JSON files that are not archived. Left out: in/h.pdf and 2 more."])

    def test_only_new_and_replaced_files_are_opened(self):
        self.bucket.put("in/a.csv", "n\n1\n")
        self.bucket.put("in/b.csv", "n\n2\n")
        first = self.good(self.fetch())
        self.assertEqual(self.opened(), ["in/a.csv", "in/b.csv"])
        again = self.good(self.fetch(first.cursor))
        self.assertEqual((self.opened(), again.rows("rows")), ([], []))
        self.bucket.clock += 60
        self.bucket.put("in/a.csv", "n\n9\n")
        self.bucket.put("in/c.csv", "n\n3\n")
        third = self.good(self.fetch(again.cursor))
        self.assertEqual([(row["file"], row["data"]["n"]) for row in third.rows("rows")], [("in/a.csv", "9"), ("in/c.csv", "3")])
        self.bucket.clock += 60
        self.bucket.put("in/a.csv", "n\n1\n")  # voltou a ser como era: também é novidade
        self.assertEqual([row["data"]["n"] for row in self.good(self.fetch(third.cursor)).rows("rows")], ["1"])

    def test_a_big_upload_that_ends_after_newer_files_is_not_lost(self):
        self.bucket.put("in/small.csv", "n\n1\n", at=NOW)
        first = self.good(self.fetch())
        self.bucket.put("in/big.csv", "n\n2\n", at=NOW - 6 * 3600)  # o S3 data pelo começo do envio
        self.assertEqual([row["file"] for row in self.good(self.fetch(first.cursor)).rows("rows")], ["in/big.csv"])

    def test_old_files_leave_the_position_and_do_not_come_back(self):
        for day in range(10):
            self.bucket.put(f"in/{9 - day}.csv", f"n\n{day}\n", at=NOW + day * 86400)
        first = self.good(self.fetch())
        self.assertEqual([row["data"]["n"] for row in first.rows("rows")], [str(day) for day in range(10)])
        self.assertLess(len(first.cursor["seen"]), 50)
        self.assertEqual(self.good(self.fetch(first.cursor)).rows("rows"), [])

    def test_the_position_has_a_limit(self):
        for n in range(9):
            self.bucket.put(f"in/{n}.csv", f"n\n{n}\n", at=NOW + n)
        with mock.patch.object(self.module(), "FILES", 4):
            first = self.good(self.fetch())
            self.assertEqual(len(base64.b64decode(first.cursor["seen"])), 4 * 8)
            self.assertEqual(self.good(self.fetch(first.cursor)).rows("rows"), [])

    def test_a_broken_file_is_told_and_does_not_hold_the_others(self):
        self.bucket.put("in/a.csv", "n\n1\n", at=NOW)
        self.bucket.put("in/b.csv", "n,m\n1,2\n3,4,5\n", at=NOW + 1)
        self.bucket.put("in/c.csv", "n\n3\n", at=NOW + 2)
        first = self.fetch()
        self.assertEqual([row["file"] for row in first.rows("rows")], ["in/a.csv", "in/c.csv"])  # nem a linha boa de antes do defeito
        self.assertEqual(first.error["kind"], "stop")
        self.assertIn('"in/b.csv" has 3 values on line 3, but 2 columns in the header.', first.error["text"])
        again = self.fetch(first.cursor)
        self.assertEqual((self.opened(), again.error["text"]), ([], first.error["text"]))  # não baixa de novo, mas não esquece
        self.bucket.put("in/late.csv", "n\n4\n", at=NOW + 9 * 86400)
        later = self.fetch(again.cursor)
        self.assertEqual((len(later.rows("rows")), later.error["text"]), (1, first.error["text"]))
        self.assertEqual(self.fetch(later.cursor).error["text"], first.error["text"])
        self.good(self.fetch(later.cursor, start_from="2026-12-30"))  # a pessoa decidiu começar depois dele
        self.bucket.put("in/b.csv", "n,m\n1,2\n3,4\n", at=NOW + 10 * 86400)
        self.assertEqual(len(self.good(self.fetch(later.cursor)).rows("rows")), 2)
        del self.bucket.files["in/b.csv"]
        self.good(self.fetch(later.cursor))

    def test_what_makes_a_file_unreadable(self):
        module = self.module()
        for name, body, why, more in (
                ("a.jsonl", '{"a": 1}\nnot json\n', "has something that is not a JSON object at line 2.", {}),
                ("a.json", '[{"a": 1}, 2]', "has something that is not a JSON object at item 2.", {}),
                ("a.json", "[" * 100_000, "has something that is not a JSON object at item 1.", {}),
                ("a.csv.gz", b"\x1f\x8b garbage", "is damaged and does not open.", {}),
                ("a.csv.gz", gzip.compress(b"n\n" + b"0" * 5000), "is larger than 0 MB when open.", {"MAX_FILE": 1000}),
                ("a.csv", "n\n" + "0" * 5000, "is larger than 0 MB.", {"MAX_FILE": 1000}),
                ("a.json", "[" + '{"a": 1},' * 500 + "{}]", "Save it with one JSON object per line.", {"MAX_WHOLE": 1000}),
                ("a.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "is an old Excel file.", {})):
            self.bucket = Bucket(**{f"in/{name}": body})
            with mock.patch.multiple(module, **{"BAD": 50, **more}):
                got = self.fetch()
            self.assertEqual(got.error["kind"], "stop")
            self.assertIn(why, got.error["text"])
            self.assertEqual(got.rows("rows"), [])
        self.bucket = Bucket()
        self.bucket.put("in/a.csv", "n\n1\n", archived=True, **{"class": "INTELLIGENT_TIERING"})
        self.assertIn("is archived", self.fetch().error["text"])

    def test_a_file_made_to_fill_the_memory_does_not(self):
        zeros, listed = gzip.compress(bytes(40_000_000)), b"[" + b'{"a":1},' * 100_000 + b"{}]"
        for name, body, more in (("a.csv.gz", zeros, {}), ("a.csv", zeros, {"encoding": "gzip"}), ("a.json", listed, {})):
            self.bucket = Bucket()
            self.bucket.put(f"in/{name}", body, **more)
            with mock.patch.multiple(self.module(), MAX_FILE=1_000_000, MAX_WHOLE=1000):
                tracemalloc.start()
                try:
                    error, peak = self.fetch().error, tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
            self.assertIn("is larger than", error["text"])
            self.assertLess(peak, 12_000_000, name)

    def test_many_broken_files_do_not_fill_the_position_nor_hold_the_good_ones(self):
        for n in range(7):
            self.bucket.put(f"in/{n}.json", "{", at=NOW + n)
        self.bucket.put("in/good.json", '{"n": 1}', at=NOW + 9)
        with mock.patch.object(self.module(), "BAD", 3):
            got = self.fetch()
            self.assertEqual((len(got.rows("rows")), len(got.cursor["bad"])), (1, 3))
            self.assertIn("2 more could not be read.", got.error["text"])
            self.assertEqual(self.fetch(got.cursor).rows("rows"), [])
            self.assertEqual(self.opened(), [])

    def test_in_a_run_the_files_that_open_go_on(self):
        """Uma corrida parada não entrega nada: por um arquivo com defeito, os outros também não chegariam ao destino."""
        self.bucket.put("in/bad.json", "{", at=NOW)
        self.bucket.put("in/good.csv", "n\n1\n", at=NOW + 1)
        first = self.good(self.fetch(run=7))
        self.assertEqual([row["file"] for row in first.rows("rows")], ["in/good.csv"])
        self.assertIn('"in/bad.json" has something that is not a JSON object', " ".join(first.log))
        quiet = self.good(self.fetch(first.cursor, run=8))
        self.assertIn('"in/bad.json"', " ".join(quiet.log), "an old problem alone does not stop the next run")
        self.bucket.put("in/worse.json", "{", at=NOW + 2)
        self.assertIn("1 more could not be read.", self.fetch(first.cursor, run=9).error["text"], "nothing new could be read")
        self.assertIn('"in/bad.json"', self.fetch(first.cursor).error["text"], "live, the notice stays until the file is right")

    def test_a_long_file_goes_on_from_the_line_where_it_stopped(self):
        self.bucket.put("in/a.csv", "n\n" + "".join(f"{n}\n" for n in range(2500)), at=NOW)
        self.bucket.put("in/b.csv", "n\nb\n", at=NOW + 1)
        rows, cursor, visits = [], None, 0
        with mock.patch.object(worker.Context, "hurry", lambda ctx: True):
            while visits < 9:
                got = self.good(self.fetch(cursor))
                rows, cursor, visits = rows + [row["data"]["n"] for row in got.rows("rows")], got.cursor, visits + 1
                if visits == 1:
                    self.bucket.put("in/late.csv", "n\nlate\n", at=NOW - 60)  # chega antes na ordem, e não apaga o lugar do outro
                if "part" not in cursor and visits > 1:
                    break
        self.assertEqual(visits, 3)
        self.assertEqual(sorted(rows), sorted([*map(str, range(2500)), "b", "late"]))

    def test_a_file_deleted_after_the_list_is_nothing(self):
        self.bucket.put("in/a.csv", "n\n1\n")
        self.bucket.before = lambda seen: self.bucket.files.clear() if seen.path != "/" else None
        self.assertEqual(self.good(self.fetch()).rows("rows"), [])

    def test_long_lists_and_strange_names(self):
        names = [f"in/{n:04}.csv" for n in range(230)] + ["in/a b+c&d=é%20<x>.csv", "in/tab\there.csv", "in/\x01.csv"]
        for name in names:
            self.bucket.put(name, "n\n1\n")
        self.bucket.page = 100
        got = self.good(self.fetch())
        self.assertEqual(sorted(row["file"] for row in got.raw("rows")), sorted(names))
        self.assertEqual(sum(one.path == "/" for one in self.seen), 3)
        self.assertEqual(len(got.pages), 3)  # a posição anda de 100 em 100 arquivos
        with mock.patch.object(self.module()._list, "__defaults__", (2000,)):
            self.assertIn("more than 2,000 files", self.fetch().error["text"])

    def test_since(self):
        self.bucket.put("in/a.csv", "n\n1\n", at=NOW - 86400)
        self.bucket.put("in/b.csv", "n\n2\n", at=NOW)
        for asked in ("2026-12-23", "0d"):
            self.assertEqual([row["file"] for row in self.good(self.fetch(start_from=asked)).rows("rows")], ["in/b.csv"])
        self.assertEqual(len(self.good(self.fetch(start_from="1d")).rows("rows")), 2)
        self.bucket.put("in/b.csv", "n\n2\n", at=NOW - 10 * 3600)  # 23 de dezembro, 02:00 em Londres; em São Paulo ainda é dia 22
        self.assertEqual(self.good(self.fetch(start_from="2026-12-23", zone="America/Sao_Paulo")).rows("rows"), [])
        self.assertIn("must be days, like 60d, or a date", self.fetch(start_from="yesterday").error["text"])

    def test_since_does_not_walk_with_the_days(self):
        """Parado cinco dias, um pipeline que pediu "1d" ainda recebe o arquivo do segundo dia."""
        first = self.good(self.fetch(start_from="1d"))
        self.bucket.put("in/a.csv", "n\n1\n", at=NOW + 86400)
        self.assertEqual(len(self.good(self.fetch(first.cursor, start_from="1d", now=NOW + 6 * 86400)).rows("rows")), 1)

    def test_another_folder_starts_over(self):
        self.bucket.put("in/a.csv", "n\n1\n", at=NOW)
        self.bucket.put("old/b.csv", "n\n2\n", at=NOW - 90 * 86400)
        first = self.good(self.fetch())
        self.assertEqual([row["file"] for row in self.good(self.fetch(first.cursor, folder="old/")).rows("rows")], ["old/b.csv"])

    def test_an_empty_folder_says_so_once(self):
        first = self.good(self.fetch())
        self.assertEqual(first.log, ['No file begins with "in/" yet.'])
        self.assertEqual(self.good(self.fetch(first.cursor)).log, [])

    def test_what_racky_writes_racky_reads(self):
        rows = [{"hotel": 'A "quoted", one\nwith a break', "price": Decimal("1.10")}, {"hotel": "é", "price": None}]
        self.good(self.ask("write", config={"path": "in/{date}.csv"}, run=1, batch=values.encode({**row, "_v": NOW * 1000} for row in rows),
                           table={"how": "replace", "columns": {"hotel": "text", "price": "decimal"}, "ids": ["a", "b"]}))
        self.assertEqual([row["data"] for row in self.good(self.fetch()).rows("rows")],
                         [{"hotel": 'A "quoted", one\nwith a break', "price": "1.10"}, {"hotel": "é", "price": None}])


if __name__ == "__main__":
    unittest.main()
