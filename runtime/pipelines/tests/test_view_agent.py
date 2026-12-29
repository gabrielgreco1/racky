"""A coluna do agente: igual aos exemplos."""
from racky.control.parts import Missing, Stage
from racky.control.views import agent, home
from tests import looks
from tests.test_view_pipeline import Case

NOW = looks.NOW


def talk(*said):
    return tuple({"id": f"m{n}", "who": who, "text": text, "at": at} for n, (who, text, at) in enumerate(said))


def told(*lines):
    return tuple({"id": f"l{n}", "kind": kind, "at": at, "title": title, "text": text, "node": "", **more} for n,
                 (kind, title, text, at, more) in enumerate(lines))


def tested(ok, at):
    return {"id": "t", "kind": "test", "ok": ok, "at": at, "print": "", "text": ""}


def note(title, text, at, by="claude"):
    return ("note", title, text, at, {"by": by})


def fact(title, text, at, tone):
    return ("fact", title, text, at, {"tone": tone})


class ExampleTests(Case):
    def same(self, name, kind, doc):
        """O id de uma mensagem não diz nada: é o da linha ou o da conversa."""
        self.assertEqual(len({one["id"] for one in doc["messages"]}), len(doc["messages"]))
        doc["messages"] = [{**one, "id": f"m{n}"} for n, one in enumerate(doc["messages"], self.first)]
        super().same(name, kind, doc)

    def check(self, name, look, first=1):
        self.first = first
        with self.subTest(name):
            self.same(name, "agent", agent.document(look))

    def test_customer(self):
        self.check("customer-360.agent", looks.customer())
        self.check("customer-360.agent.stopped", looks.customer(session={"state": "ended", "text": "", "said": "", "session": "s-1"}, missing=(), stages={
            "postgres": Stage("stopped", 0.5, "claude", "Stopped. Ask Claude to continue.")}))
        missing = tuple(Missing(id, id, title, (node,), "new", text) for node, id, title, text in (("shopify", "shopify", "Shopify", "Shopify needs you"),
                ("mail", "imap", "Your mailbox", "Your mailbox needs you"), ("linkedin", "linkedin_ads", "LinkedIn Ads", "LinkedIn Ads needs you"), ("bigquery",
                "bigquery", "BigQuery", "BigQuery needs you")))
        every = {"every": "15m"}
        draft = looks.draw("customer-360", [looks.source("shopify", "shopify", every), looks.source("mail", "imap", every), looks.source("linkedin",
                "linkedin_ads", every), looks.source("postgres", "postgres", every, title="PostgreSQL"), looks.source("mixpanel", "mixpanel", every),
                {"id": "bigquery", "kind": "destination", "connector": "bigquery", "connection": "bigquery", "after": ["shopify"]}], good=False)
        self.check("customer-360.agent.needs", looks.customer(session={"state": "asks", "text": "Claude is waiting for you", "said": "", "session": "s-1"},
                                                              missing=missing, draft=draft, live=None))

    def test_a_request_that_has_just_arrived(self):
        asked = "Every order from the shop, in one clean table."
        self.check("new-pipeline.agent", looks.empty(session={"state": "working", "text": "", "said": "", "session": "s-1"}, talk=talk(("user", asked, NOW))))

    def test_questions(self):
        question = {"kind": "question", "at": NOW - 10, "options": []}
        lines = (*told(note("Drew the whole pipeline", "3 sources, 1 step, 1 table. Each part lights up when it is ready.", NOW - 20)), {**question,
                "id": "q-1", "text": "Which shop is it? Its name or address.", "node": "shopify"}, {**question, "id": "q-2",
                "text": "Which mailbox gets the supplier's lists, and from which address?", "node": "mail"}, {**question, "id": "q-3",
                "text": "When is an order late?", "node": "", "options": ["Not delivered by the promised date", "Not shipped after 2 days"]}, {"id": "a",
                "kind": "answer", "question": "q-1", "text": "acme.myshopify.com", "at": NOW})
        asked = ("Every order from the shop, the price lists our supplier e-mails me and the carrier's website, in one clean table. "
                 "Tell me when something is late.")
        draft = looks.draw("customer-360", [looks.source("shopify", "shopify", {"every": "5m"}, tables=["orders"]),
                                            looks.source("mail", "imap", {"every": "5m"}, tables=["attachments"])], good=False)
        self.check("customer-360.agent.questions", looks.look(draft, live=False, lines=lines, talk=talk(("user", asked, NOW - 30)),
                                                              session={"state": "idle", "text": "", "said": "", "session": "s-1"}))

    def test_hotel(self):
        idea = ("idea", "Alert me if a price drops 20%", "", NOW, {})
        review = told(fact("Run 213 stopped at hotels.example", "3 tries, no prices on the page. Finished steps were kept.", 1, "bad"),
                note("Opened the page in a cloud computer", "hotels-1, same login and same region as the run", 2), note("Found what changed",
                "Prices left the HTML. They now load from GET /api/v2/rates.", 3), note("Rewrote hotels()", "3 lines changed", 4), note("Tested the fix",
                "1,291 rows, the same 1,284 hotels as yesterday plus 7 new, 3 of 3 checks", 5), idea)
        self.check("hotel-prices.agent.review", looks.hotel("review", lines=review, talk=talk(("agent",
                "The fix is ready. Approve it and the run continues from hotels.example, without repeating the steps that already worked.", 6))))
        healthy = told(note("Fix approved and live", "hotels() reads /api/v2/rates", 1), fact("Run 213 finished", "1,291 rows in Postgres and S3", 2, "good"),
                       idea)
        self.check("hotel-prices.agent.healthy", looks.hotel("healthy", lines=healthy, talk=talk(("agent",
                "All healthy. The next run is tomorrow at 06:00, and it is plain Python: I only come back if something breaks.", 3))), 7)
        where = told(note("Read the last 30 runs", "Only hotels.example takes long: 38 s, because it opens a browser.", 2), note("hotels-1 found a shortcut",
                "The agent inside the computer saw the prices come from an API that answers without a browser. It proposed moving the step out.", 3, "codex"),
                note("Looked at what you have in AWS", "shop-prod and acme-archive are now on the canvas, ready to use.", 4, "aws"), ("idea",
                "What if it grows 100 times?", "", NOW, {}))
        self.check("hotel-prices.agent.where", looks.moving(lines=where, talk=talk(("user", "I don't want a machine on all day. Make it serverless.", 1), (
            "agent", "This is where I would run each step. Drag a step to another row if you disagree. I create nothing until you approve.", 5))))


