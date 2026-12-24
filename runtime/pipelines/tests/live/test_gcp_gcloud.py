"""O `gcloud` oficial deste computador, preso (`fakes/gcp/live.py`), criando e apagando numa conta de mentira. Nunca numa de verdade.

Prova que os comandos existem e aceitam o que o Racky escreve, que os pedidos dele são os que o tradutor dos testes rápidos faz e que o Racky
entende os erros dele. São uns 130 comandos, de três a dez minutos: `python3.12 -m unittest tests.live.test_gcp_gcloud`.
"""

import unittest
import warnings

from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.places.gcp import build, clear, session
from racky.places.gcp.recipe import APIS, IMAGES, deletion
from racky.places.gcp.token import signed_in
from tests.fakes.gcp import live
from tests.fakes.gcp.case import Case, changes
from tests.fakes.gcp.cloud import BILLING, LOGIN
from tests.fakes.gcp.gcloud import RUN
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION

BASE = "racky-hotel-prices"
MAPS = {"maps": {"kind": "step", "after": ["store"], "runs": "browser", "code": "steps/tidy.py", "text": "x", "timeout": 900}}


@unittest.skipIf(live.missing_gcloud(), live.missing_gcloud())
class RealGcloud(Case):
    def setUp(self):
        # Cada comando chega à conta por outra thread, e a conexão de um contêiner que saiu fica para o Python fechar.
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))
        super().setUp()

    def take_over(self, token=LOGIN):
        self.gcloud.program = live.gcloud(self.root, self.cloud.url, token)

    def test_the_whole_life_leaves_the_same_things_as_the_stand_in(self):
        expected = self.life()
        self.doCleanups()
        self.setUp()
        self.take_over()
        for (step, wanted), (_, found) in zip(expected, self.life(), strict=True):
            with self.subTest(step):
                self.assertEqual(found, wanted)

    def life(self):
        """A conta depois de cada passo: criar, mudar tudo o que se muda, apagar."""
        found = []
        made = self.made(self.pipeline(nodes=MAPS))
        found.append(("create", self.cloud.picture()))
        for key in (f"b/{NUMBER}-{BASE}", f"subscriptions/{BASE}", f"subscriptions/{BASE}_dead"):
            self.cloud.things[key]["labels"]["racky-shape"] = "older"
        clock = self.cloud.things[f"clocks/{BASE}"]
        clock["description"] = clock["description"].replace("racky-shape=", "racky-shape=older")
        newer = self.pipeline(nodes={"maps": {**MAPS["maps"], "timeout": 1800}}, files={"steps/tidy.py": "def tidy(row):\n    return None\n"})
        plan = self.plan(newer, made)
        self.assertEqual({name.rpartition(" ")[0] for name in changes(plan)}, {
            "Cloud Run job", "Cloud Storage", "Pub/Sub", "Cloud Scheduler", "Code"})
        made = self.create(newer, plan)
        found.append(("update", self.cloud.picture()))
        self.assertEqual(changes(self.plan(newer, made)), {})
        self.removed(made, data=False)
        found.append(("remove", self.cloud.picture()))
        self.removed(made)
        found.append(("remove the data", self.cloud.picture()))
        return found

    def refused(self, *arguments, stdin=""):
        with self.assertRaises(CommandFailed) as stopped:
            Command("gcloud", env=session.GCLOUD).run(*arguments, stdin=stdin)
        return stopped.exception

    def test_what_is_already_there(self):
        self.made(self.pipeline(nodes=MAPS))
        orders = [order for order in self.gcloud.ran if "create" in order]
        self.take_over()
        for order in orders:
            with self.subTest(" ".join(order[1:5])):
                self.assertRegex(self.refused(*order[1:], stdin='{"rule": []}').said, build._THERE)

    def test_what_is_already_gone(self):
        self.cloud.on = dict.fromkeys(APIS | IMAGES, 0.0)
        self.take_over()
        for kind, name in (("clock", BASE), ("service", BASE), ("job", BASE), ("subscription", BASE), ("topic", BASE), ("secret", BASE),
                           ("repository", BASE), ("account", f"{BASE}@{PROJECT}.iam.gserviceaccount.com"), ("database", BASE),
                           ("bucket", f"{NUMBER}-{BASE}")):
            with self.subTest(kind):
                self.assertRegex(self.refused(*deletion(kind, name, {"region": REGION}), f"--project={PROJECT}", "--quiet").said, clear._GONE)

    def test_the_limit_is_deleted_at_the_right_address(self):
        """Este ele só sabe pedir ao Google, e daqui não chega lá: o erro diz o endereço que ele procurou."""
        program = live.gcloud(self.root, self.cloud.url, LOGIN)
        said = RUN([program, "billing", "budgets", "delete", f"{BILLING}/budgets/b-7", f"--project={PROJECT}", "--quiet"],
                   capture_output=True, text=True, timeout=120).stderr
        self.assertRegex(said, f"host='billingbudgets.googleapis.com', port=443.*url: /v1/{BILLING}/budgets/b-7")

    def test_a_service_that_is_not_on_yet_passes_by_itself(self):
        self.take_over()
        said = self.refused("pubsub", "topics", "create", BASE, f"--project={PROJECT}", "--quiet")
        self.assertTrue(session._passes(said), said.said)
        self.assertRegex(session.reason(said), r"pubsub API has not been used in project \d+ before or it is disabled")
        self.assertNotRegex(session.reason(said), "authenticated as|gcloud")

    def test_code_that_does_not_start(self):
        made = self.made()
        self.cloud.containers.breaks = "ModuleNotFoundError: No module named 'pandas'"
        self.take_over()
        stopped = self.broken(self.pipeline(files={"steps/tidy.py": "import pandas\n"}), made)
        self.assertTrue(f"{stopped}".startswith("The code did not start in Google Cloud. It wrote: ModuleNotFoundError: No module named 'pandas'. "
                                                "The code from before is still running."), f"{stopped}")

    def test_nobody_signed_in(self):
        self.take_over(token="")
        with self.assertRaises(SignInNeeded):
            signed_in(Command("gcloud", env=session.GCLOUD).run, "pubsub", "topics", "create", BASE, f"--project={PROJECT}", "--quiet")
