"""GitHub: páginas, retomada, ETag, limite, commits de um ramo antigo, webhooks e o cadastro do webhook. Sem rede."""
import hashlib
import hmac
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from racky.connect import signatures
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

API, REPO = "https://api.github.com", "/repos/acme/shop"
NOW = 1798027200
ADDRESS = "https://in.example.com/in/github/k3y"


class GitHub:
    """Um GitHub de mentira: `items` são as listas, sempre servidas do mais novo para o mais velho, `size` por página."""

    def __init__(self, size=2, **items):
        self.items, self.size, self.hooks, self.refuse = items, size, [], {}

    def __call__(self, seen):
        page = int(seen.query.get("page") or 1)
        if (seen.path, page) in self.refuse:
            return self.refuse.pop((seen.path, page))
        if seen.path == REPO:
            return 200, {"full_name": "acme/shop"}
        if seen.path == "/user":
            return 200, {"login": "ana-example", "id": 9001}
        if seen.path.startswith(f"{REPO}/hooks"):
            return self._hooks(seen)
        if "/compare/" in seen.path:
            old, new = seen.path.rsplit("/", 1)[1].split("...")
            shas = [commit["sha"] for commit in self.items["commits"]]
            if old not in shas:
                return 404, {"message": "Not Found", "status": "404"}
            fresh = [c for c in self.items["commits"] if c["sha"] == new or c.get("late")]
            return 200, {"status": "ahead", "total_commits": len(fresh), "commits": fresh, "files": []}
        name = seen.path.rsplit("/", 1)[1]
        if name not in self.items:
            return 404, {"message": "Not Found", "status": "404"}
        items = self.items[name]
        if name == "commits" and not items:
            return 409, {"message": "Git Repository is empty.", "status": "409"}
        if name != "commits":
            items = sorted(items, key=lambda item: item["updated_at"], reverse=True)
        etag = 'W/"%s"' % hashlib.md5(json.dumps(items).encode()).hexdigest()
        if seen.headers.get("if-none-match") == etag:
            return 304, ""
        size = 1 if seen.query.get("per_page") == "1" else self.size
        headers = {"ETag": etag}
        if len(items) > page * size and size > 1:
            headers["Link"] = f'<{API}{seen.path}?page={page - 1}>; rel="prev", <{API}{seen.path}?page={page + 1}>; rel="next"'
        return 200, items[(page - 1) * size:page * size], headers

    def _hooks(self, seen):
        id = seen.path.rsplit("/", 1)[1]
        if seen.method == "GET":
            return 200, self.hooks
        if seen.method == "POST":
            self.hooks.append({"id": len(self.hooks) + 1, **seen.json()})
            return 201, self.hooks[-1]
        hook = next((hook for hook in self.hooks if str(hook["id"]) == id), None)
        if hook is None:
            return 404, {"message": "Not Found"}
        if seen.method == "DELETE":
            self.hooks.remove(hook)
            return 204, ""
        hook.update(seen.json())
        return 200, hook