class StateTests(Case):
    def test_what_it_is_doing(self):
        def session(state):
            return {"state": state, "text": "", "said": "", "session": "s-1"}
        for text, look in (
                ("Opening Claude Code", looks.empty(session=session("starting"))),
                ("Idle", looks.empty()),
                ("Stopped", looks.empty(session=session("failed"))),
                ("Fixing hotels.example", looks.hotel("fixing")),
                ("Working", looks.hotel("healthy", session=session("working"))),
                ("Building 1 app", looks.customer(stages={"mixpanel": Stage("code", 0.65, "codex")}, missing=()))):
            self.assertEqual(agent.document(look)["state"]["text"], text)

    def test_a_tested_step_is_not_being_built_while_the_plan_waits(self):
        """Um passo não tem teste com dado de verdade antes de rodar: com o plano aberto, o que falta é o sim da pessoa."""
        tested = {"mixpanel": Stage("sample test", 0.75, "codex")}
        building, waiting = (agent.document(looks.customer(stages=tested, missing=(), plans=plans, session=None)) for plans in ((), (looks.plan("customer-360"),)))
        self.assertEqual((building["state"]["text"], len(building["building"])), ("Building 1 app", 1))
        self.assertEqual((waiting["state"]["text"], waiting["building"]), ("Waiting for you", []))

    def test_what_anyone_wrote_stays_text(self):
        look = looks.customer(talk=talk(("user", "a\u202eb <script>", 1), ("agent", "x" * 9000, 2)), lines=told(("fact", "t" * 300, "\u200bhidden", 3, {})))
        first, long, step = agent.document(look)["messages"]
        self.assertEqual((first["text"], len(long["text"]), len(step["title"]), step["text"]), ("a\\u202eb <script>", 4001, 120, "\\u200bhidden"))

    def test_the_same_note_twice_in_a_row_is_one(self):
        """Clicar três vezes numa nuvem sem a ferramenta dela não enche a conversa com a mesma frase."""
        lines = told(fact("No plan", "The AWS tool is not installed.", 3, "warn"), fact("No plan", "The AWS tool is not installed.", 4, "warn"),
                     fact("No plan", "The Azure tool is not installed.", 5, "warn"), fact("No plan", "The AWS tool is not installed.", 6, "warn"))
        self.assertEqual([one["text"][4:9] for one in agent.document(looks.customer(talk=(), lines=lines))["messages"][1:]], ["AWS t", "Azure", "AWS t"])

    def test_the_last_hundred_messages(self):
        self.assertEqual([one["text"] for one in agent.document(looks.customer(talk=talk(*(("user", str(n), n) for n in range(150))), lines=()))["messages"]],
                         [str(n) for n in range(50, 150)])

    def test_a_part_that_finished_fills_its_bar_and_the_list_leaves_with_the_last_one(self):
        def look(stages, lines=(), **more):
            return looks.customer(live=None, deployment=None, seen=None, missing=(), lines=lines, stages=stages,
                                  session={"state": "working", "text": "", "said": "", "session": "s-1"}, **more)
        ready, going = Stage("real test", 1.0, at=5, done=True), Stage("sample test", 0.75, at=4)
        doc = agent.document(look({"shopify": ready, "carrier": going}))
        self.assertEqual([(one["node"], one["stage"], one["progress"]) for one in doc["building"]], [("shopify", "ready", 1.0), ("carrier", "sample test", 0.75)])
        self.assertEqual(doc["state"]["text"], "Building 1 app")
        both = {"shopify": ready, "carrier": ready, "clean": Stage("sample test", 1.0, at=6, done=True)}
        for lines, text in (((), "Putting it together"), ((tested(True, 5),), "Putting it together"),
                            ((tested(False, 9),), "Putting it together"), ((tested(True, 9),), "Preparing the plan")):
            doc = agent.document(look(both, lines))
            self.assertEqual((doc["building"], doc["state"]["text"]), ([], text))

    def test_the_folder_question_is_answered_here_and_not_in_the_terminal(self):
        for session, action, label in (("Claude Code asks if it can work in this folder", "session.trust", "Allow"), ("Claude Code is waiting for you", "ui.open", "Answer")):
            look = looks.empty(session={"state": "asks", "text": session, "said": "", "session": "s-1"})
            need = agent.document(look)["needs"][0]
            self.assertEqual((need["action"]["id"], need["action"]["label"]), (action, label))
            self.assertEqual(home.needs(look)[0]["action"]["id"], action)

    def test_answered_questions_leave(self):
        lines = ({"id": "q", "kind": "question", "text": "Which?", "options": [], "node": "", "at": 1},
                 {"id": "a", "kind": "answer", "question": "q", "text": "This", "at": 2})
        self.assertEqual(agent.document(looks.customer(lines=lines))["questions"], [])

    def test_the_switch_shows_what_the_place_has(self):
        self.assertFalse(agent.document(looks.hotel("healthy"))["auto_fix"]["on"])
        self.assertTrue(agent.document(looks.hotel("healthy", seen={"auto_fix": {"on": True, "by": "person", "at": 1}}))["auto_fix"]["on"])


if __name__ == "__main__":
    import unittest
    unittest.main()
