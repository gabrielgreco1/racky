"""Os contratos na AWS contra o moto, e cada pedido nosso conferido com o modelo que a própria AWS publica no botocore.

O moto não confere assinatura nem permissão. A assinatura é conferida em `test_aws_sign`, e a permissão só numa conta de verdade.
"""

import json
import unittest
import uuid
import warnings
from unittest import mock

from racky.places.aws.api import Access
from racky.places.aws.ports import place
from racky.places.aws.sign import Keys, Login
from tests import test_aws_ports
from tests.fakes.aws import live
from tests.ports_contract import PortsContract

CHECK = """
import json, sys, botocore.session, botocore.validate
session, check, bad = botocore.session.get_session(), botocore.validate.ParamValidator(), []
for service, operation, fields in json.load(sys.stdin):
    shape = session.get_service_model(service).operation_model(operation).input_shape
    report = check.validate(fields, shape)
    if report.has_errors():
        bad.append(f"{service}.{operation}: {report.generate_report()}")
print(json.dumps(bad))
"""


@unittest.skipIf(live.missing(), live.missing())
class OnMoto(PortsContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = cls.enterClassContext(live.moto())
        # As threads do contrato terminam com a conexão delas aberta, e o Python a fecha.
        cls.enterClassContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))
        cls.access = Access(Login(lambda: Keys(live.KEY, live.KEY, "token")), "us-east-1", cls.url)
        cls.addClassCleanup(cls.access.close)

    def place(self):
        """Tudo novo a cada teste, para um não ver o que o outro deixou."""
        name = f"t{uuid.uuid4().hex[:12]}"
        columns = ("part", "HASH"), ("key", "RANGE")
        self.access.call("dynamodb", "CreateTable", TableName=name, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": column, "AttributeType": "S"} for column, _ in columns],
                         KeySchema=[{"AttributeName": column, "KeyType": kind} for column, kind in columns])
        queue, dead = (self.access.call("sqs", "CreateQueue", QueueName=f"{name}-{end}")["QueueUrl"] for end in ("work", "dead"))
        self.assertEqual(self.access.send("s3", "PUT", f"{self.url}/{name}/").status, 200)
        return place(self.access, name, {"bucket": name, "table": name, "queue": queue, "dead": dead})

    def test_the_dead_come_back(self):
        here = self.place().queue
        here._dead, here._url = here._url, here._dead  # manda direto para a fila morta
        here.send([{"n": 1}])
        here._dead, here._url = here._url, here._dead
        for _ in range(2):
            self.assertEqual([m.body for m in here.dead(10)], [{"n": 1}])
        self.assertEqual(here.redrive(10), 1)
        self.assertEqual((here.depth().waiting, here.depth().dead), (1, 0))


@unittest.skipIf(live.missing(), live.missing())
class Model(unittest.TestCase):
    def test_every_request_of_the_other_tests_fits_the_model_aws_publishes(self):
        asked, call = [], Access.call

        def record(access, service, operation, **fields):
            asked.append((service, operation, fields))
            return call(access, service, operation, **fields)

        with mock.patch.object(Access, "call", record):
            result = unittest.defaultTestLoader.loadTestsFromModule(test_aws_ports).run(unittest.TestResult())
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertGreater(len({(service, operation) for service, operation, _ in asked}), 15)
        self.assertEqual(json.loads(live.python(CHECK, json.dumps(asked), live.BOTOCORE)), [])


if __name__ == "__main__":
    unittest.main()