class GitHubTests(LibraryCase):
    app = "github"

    def setUp(self):
        self.issue, self.pull = self.sample("repo_issues.json")[0], self.sample("pull_requests.json")[0]

    def issues(self, *days):
        """Uma issue por dia de dezembro, com o número igual ao dia."""
        return [{**self.issue, "number": day, "updated_at": f"2026-12-{day:02}T10:00:00Z"} for day in days]

    def ask(self, github, *tables, **job):
        with FakeServer(github) as server, self.at({"api.github.com": server}):
            got = self.call("fetch", config={"repository": "acme/shop", **job.pop("config", {})}, tables=tables or ("repo_issues",), **job)
        self.seen = server.seen
        return got

    def numbers(self, got, table="repo_issues"):
        return [row["number"] for row in got.rows(table)]

    def test_reads_every_page_and_goes_on_from_where_it_stopped(self):
        github = GitHub(issues=self.issues(1, 2, 3, 4, 5))
        github.refuse[f"{REPO}/issues", 2] = (429, {"message": "slow down"}, {"Retry-After": "120"})
        got = self.ask(github)
        self.assertEqual((self.numbers(got), got.error["kind"], got.error["after"]), (["5", "4"], "retry", 120))
        rest = self.good(self.ask(github, cursor=got.cursor))
        self.assertEqual(self.numbers(rest), ["3", "2", "1"])
        self.assertEqual([seen.query.get("page") for seen in self.seen], ["2", "3"])  # a primeira página não foi pedida de novo

    def test_what_changes_during_the_reading_is_not_lost(self):
        github = GitHub(issues=self.issues(1, 2, 3, 4))
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[False, True]):  # o tempo acaba depois da primeira página
            got = self.good(self.ask(github))
        self.assertEqual(self.numbers(got), ["4", "3"])
        github.items["issues"][0]["updated_at"] = "2026-12-23T11:00:00Z"  # a issue 1 mudou e subiu para a página que já lemos
        got = self.ask(github, cursor=got.cursor)
        self.assertNotIn("1", self.numbers(got))
        self.assertIn("1", self.numbers(self.ask(github, cursor=got.cursor)))

    def test_nothing_new_costs_one_empty_answer(self):
        github = GitHub(issues=self.issues(1, 2, 3))
        first = self.ask(github)
        again = self.good(self.ask(github, cursor=first.cursor))
        self.assertEqual((again.pages, len(self.seen)), ([], 1))
        self.assertIn("if-none-match", self.seen[0].headers)
        github.items["issues"] += self.issues(9)
        self.assertEqual(self.numbers(self.ask(github, cursor=first.cursor)), ["9", "3"])  # só o novo e o último que já tínhamos
        github.items["issues"] += self.issues(10)
        self.ask(github, cursor=first.cursor)
        self.assertEqual([seen.query.get("page") for seen in self.seen], [None, "2"])  # a página 3 é toda antiga: não é pedida

    def test_start_from(self):
        got = self.ask(GitHub(issues=self.issues(1, 2, 3, 4, 5)), config={"start_from": "2026-12-03"})
        self.assertEqual(self.numbers(got), ["5", "4", "3"])
        self.assertEqual(self.numbers(self.ask(GitHub(issues=self.issues(1, 2, 3, 4, 5)), config={"start_from": "20d"})), ["5", "4", "3"])
        self.assertIn('"start_from" must be days', self.ask(GitHub(issues=[]), config={"start_from": "12/03/2026"}).error["text"])

    def test_pull_requests_come_only_from_their_own_list(self):
        mixed = GitHub(issues=[self.issue, {**self.issue, "number": 1350, "pull_request": {"merged_at": None}}], pulls=[self.pull])
        got = self.good(self.ask(mixed, "repo_issues", "pull_requests"))
        self.assertEqual((self.numbers(got), self.numbers(got, "pull_requests")), (["1347"], ["1350"]))
        row = got.rows("pull_requests")[0]
        self.assertEqual((row["repository"], row["base_branch"], row["head_branch"]), ("acme/shop", "main", "fix/coupons"))
        self.assertEqual((row["merged_at"].isoformat(), row["draft"], row["labels"], row["assignees"]),
                         ("2026-12-23T11:40:02+00:00", False, ["checkout"], ["bruno-example"]))

    def test_a_repository_without_pull_requests_or_commits_is_empty_not_wrong(self):
        got = self.good(self.ask(GitHub(issues=[], commits=[]), "repo_issues", "pull_requests", "commits"))
        self.assertEqual([got.raw(table) for table in ("repo_issues", "pull_requests", "commits")], [[], [], []])

    def test_missing_fields(self):
        bare = {"url": f"{API}{REPO}/issues/7", "number": 7, "updated_at": "2026-12-01T10:00:00Z", "user": None, "labels": None}
        row = self.good(self.ask(GitHub(issues=[bare]))).rows("repo_issues")[0]
        self.assertEqual((row["repository"], row["number"], row.get("author"), row.get("title")), ("acme/shop", "7", None, None))
        self.assertFalse(row.get("labels"))

    def test_commits_of_an_old_branch_merged_today(self):
        new, old = [{name: value for name, value in commit.items() if name != "repository"} for commit in self.sample("commits.json")]
        github = GitHub(commits=[old])
        first = self.ask(github, "commits")
        self.assertEqual([(row["repository"], row["sha"]) for row in first.rows("commits")], [("acme/shop", old["sha"])])
        self.good(self.ask(github, "commits", config={"start_from": "2026-12-20"}))
        self.assertEqual(self.seen[-1].query["since"], "2026-12-20T00:00:00Z")
        late = {**old, "sha": "0" * 40, "late": True}
        github.items["commits"] = [new, old, late]  # a data de `late` é de antes do último que lemos
        second = self.good(self.ask(github, "commits", cursor=first.cursor))
        self.assertEqual({row["sha"] for row in second.rows("commits")}, {new["sha"], "0" * 40})
        self.assertEqual(self.good(self.ask(github, "commits", cursor=second.cursor)).pages, [])
        github.items["commits"] = [{**new, "sha": "f" * 40}]  # a história foi reescrita: a ponta que conhecíamos sumiu
        self.assertEqual([row["sha"] for row in self.ask(github, "commits", cursor=second.cursor).rows("commits")], ["f" * 40])
        self.assertEqual(self.seen[-1].query["sha"], "f" * 40)

    def test_waits_as_long_as_github_asks(self):
        empty = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 1500), "x-ratelimit-limit": "60"}
        for answer, after in (((403, {"message": "API rate limit exceeded"}, empty), 1500),
                              ((429, {"message": "wait"}, {"Retry-After": "90"}), 90),
                              ((403, {"message": "You have exceeded a secondary rate limit."}, {"x-ratelimit-remaining": "40"}), 60)):
            github = GitHub(issues=[self.issue])
            github.refuse[f"{REPO}/issues", 1] = answer
            got = self.ask(github)
            self.assertEqual((got.error["kind"], got.error["after"], len(self.seen)), ("retry", after, 1))  # insistir pode dar bloqueio

    def test_says_what_the_sign_in_cannot_do(self):
        github = GitHub(issues=[])
        needs = {"x-accepted-github-permissions": "issues=read"}
        github.refuse[f"{REPO}/issues", 1] = (403, {"message": "Resource not accessible by personal access token"}, needs)
        got = self.ask(github)
        self.assertEqual((got.error["kind"], "issues=read" in got.error["text"]), ("stop", True))
        got = self.ask(lambda seen: (404, {"message": "Not Found"}))
        self.assertEqual((got.error["kind"], got.error["text"][:41]), ("stop", 'GitHub has no repository "acme/shop", or '))
        self.assertEqual(self.ask(lambda seen: (401, {"message": "Bad credentials"})).error["kind"], "sign_in")

    def test_a_public_repository_needs_no_sign_in(self):
        self.good(self.ask(GitHub(issues=[self.issue]), config={"repository": "https://github.com/acme/shop.git"}))
        self.assertEqual((self.seen[0].path, "authorization" in self.seen[0].headers), (f"{REPO}/issues", False))
        self.assertEqual(self.seen[0].headers["x-github-api-version"], "2026-03-10")

    # Webhook -----------------------------------------------------------------------------------------------------------------------
    def event(self, name, change=None, **job):
        sample = self.sample(name)
        body = {**sample["body"], **(change or {})}
        event = {"type": sample["headers"]["X-GitHub-Event"], "headers": sample["headers"], "body": body}
        return self.good(self.call("rows", config={"repository": "acme/shop"}, event=event, **job))

    def test_each_event_becomes_clean_rows(self):
        issue = self.event("issues.json").rows("repo_issues")[0]
        self.assertEqual(tuple(issue[name] for name in ("repository", "number", "kind", "labels", "milestone", "comments")),
                         ("acme/shop", "1347", "Bug", ["bug", "checkout"], "January release", 4))
        pull = self.event("pull-request.json").rows("pull_requests")[0]
        self.assertEqual((pull["number"], pull["state"], pull["merged_at"].isoformat()), ("1350", "closed", "2026-12-23T11:40:02+00:00"))
        commit = self.event("push.json").rows("commits")[0]
        self.assertEqual((commit["sha"][:7], commit["author"], commit["author_name"], commit["author_email"]),
                         ("6dcb09b", "bruno-example", "Bruno Lima", "bruno@example.com"))
        self.assertEqual(commit["committed_at"].isoformat(), "2026-12-23T11:40:02+00:00")

    def test_the_webhook_and_the_question_give_the_same_row(self):
        for name, table in (("issues.json", "repo_issues"), ("pull-request.json", "pull_requests")):
            asked = self.good(self.ask(GitHub(issues=[self.issue], pulls=[self.pull]), table))
            self.assertEqual(self.event(name).rows(table), asked.rows(table))

    def test_events_that_are_not_rows(self):
        self.assertEqual(self.event("push.json", {"ref": "refs/heads/try/search"}).value, {})
        self.assertEqual(self.event("issues.json", tables=["commits"]).value, {})
        ping = {"type": "ping", "body": {"zen": "Keep it logically awesome.", "hook_id": 1}}
        self.assertEqual(self.good(self.call("rows", config={"repository": "acme/shop"}, event=ping)).value, {})

    def test_a_deleted_issue_leaves(self):
        self.assertFalse(self.event("issues.json").raw("repo_issues")[0]["_deleted"])
        for action in ("deleted", "transferred"):
            self.assertTrue(self.event("issues.json", {"action": action}).raw("repo_issues")[0]["_deleted"])

    def test_only_github_can_send(self):
        sample = self.sample("push.json")
        body = json.dumps(sample["body"]).encode()
        headers = {**sample["headers"], "X-Hub-Signature-256": "sha256=" + hmac.new(b"our-secret", body, "sha256").hexdigest()}

        def prove(body):
            request = SimpleNamespace(method="POST", query={}, headers=headers, body=body)
            signatures.verify(self.connector().receives, request, {"webhook_secret": "our-secret"}, NOW)
        prove(body)
        with self.assertRaises(signatures.Refused):
            prove(body.replace(b"acme", b"evil"))

    def test_registers_once_and_removes(self):
        other = {"id": 77, "name": "web", "events": ["push"], "config": {"url": "https://ci.example.com/build"}}
        github, config = GitHub(), {"repository": "acme/shop"}
        github.hooks.append(other)
        with FakeServer(github) as server, self.at({"api.github.com": server}):
            first = self.good(self.call("register", config=config, address=ADDRESS)).value
            again = self.good(self.call("register", config=config, address=ADDRESS)).value
            self.assertEqual((len(github.hooks), github.hooks[0], first["id"], again["id"]), (2, other, "2", "2"))
            self.assertNotEqual(first["secret"], again["secret"])
            ours = github.hooks[1]
            self.assertEqual(ours["config"], {"url": ADDRESS, "content_type": "json", "secret": again["secret"], "insecure_ssl": "0"})
            self.assertEqual((ours["events"], ours["active"]), (["issues", "pull_request", "push"], True))
            self.good(self.call("register", config=config, address=ADDRESS, tables=["repo_issues"]))
            self.assertEqual(github.hooks[1]["events"], ["issues"])  # só o que o nó traz
            for _ in range(2):  # apagar o que já foi apagado não é erro
                self.good(self.call("unregister", config=config, registered=again))
            self.assertEqual(github.hooks, [other])
            github.refuse[f"{REPO}/hooks", 1] = (404, {"message": "Not Found"})
            self.assertIn("Only an admin", self.call("register", config=config, address=ADDRESS).error["text"])

    def test_names_the_account(self):
        with FakeServer(GitHub()) as server, self.at({"api.github.com": server}):
            got = self.good(self.call("test", access={"headers": {"Authorization": "Bearer x"}}))
            self.assertEqual(got.value, {"account": "ana-example"})
            self.assertEqual(server.seen[0].headers["authorization"], "Bearer x")


if __name__ == "__main__":
    unittest.main()
