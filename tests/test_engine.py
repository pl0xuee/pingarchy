import unittest

import support
from support import Harness, iso, ok, run, thread
from backend import daemon as daemon_mod
from backend import engine as engine_mod
from backend import httpclient
from backend.protocol import CommandError

BIG = 2**52  # a "seen" no fixture is newer than
NO_LIMIT = float("inf")  # a write deadline that never passes


def serve(h, path, updated_ms):
    """GitHub's current copy of a thread or run, for the check made right
    before each write."""
    h.transport.routes.insert(0, {"method": "GET", "path": path, "exact": True,
                                  "responses": [ok({"updated_at": iso(updated_ms / 1000)})]})


def serve_thread(h, tid, updated_ms=None):
    serve(h, f"/notifications/threads/{tid}", updated_ms if updated_ms is not None else h.engine.thread_updated(tid))


def keys(items):
    return [i["key"] for i in items]


class EngineTestCase(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def first_sync(self):
        self.h.sync()
        self.assertEqual(self.h.take(), [], "baseline must not notify")

    def details(self, **cfg):
        """Cards with repository, title and person (off by default), for
        tests that check what an event says."""
        self.h.engine.cmd_set_config(dict(cfg, notificationDetails=True))


class BaselineAndDedupe(EngineTestCase):
    def test_first_sync_is_silent_and_builds_snapshot(self):
        self.first_sync()
        snap = self.h.snapshot()
        self.assertEqual(snap["auth"]["state"], "ok")
        self.assertEqual(snap["auth"]["login"], "pl0xuee")
        self.assertEqual(snap["sync"]["state"], "idle")
        self.assertEqual(snap["sync"]["lastSyncAt"], int(support.NOW * 1000))
        inbox = {i["key"]: i for i in snap["inbox"]}
        self.assertEqual(set(inbox), {"notif:9000000001", "notif:9000000002", "notif:9000000003",
                                      "pr:acme/widgets#5:changes_requested"})
        self.assertEqual(inbox["notif:9000000001"]["kind"], "review_requested")
        self.assertEqual(inbox["notif:9000000001"]["url"], "https://github.com/acme/widgets/pull/42")
        self.assertEqual(inbox["notif:9000000002"]["kind"], "mention")
        self.assertEqual(inbox["notif:9000000003"]["kind"], "issue_opened")
        self.assertEqual(inbox["notif:9000000003"]["group"], "your_repos")
        # markup-shaped title passes through untouched (no HTML escaping)
        self.assertEqual(inbox["notif:9000000003"]["title"], "<img src=https://evil.invalid/x> <b>bold</b> &amp; friends")
        self.assertEqual(snap["counts"]["needsYou"], 4)
        self.assertEqual(snap["counts"]["ci"], 0)
        self.assertEqual([r["name"] for r in snap["repos"]], ["pl0xuee/kvistcode", "pl0xuee/old-thing"])
        self.assertEqual(snap["repos"][0]["ci"], "passing")
        self.assertEqual(snap["stats"]["stars"], 9)
        self.assertEqual(snap["stats"]["followers"], 2)
        self.assertEqual(snap["stats"]["sponsors"], 1)
        self.assertEqual(len(snap["sparks"]["pl0xuee/kvistcode"]), 30)
        # release defaults to off -> not listed; sponsor history present but not "new"
        self.assertEqual([i["kind"] for i in snap["activity"]], ["sponsor_new"])
        self.assertEqual(snap["counts"]["activityNew"], 0)
        for lst in ("inbox", "ci", "activity"):
            for it in snap[lst]:
                self.assertTrue(it["url"].startswith("https://github.com/"))

    def test_new_item_notifies_once_and_never_again_across_restart(self):
        self.first_sync()
        self.h.set_data(lambda d: d["notifications"].insert(0, thread(9000000010, "mention", "Ping!")))
        self.h.sync()
        out = self.h.take()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["mode"], "single")
        self.assertEqual(out[0]["items"][0]["key"], "notif:9000000010")
        self.assertFalse(out[0]["urgent"])
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.h.restart()
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        # an updated thread is a new event
        self.h.set_data(lambda d: d["notifications"][0].update(updated_at="2026-11-30T11:30:00Z"))
        self.h.sync()
        self.assertEqual(len(self.h.take()), 1)

    def test_burst_becomes_one_summary(self):
        self.first_sync()

        def add(d):
            for i in range(4):
                d["notifications"].insert(0, thread(9100 + i, "mention", f"m{i}", number=100 + i))
        self.h.set_data(add)
        self.h.sync()
        out = self.h.take()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["mode"], "summary")
        self.assertEqual(out[0]["total"], 4)
        self.assertEqual(out[0]["counts"], {"mention": 4})

    def test_gap_over_24h_rolls_into_summary(self):
        self.first_sync()
        self.h.clock.advance(25 * 3600)

        def add(d):
            d["notifications"].insert(0, thread(9200, "mention", "a", number=1))
            d["notifications"].insert(0, thread(9201, "assign", "b", number=2))
        self.h.set_data(add)
        self.h.sync()
        out = self.h.take()
        self.assertEqual([p["mode"] for p in out], ["summary"])
        self.assertEqual(out[0]["total"], 2)

    def test_review_request_deduped_between_notifications_and_graphql(self):
        self.first_sync()
        snap = self.h.snapshot()
        self.assertEqual(sum(1 for i in snap["inbox"] if i["number"] == 42), 1)

        def add(d):
            d["notifications"].insert(0, thread(9300, "review_requested", "Review me", stype="PullRequest",
                                                number=77))
            d["prs"]["data"]["review"]["nodes"].append({
                "__typename": "PullRequest", "number": 77, "title": "Review me", "updatedAt": "2026-11-30T11:00:00Z",
                "isDraft": False, "author": {"__typename": "User", "login": "mira-dev"},
                "repository": {"nameWithOwner": "acme/widgets"}})
        self.h.set_data(add)
        self.h.sync()
        out = self.h.take()
        self.assertEqual(sum(p["total"] for p in out), 1)


class Filters(EngineTestCase):
    def add_thread(self, t):
        self.h.set_data(lambda d: d["notifications"].insert(0, t))

    def test_muted_repo(self):
        self.h.engine.cmd_set_config({"mutedRepos": ["acme/widgets"]})
        self.first_sync()
        self.assertFalse(any(i["repo"] == "acme/widgets" for i in self.h.snapshot()["inbox"]))
        self.add_thread(thread(9400, "mention"))
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        # unmuting later does not replay the old event
        self.h.engine.cmd_set_config({})
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.assertIn("notif:9400", keys(self.h.snapshot()["inbox"]))

    def test_org_filters(self):
        self.h.engine.cmd_set_config({"excludeOrgs": ["acme"]})
        self.first_sync()
        self.assertEqual({i["repo"] for i in self.h.snapshot()["inbox"]}, {"pl0xuee/kvistcode"})
        self.h.engine.cmd_set_config({"onlyOrgs": ["acme"]})
        self.assertEqual({i["repo"] for i in self.h.snapshot()["inbox"]}, {"acme/widgets"})

    def _opened_pr(self, author, draft=False):
        def add(d):
            d["notifications"].insert(0, thread(9500, "subscribed", "Bump lodash", repo="pl0xuee/kvistcode",
                                                stype="PullRequest", number=13, opened=True))
            d["extra_routes"] = [{"method": "GET", "path": "/repos/pl0xuee/kvistcode/pulls/13",
                                  "responses": [ok({"number": 13, "user": {"login": author}, "draft": draft})]}]
        self.h.set_data(add)

    def test_bot_filter(self):
        self.first_sync()
        self._opened_pr("dependabot[bot]")
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.assertNotIn("notif:9500", keys(self.h.snapshot()["inbox"]))
        self.h.engine.cmd_set_config({"ignoreBots": False})
        item = next(i for i in self.h.snapshot()["inbox"] if i["key"] == "notif:9500")
        self.assertEqual((item["kind"], item["actor"]), ("pr_opened", "dependabot[bot]"))

    def test_human_pr_opened_notifies_with_actor(self):
        self.details()
        self.first_sync()
        self._opened_pr("mira-dev")
        self.h.sync()
        out = self.h.take()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["items"][0]["actor"], "mira-dev")
        self.assertEqual(out[0]["items"][0]["kind"], "pr_opened")

    def test_draft_filter(self):
        self.h.engine.cmd_set_config({"ignoreDrafts": True})
        self.first_sync()
        self._opened_pr("mira-dev", draft=True)
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.assertNotIn("notif:9500", keys(self.h.snapshot()["inbox"]))

    def test_muted_ci_repo(self):
        self.h.engine.cmd_set_config({"mutedCiRepos": ["pl0xuee/kvistcode"]})
        self.first_sync()
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"]["workflow_runs"].insert(
            0, run(7000000050, updated=iso(support.NOW - 3600))))
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.assertEqual(self.h.snapshot()["ci"], [])

    def test_level_off_hides(self):
        self.h.engine.cmd_set_config({"levels": {"mention": "off"}})
        self.first_sync()
        self.assertNotIn("notif:9000000002", keys(self.h.snapshot()["inbox"]))


class CiTests(EngineTestCase):
    def set_runs(self, runs):
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(workflow_runs=runs))

    def test_failure_emitted_after_flap_window_then_recovered(self):
        self.first_sync()
        fail = run(7000000002, updated=iso(self.h.clock() - 30), number=41)
        self.set_runs([fail])
        self.h.sync()
        self.assertEqual(self.h.take(), [], "held for the 120 s flap window")
        self.assertEqual(self.h.engine.diagnostics()["pendingCiFailures"], 1)
        snap = self.h.snapshot()
        self.assertTrue(snap["counts"]["ciDefaultFailing"])
        item = snap["ci"][0]
        self.assertEqual((item["kind"], item["runId"], item["canRerun"]), ("ci_failed_default", 7000000002, True))
        self.assertEqual(item["url"], "https://github.com/pl0xuee/kvistcode/actions/runs/7000000002")
        self.assertEqual(snap["repos"][0]["ci"], "failing")
        self.h.clock.advance(100)
        self.h.sync()
        out = self.h.take()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["items"][0]["kind"], "ci_failed_default")
        self.assertTrue(out[0]["urgent"])
        # newer run of the same workflow+branch succeeds -> recovered
        self.h.clock.advance(300)
        self.set_runs([run(7000000003, "success", number=42, updated=iso(self.h.clock() - 10)), fail])
        self.h.sync()
        out = self.h.take()
        self.assertEqual([p["items"][0]["kind"] for p in out], ["ci_recovered"])
        snap = self.h.snapshot()
        self.assertFalse(snap["counts"]["ciDefaultFailing"])
        self.assertIn("recovered:7000000003", keys(snap["ci"]))

    def test_flap_rerun_success_is_suppressed(self):
        self.first_sync()
        self.set_runs([run(7000000004, updated=iso(self.h.clock() - 20), number=43)])
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.h.clock.advance(40)
        self.set_runs([run(7000000004, status="in_progress", attempt=2, number=43, updated=iso(self.h.clock()))])
        self.h.sync()
        self.assertEqual(self.h.engine.diagnostics()["pendingCiFailures"], 0)
        self.assertIn("pl0xuee/kvistcode", self.h.engine.ci_fast_due)  # watch the running job
        self.h.clock.advance(40)
        self.set_runs([run(7000000004, "success", attempt=2, number=43, updated=iso(self.h.clock()))])
        self.h.sync()
        self.h.clock.advance(200)
        self.h.sync()
        self.assertEqual(self.h.take(), [], "no failure and no recovered for a flap")

    def test_old_failure_on_feature_branch_is_ci_failed_pr(self):
        self.first_sync()
        self.set_runs([run(7000000005, branch="feature/x", updated=iso(self.h.clock() - 3600))])
        self.h.sync()
        out = self.h.take()
        self.assertEqual(out[0]["items"][0]["kind"], "ci_failed_pr")
        self.assertFalse(out[0]["urgent"])

    def test_fork_pr_on_main_is_not_default(self):
        self.first_sync()
        self.set_runs([run(7000000006, branch="main", head_repo="stranger/kvistcode",
                           updated=iso(self.h.clock() - 3600))])
        self.h.sync()
        self.assertEqual(self.h.take()[0]["items"][0]["kind"], "ci_failed_pr")

    def test_workflow_approval(self):
        self.details()
        self.first_sync()
        self.set_runs([run(7000000007, status="action_required", updated=iso(self.h.clock() - 60))])
        self.h.sync()
        out = self.h.take()
        item = out[0]["items"][0]
        self.assertEqual((item["kind"], item["canApprove"]), ("workflow_approval", True))
        self.assertEqual(self.h.snapshot()["counts"]["ci"], 1)

    def test_baseline_failure_does_not_notify_or_recover(self):
        self.set_runs([run(7000000008, updated=iso(self.h.clock() - 3600), number=10)])
        self.first_sync()
        self.set_runs([run(7000000009, "success", number=11, updated=iso(self.h.clock()))])
        self.h.sync()
        self.assertEqual(self.h.take(), [])

    def test_ci_activity_failure_on_unpolled_repo(self):
        self.details()
        self.first_sync()
        self.h.set_data(lambda d: d["notifications"].insert(0, {
            "id": "9600", "unread": True, "reason": "ci_activity", "updated_at": iso(self.h.clock() - 600),
            "subject": {"title": "CI workflow run failed for main branch", "url": None,
                        "latest_comment_url": None, "type": "CheckSuite"},
            "repository": {"full_name": "acme/tooling", "owner": {"login": "acme"}}}))
        self.h.sync()
        out = self.h.take()
        item = out[0]["items"][0]
        self.assertEqual((item["kind"], item["url"], item["detail"]),
                         ("ci_failed_default", "https://github.com/acme/tooling/actions", "CI · main"))

    def test_round_robin_cap(self):
        names = [f"pl0xuee/r{i:02d}" for i in range(70)]

        def mutate(d):
            d["repos"]["data"]["viewer"]["repositories"]["nodes"] = [
                {"nameWithOwner": n, "stargazerCount": 0, "forkCount": 0, "isPrivate": False, "isArchived": False,
                 "isFork": False, "pushedAt": iso(support.NOW - 3600 - i), "defaultBranchRef": {"name": "main"},
                 "issues": {"totalCount": 0}, "pullRequests": {"totalCount": 0}} for i, n in enumerate(names)]
            d["runs"] = {}
            d["extra_routes"] = [{"method": "GET", "path": "/repos/",
                                  "responses": [ok({"total_count": 0, "workflow_runs": []})]}]
        self.h.set_data(mutate)
        self.h.sync()
        polled = {c["url"].split("/repos/")[1].split("/actions")[0] for c in self.h.transport.calls
                  if "/actions/runs" in c["url"]}
        self.assertEqual(len(polled), 60)
        self.h.transport.calls.clear()
        self.h.clock.advance(200)
        self.h.engine.src["ci"].forced = True
        self.h.engine.tick()
        polled2 = {c["url"].split("/repos/")[1].split("/actions")[0] for c in self.h.transport.calls
                   if "/actions/runs" in c["url"]}
        self.assertEqual(len(polled2), 60)
        self.assertEqual(polled | polled2, set(names))


class Maintainer(EngineTestCase):
    def grow(self, stars=12, forks=1):
        self.h.clock.advance(600)
        now = self.h.clock()

        def mutate(d):
            d["repos"]["data"]["viewer"]["repositories"]["nodes"][0]["stargazerCount"] = stars
            d["repos"]["data"]["viewer"]["repositories"]["nodes"][0]["forkCount"] = forks
            d["people"] = {"data": {"r0": {
                "stargazers": {"edges": [
                    {"starredAt": iso(now - 60 * i), "node": {"login": f"fan{i}"}} for i in range(5)]},
                "forks": {"nodes": [{"nameWithOwner": "forker/kvistcode", "createdAt": iso(now - 30),
                                     "owner": {"login": "forker"}}]},
            }}}
        self.h.set_data(mutate)

    def test_star_digest_and_milestone(self):
        self.details()
        self.first_sync()
        self.grow(12)
        self.h.sync()
        out = self.h.take()
        self.assertEqual([p["items"][0]["kind"] for p in out], ["milestone"])
        self.assertEqual(out[0]["items"][0]["number"], 10)
        snap = self.h.snapshot()
        stars = [i for i in snap["activity"] if i["kind"] == "star"]
        self.assertEqual(sorted(i["actor"] for i in stars), ["fan0", "fan1", "fan2"])  # only the 3 new ones
        self.assertEqual(snap["counts"]["activityNew"], 4)  # 3 stars + milestone
        self.h.engine.cmd_mark_activity_seen()
        self.assertEqual(self.h.snapshot()["counts"]["activityNew"], 0)
        # digest fires after starDigestHours
        self.h.clock.advance(24 * 3600 + 1)
        self.h.engine.tick()
        digest = [p for p in self.h.take() if p["counts"].get("star")]
        self.assertEqual(len(digest), 1)
        self.assertEqual(digest[0]["counts"], {"star": 3})

    def test_star_each_mode(self):
        self.h.engine.cmd_set_config({"starMode": "each"})
        self.first_sync()
        self.grow(10)
        self.h.sync()
        out = self.h.take()
        # 9 -> 10: one new star plus the 10-star milestone, both as singles
        self.assertEqual(sorted(p["items"][0]["kind"] for p in out), ["milestone", "star"])

    def test_fork_and_follower_and_sponsor(self):
        self.details()
        self.first_sync()
        self.grow(9, forks=2)

        def more(d):
            d["followers"].append({"login": "carol"})
            d["sponsors"]["data"]["viewer"]["sponsorsActivities"]["nodes"].insert(0, {
                "action": "NEW_SPONSORSHIP", "timestamp": iso(support.NOW - 100),
                "sponsor": {"__typename": "User", "login": "kind-soul"},
                "sponsorsTier": {"name": "$10 a month", "monthlyPriceInDollars": 10}})
        self.h.set_data(more)
        self.h.sync()
        out = self.h.take()
        kinds = [p["items"][0]["kind"] for p in out]
        self.assertEqual(kinds, ["sponsor_new"])  # fork + follower are badge-only
        self.assertEqual(out[0]["items"][0]["detail"], "$10 / month · $10 a month")
        acts = {i["kind"] for i in self.h.snapshot()["activity"]}
        self.assertTrue({"fork", "follower", "sponsor_new"} <= acts)

    def test_new_repo_is_baselined(self):
        self.first_sync()

        def mutate(d):
            d["repos"]["data"]["viewer"]["repositories"]["nodes"].append(
                {"nameWithOwner": "pl0xuee/brand-new", "stargazerCount": 300, "forkCount": 4, "isPrivate": False,
                 "isArchived": False, "isFork": False, "pushedAt": iso(support.NOW), "defaultBranchRef": {"name": "main"},
                 "issues": {"totalCount": 0}, "pullRequests": {"totalCount": 0}})
            d["runs"]["pl0xuee/brand-new"] = {"workflow_runs": [run(7100, updated=iso(support.NOW - 3600),
                                                                    head_repo="pl0xuee/brand-new")]}
        self.h.set_data(mutate)
        self.h.sync()
        self.assertEqual(self.h.take(), [])


class NotificationDetails(EngineTestCase):
    """By default a desktop card carries nothing that names a repository,
    person or title: a card can stay on screen after an account switch."""

    PRIVATE = ("repo", "number", "title", "actor", "detail", "threadId", "runId")

    def mentions(self, n, title="Secret plan for project x"):
        def add(d):
            for i in range(n):
                d["notifications"].insert(0, thread(9700 + i, "mention", f"{title} {i}", repo="acme/hidden",
                                                    number=70 + i, updated="2026-11-30T11:59:00Z"))
        self.h.set_data(add)

    def test_single_card_names_nothing_by_default(self):
        self.first_sync()
        self.mentions(1)
        self.h.sync()
        out = self.h.take()
        self.assertEqual(len(out), 1)
        p = out[0]
        self.assertIs(p["details"], False)
        item = p["items"][0]
        self.assertEqual(item["kind"], "mention")
        self.assertEqual(item["key"], "notif:9700")
        self.assertTrue(item["url"].startswith("https://github.com/"))
        self.assertGreater(item["updatedAt"], 0)
        for f in self.PRIVATE:
            self.assertNotIn(f, item)
        self.assertNotIn("Secret", str(p))
        self.assertNotIn("hidden", {k: v for k, v in item.items() if k not in ("key", "url")}.__repr__())
        # the panel still has everything
        inbox = {i["key"]: i for i in self.h.snapshot()["inbox"]}
        self.assertEqual(inbox["notif:9700"]["title"], "Secret plan for project x 0")

    def test_summary_examples_name_nothing_by_default(self):
        self.first_sync()
        self.mentions(5)
        self.h.sync()
        out = self.h.take()
        self.assertEqual([p["mode"] for p in out], ["summary"])
        self.assertEqual(out[0]["counts"], {"mention": 5})
        self.assertTrue(out[0]["items"])
        for item in out[0]["items"]:
            for f in self.PRIVATE:
                self.assertNotIn(f, item)
        self.assertNotIn("Secret", str(out))

    def test_details_setting_keeps_everything(self):
        self.details()
        self.first_sync()
        self.mentions(1)
        self.h.sync()
        p = self.h.take()[0]
        self.assertIs(p["details"], True)
        self.assertEqual((p["items"][0]["repo"], p["items"][0]["title"]), ("acme/hidden", "Secret plan for project x 0"))

    def test_turning_details_off_applies_to_the_next_card(self):
        self.details()
        self.first_sync()
        self.h.engine.cmd_set_config({})
        self.mentions(1)
        self.h.sync()
        p = self.h.take()[0]
        self.assertIs(p["details"], False)
        self.assertNotIn("title", p["items"][0])

    def test_held_notifications_are_stripped_when_released(self):
        # quiet hours hold events, then release an "away" summary
        self.h.engine.cmd_set_config({"quietHoursEnabled": True, "quietHoursStart": "00:00", "quietHoursEnd": "23:59"})
        self.first_sync()
        self.mentions(2)
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.h.engine.cmd_set_config({})
        self.h.clock.advance(61)
        self.h.engine.tick()
        out = self.h.take()
        self.assertTrue(out)
        self.assertNotIn("Secret", str(out))
        for p in out:
            self.assertIs(p["details"], False)

    def test_system_cards_keep_their_text(self):
        self.first_sync()
        item = engine_mod.make_item("system", "system:signed_out", title="Signed out of GitHub",
                                    detail="signed_out", url="https://github.com/login")
        self.assertEqual(engine_mod._card_item(item), item)
        self.assertIsNot(engine_mod._card_item(item), item)
        other = engine_mod.make_item("mention", "notif:1", repo="a/b", number=3, title="t", actor="x",
                                     detail="d", url="https://github.com/a/b/issues/3", updated=5)
        self.assertEqual(engine_mod._card_item(other), {
            "key": "notif:1", "kind": "mention", "group": other["group"], "url": "https://github.com/a/b/issues/3",
            "updatedAt": 5, "severity": other["severity"]})


class StatesAndCommands(EngineTestCase):
    def all_routes(self, response):
        self.h.set_routes([{"method": "GET", "path": "", "responses": [response]},
                           {"method": "POST", "path": "", "responses": [response]}])

    def test_offline_then_recovery(self):
        self.first_sync()
        self.all_routes({"error": "offline"})
        self.h.sync()
        snap = self.h.snapshot()
        self.assertEqual(snap["sync"]["state"], "offline")
        self.assertEqual(snap["sync"]["retryAt"], int((self.h.clock() + 30) * 1000))
        n = len(self.h.transport.calls)
        self.h.clock.advance(10)
        self.h.engine.tick()
        self.assertEqual(len(self.h.transport.calls), n, "no traffic before the retry time")
        self.h.set_data()
        self.h.clock.advance(25)
        self.h.engine.tick()
        self.assertEqual(self.h.transport.calls[n]["url"].split("?")[0], "https://api.github.com/notifications")
        self.assertEqual(self.h.snapshot()["sync"]["state"], "idle")
        self.assertFalse(self.h.engine.offline)

    def test_server_error_backoff(self):
        self.first_sync()
        self.all_routes({"status": 502, "headers": {}, "text": "bad"})
        self.h.sync()
        st = self.h.engine.src["notifications"]
        self.assertEqual(st.failures, 1)
        self.assertTrue(self.h.clock() + 3.7 <= st.backoff_until <= self.h.clock() + 6.3)
        snap = self.h.snapshot()
        self.assertEqual(snap["sync"]["state"], "error")
        self.assertIn("502", snap["sync"]["error"])
        self.assertEqual(len(snap["inbox"]), 4, "last good data is kept")
        delays = [engine_mod.backoff_delay(n) for n in range(1, 15)]
        self.assertTrue(all(3.7 <= d <= 900 for d in delays))
        self.assertGreaterEqual(engine_mod.backoff_delay(20), 675)

    def test_repeated_failures_raise_system_notification_once(self):
        self.first_sync()
        self.all_routes({"status": 500, "headers": {}, "text": "x"})
        self.h.sync()
        for _ in range(7):
            self.h.clock.advance(1000)  # past each backoff window
            self.h.engine.tick()
        self.assertGreaterEqual(self.h.engine.src["notifications"].failures, 5)
        sys_notes = [p for p in self.h.take() if p["items"][0]["kind"] == "system"]
        self.assertEqual(len(sys_notes), 1)
        self.assertEqual(sys_notes[0]["items"][0]["detail"], "sync_failing")

    def test_401_signs_out_and_notifies_once(self):
        self.first_sync()
        self.all_routes({"status": 401, "headers": {}, "json": {"message": "Bad credentials"}})
        self.h.sync()
        self.h.sync()
        snap = self.h.snapshot()
        self.assertEqual(snap["auth"]["state"], "signed_out")
        notes = self.h.take()
        self.assertEqual([p["items"][0]["detail"] for p in notes], ["signed_out"])
        self.h.clock.advance(60)
        self.h.engine.tick()
        self.assertEqual(self.h.take(), [])

    def test_rate_limited_state_and_refresh(self):
        self.first_sync()
        self.all_routes({"status": 403, "headers": {"Retry-After": "300"}, "json": {"message": "secondary rate limit"}})
        self.h.sync()
        snap = self.h.snapshot()
        self.assertEqual(snap["sync"]["state"], "rate_limited")
        self.assertEqual(snap["sync"]["retryAt"], int((self.h.clock() + 300) * 1000))
        with self.assertRaises(CommandError) as cm:
            self.h.engine.cmd_refresh(True)
        self.assertEqual(cm.exception.code, "rate_limited")

    def test_low_budget_stretches_everything_but_notifications(self):
        self.h.set_routes([{"method": "GET", "path": "/notifications",
                            "responses": [ok([], {"X-RateLimit-Remaining": "100"})]}])
        self.h.client.get("https://api.github.com/notifications?all=false")
        self.assertEqual(self.h.engine.interval("prs"), 720)
        self.assertEqual(self.h.engine.interval("followers"), 7200)
        self.assertEqual(self.h.engine.interval("notifications"), 60)
        self.h.engine.cmd_set_panel_open(True)
        self.assertEqual(self.h.engine.interval("ci"), 240)

    def test_panel_open_speeds_up(self):
        self.assertEqual(self.h.engine.interval("prs"), 180)
        self.h.engine.cmd_set_panel_open(True)
        self.assertEqual(self.h.engine.interval("prs"), 60)
        self.assertEqual(self.h.engine.interval("ci"), 60)
        self.assertEqual(self.h.engine.interval("repos"), 600)

    def test_locked_pauses_polling(self):
        self.first_sync()
        self.h.engine.cmd_set_locked(True)
        n = len(self.h.transport.calls)
        self.h.clock.advance(3600)
        self.h.engine.tick()
        self.assertEqual(len(self.h.transport.calls), n)
        self.assertTrue(self.h.snapshot()["quiet"]["locked"])
        self.h.engine.cmd_set_locked(False)
        self.h.engine.tick()
        self.assertGreater(len(self.h.transport.calls), n)

    def test_lock_state_before_config_blocks_first_poll(self):
        # Service.qml sends set_locked before set_config; a session that is
        # already locked at startup must not poll GitHub at all.
        h = self.h
        h.engine = engine_mod.Engine(h.store, h.client, h.auth, clock=h.clock, localtime=h.localtime,
                                     on_notify=h.notifies.append, mono=h.mono)
        n = len(h.transport.calls)
        h.engine.cmd_set_locked(True)
        h.engine.cmd_set_config(h.config)
        h.engine.tick()
        self.assertEqual(len(h.transport.calls), n)
        h.engine.cmd_set_locked(False)
        h.engine.tick()
        self.assertGreater(len(h.transport.calls), n)

    def test_dismiss_and_reappear_on_update(self):
        self.first_sync()
        self.h.engine.cmd_dismiss("notif:9000000002")
        self.assertNotIn("notif:9000000002", keys(self.h.snapshot()["inbox"]))
        self.assertEqual(self.h.snapshot()["counts"]["needsYou"], 3)
        self.h.set_data(lambda d: d["notifications"][1].update(updated_at="2026-11-30T11:59:00Z"))
        self.h.sync()
        self.assertIn("notif:9000000002", keys(self.h.snapshot()["inbox"]))

    def test_snooze_item_expires(self):
        self.first_sync()
        self.h.engine.cmd_snooze("notif:9000000001", 60)
        self.assertNotIn("notif:9000000001", keys(self.h.snapshot()["inbox"]))
        self.h.clock.advance(61 * 60)
        self.assertIn("notif:9000000001", keys(self.h.snapshot()["inbox"]))

    def test_snooze_all_blocks_notifications(self):
        self.first_sync()
        data = self.h.engine.cmd_snooze_all(30)
        self.assertEqual(data["snoozedUntil"], int((self.h.clock() + 1800) * 1000))
        self.h.set_data(lambda d: d["notifications"].insert(0, thread(9700, "mention")))
        self.h.sync()
        self.assertEqual(self.h.take(), [])
        self.assertEqual(self.h.snapshot()["quiet"]["snoozedUntil"], data["snoozedUntil"])
        self.h.engine.cmd_snooze_all(0)
        self.assertEqual(self.h.snapshot()["quiet"]["snoozedUntil"], 0)

    def test_thread_id_of(self):
        self.assertEqual(self.h.engine.thread_id_of("notif:123"), 123)
        self.assertEqual(self.h.engine.thread_id_of("run:123"), 0)
        self.assertEqual(self.h.engine.thread_id_of("notif:abc"), 0)

    def test_sponsors_degrade_on_missing_scope(self):
        def mutate(d):
            d["sponsors"] = {"data": {"viewer": None}, "errors": [
                {"type": "INSUFFICIENT_SCOPES", "path": ["viewer", "sponsorsActivities"], "message": "needs read:user"}]}
        self.h.set_data(mutate)
        self.h.sync()
        snap = self.h.snapshot()
        self.assertFalse(snap["stats"]["sponsorsAvailable"])
        self.assertEqual(snap["auth"]["missing"], [{"feature": "sponsors", "scope": "read:user"}])
        self.assertEqual(snap["sync"]["state"], "idle", "other features keep working")
        self.assertEqual(len(snap["inbox"]), 4)

    def test_diagnostics_has_no_token(self):
        self.first_sync()
        d = self.h.engine.diagnostics()
        self.assertNotIn(support.TOKEN, repr(d))
        self.assertEqual(d["version"], "0.1.20")
        self.assertIn("notifications", d["sources"])


if __name__ == "__main__":
    unittest.main()


class AccountSwitch(EngineTestCase):
    OTHER = "ghp_otherACCOUNTtokenccccccccccccccccccc"

    def switch_token(self, login):
        h = self.h
        h.data["prs"]["data"]["viewer"]["login"] = login
        h.data["repos"]["data"]["viewer"]["login"] = login
        routes = [r for r in support.routes_from(h.data) if r.get("path") != "/user"]
        routes.append({"method": "GET", "path": "/user", "responses": [ok({"login": login, "avatar_url": ""})]})
        h.transport.set_routes(routes)
        h.auth.providers = [("env", lambda: self.OTHER)]
        h.engine.last_token_check = 0.0  # due for the periodic re-read

    def hidden(self):
        return [r[0] for r in self.h.store._all("SELECT key FROM hidden")]

    def test_other_account_drops_old_data(self):
        self.first_sync()
        self.h.engine.cmd_dismiss("notif:9000000002")
        self.assertTrue(self.hidden())
        self.assertTrue(self.h.store._all("SELECT url FROM http_cache"))
        self.switch_token("someone-else")
        n = len(self.h.transport.calls)
        self.h.sync()
        self.assertEqual(self.h.transport.calls[n]["url"], engine_mod.API + "/user")
        self.assertEqual(self.hidden(), [])
        self.assertEqual(self.h.snapshot()["auth"]["login"], "someone-else")
        # the new account is baselined silently, never announced as new
        self.assertEqual(self.h.take(), [])

    def hold(self, bucket):
        item = self.h.snapshot()["inbox"][0]
        self.h.store.held_add(bucket, f"{bucket}|{item['key']}", {"item": item}, 0)
        return item

    def test_held_notifications_wait_until_the_token_is_verified(self):
        self.first_sync()
        e = self.h.engine
        self.h.take()
        item = self.hold("away")
        self.hold("star")
        self.h.store.kv_set("star_digest_at", 0)
        self.h.auth.providers = [("env", lambda: self.OTHER)]  # gh switched; not verified yet
        self.h.auth.load()
        self.assertEqual(e.verified_account(), "")
        e._housekeeping(self.h.clock())
        self.assertEqual(self.h.take(), [], "the stored account's items are not shown for another token")
        self.assertTrue(self.h.store.held_list("away"), "still held, not lost")
        self.assertGreater(e.next_wake_in(), 1, "a due digest does not spin while it waits")
        # the same account after all: released, tagged with it
        self.h.auth.providers = [("env", support.token_provider)]
        self.h.auth.load()
        e._housekeeping(self.h.clock())
        notes = self.h.take()
        self.assertTrue(notes)
        self.assertEqual({n["account"] for n in notes}, {"pl0xuee"})
        self.assertIn(item["key"], str(notes))

    def test_held_notifications_go_with_the_old_accounts_data(self):
        self.first_sync()
        self.h.take()
        self.hold("away")
        self.switch_token("someone-else")
        self.h.auth.load()  # the periodic re-read has seen the switch
        self.h.sync()
        self.assertFalse(self.h.store.held_list("away"))
        self.assertFalse([n for n in self.h.take() if n.get("account") == "pl0xuee"])

    def test_an_account_change_asks_to_close_the_old_cards(self):
        self.first_sync()
        resets = []
        self.h.engine.on_account_reset = lambda: resets.append(self.h.engine.lock._is_owned())
        self.switch_token("someone-else")
        self.h.sync()
        self.assertEqual(resets, [True], "once, under the lock the reset holds")

    def test_a_new_token_for_the_same_account_closes_nothing(self):
        self.first_sync()
        resets = []
        self.h.engine.on_account_reset = lambda: resets.append(1)
        old = self.h.engine.verified_account()
        self.switch_token("pl0xuee")
        self.h.sync()
        new = self.h.engine.verified_account()
        self.assertTrue(new and new != old, "the new token was verified")
        self.assertEqual(resets, [])

    def test_same_account_new_token_keeps_data(self):
        self.first_sync()
        self.h.engine.cmd_dismiss("notif:9000000002")
        self.switch_token("pl0xuee")
        self.h.sync()
        self.assertIn("notif:9000000002", self.hidden())
        self.assertEqual(self.h.snapshot()["auth"]["login"], "pl0xuee")

    def test_failed_check_fetches_nothing_and_backs_off(self):
        self.first_sync()
        self.switch_token("x")
        self.h.transport.set_routes([{"method": "GET", "path": "/user",
                                      "responses": [{"status": 500, "headers": {}, "json": {}}]}])
        n = len(self.h.transport.calls)
        self.h.sync()
        self.assertEqual([c["url"] for c in self.h.transport.calls[n:]], [engine_mod.API + "/user"])
        self.h.sync()
        self.assertEqual(len(self.h.transport.calls), n + 1, "no retry before ACCOUNT_RETRY")
        self.assertEqual(self.h.engine.next_wake_in(), engine_mod.MAX_WAKE, "does not spin")

    # ------------------------------------------- write actions and the account

    def writes(self, since):
        return [c for c in self.h.transport.calls[since:] if c["method"] != "GET"]

    def test_queued_action_is_not_sent_after_a_switch(self):
        self.first_sync()
        e = self.h.engine
        account = e.verified_account()
        self.assertTrue(account)
        # gh switches accounts after the action was queued, before it runs
        self.h.auth.providers = [("env", lambda: self.OTHER)]
        self.h.auth.load()
        self.assertEqual(e.verified_account(), "", "new token not verified yet")
        n = len(self.h.transport.calls)
        result = {"marked": 0, "skipped": 0, "skippedKeys": [], "expired": 0}
        for action in (lambda: e.remote_mark_threads([(9000000001, BIG)], account, {}, result, NO_LIMIT),
                       lambda: e.remote_mark_read(9000000001, account, BIG, NO_LIMIT),
                       lambda: e.remote_mute(9000000001, account, BIG, {}, NO_LIMIT),
                       lambda: e.remote_rerun("pl0xuee/kvistcode", 7000000002, account, BIG, NO_LIMIT),
                       lambda: e.remote_approve("pl0xuee/kvistcode", 7000000002, account, BIG, NO_LIMIT)):
            with self.assertRaises(httpclient.AccountChanged):
                action()
        self.assertEqual(self.h.transport.calls[n:], [], "nothing reached GitHub")

    def test_bound_action_still_sent_with_the_same_account(self):
        self.first_sync()
        e = self.h.engine
        serve_thread(self.h, 9000000001)
        n = len(self.h.transport.calls)
        try:
            e.remote_mark_read(9000000001, e.verified_account(), BIG, NO_LIMIT)
        except httpclient.ApiError:
            pass  # the fixture has no route for it; only the request matters
        self.assertEqual([c["url"] for c in self.writes(n)],
                         [engine_mod.API + "/notifications/threads/9000000001"])

    def test_new_account_is_verified_before_actions(self):
        self.first_sync()
        old = self.h.engine.verified_account()
        self.switch_token("someone-else")
        self.h.auth.load()
        self.assertEqual(self.h.engine.verified_account(), "")
        self.h.sync()
        new = self.h.engine.verified_account()
        self.assertTrue(new)
        self.assertNotEqual(new, old)

    def test_old_accounts_items_are_not_known_after_a_switch(self):
        self.first_sync()
        e = self.h.engine
        self.assertTrue(e.known_thread(9000000001))
        self.assertFalse(e.known_thread(9000000999))
        self.switch_token("someone-else")
        self.h.data["notifications"] = []
        self.h.transport.set_routes(
            [r for r in support.routes_from(self.h.data) if r.get("path") != "/user"]
            + [{"method": "GET", "path": "/user", "responses": [ok({"login": "someone-else", "avatar_url": ""})]}])
        self.h.sync()
        self.assertFalse(e.known_thread(9000000001))

    def test_known_run_matches_the_offered_action(self):
        self.first_sync()
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(7000000002, updated=iso(self.h.clock() - 600), number=41)]))
        self.h.sync()
        e = self.h.engine
        self.assertEqual(e.known_run("PL0XUEE/kvistcode", 7000000002, approve=False), "pl0xuee/kvistcode")
        self.assertEqual(e.known_run("pl0xuee/kvistcode", 7000000002, approve=True), "", "not an approval")
        self.assertEqual(e.known_run("pl0xuee/kvistcode", 7000000003, approve=False), "")
        self.assertEqual(e.known_run("someone/else", 7000000002, approve=False), "")


class QueuedActions(EngineTestCase):
    """daemon.Daemon._queue_action: each write command names the account it
    is for, and is refused before any state change unless that is the
    verified account; queued jobs stay bound to it."""

    ME = "pl0xuee"  # the fixtures' viewer
    OTHER = AccountSwitch.OTHER

    def queue(self, cmd, params, account=ME):
        import queue as queue_mod
        from types import SimpleNamespace
        from backend.daemon import Daemon
        from backend.protocol import validate
        sent = []
        stub = SimpleNamespace(engine=self.h.engine, actions=queue_mod.Queue(),
                               emitter=SimpleNamespace(send=sent.append))
        p = dict(params)
        if account is not None:
            p["account"] = account
        Daemon._queue_action(stub, 1, cmd, validate(cmd, p))
        return stub.actions, sent

    def hidden(self):
        return [r[0] for r in self.h.store._all("SELECT key FROM hidden")]

    def refused(self, cmd, params, account=ME, code="account_changed"):
        with self.assertRaises(CommandError) as cm:
            self.queue(cmd, params, account)
        self.assertEqual(cm.exception.code, code, (cmd, params, account))

    def switch_unverified(self):
        self.h.auth.providers = [("env", lambda: AccountSwitch.OTHER)]
        self.h.auth.load()

    SEEN = 2**52  # "as shown": not older than anything in the fixtures
    ALL = {"items": [{"key": "notif:9000000001", "seen": SEEN}, {"key": "notif:9000000002", "seen": SEEN}]}
    CMDS = (("mark_all_read", ALL), ("mark_read", {"key": "notif:9000000001", "seen": SEEN}),
            ("mute_thread", {"key": "notif:9000000001", "seen": SEEN}),
            ("rerun_failed", {"repo": "pl0xuee/kvistcode", "runId": 7000000002, "seen": SEEN}),
            ("approve_run", {"repo": "pl0xuee/kvistcode", "runId": 7000000002, "seen": SEEN}))

    def test_account_is_required(self):
        self.first_sync()
        for cmd, params in self.CMDS + (("mark_read", {"key": "run:123", "seen": 0}),):
            self.refused(cmd, params, account=None, code="bad_params")

    def test_other_account_is_refused_before_any_change(self):
        self.first_sync()
        for cmd, params in self.CMDS:
            self.refused(cmd, params, account="someone-else")
        self.assertEqual(self.hidden(), [], "nothing hidden locally")

    def test_refused_until_the_new_account_is_verified(self):
        self.first_sync()
        self.switch_unverified()
        for cmd, params in self.CMDS:
            self.refused(cmd, params)  # even for the login shown so far
        self.assertEqual(self.hidden(), [], "a refused action changes nothing locally")

    def test_stale_action_for_the_old_account_after_a_verified_switch(self):
        self.first_sync()
        AccountSwitch.switch_token(self, "someone-else")
        self.h.sync()
        self.assertEqual(self.h.snapshot()["auth"]["login"], "someone-else")
        n = len(self.h.transport.calls)
        for cmd, params in self.CMDS:
            self.refused(cmd, params, account=self.ME)
        self.assertEqual(self.h.transport.calls[n:], [])
        # the new account, named correctly, works (nothing to mark: empty is fine)
        actions, sent = self.queue("mark_all_read", self.ALL, account="Someone-Else")
        self.assertTrue(sent or not actions.empty())

    def notifier_stub(self):
        from types import SimpleNamespace
        from backend.daemon import Daemon
        import threading
        shown, closed, sent = [], [], []

        def send(p):
            sent.append(p)
            shown.append(p["headline"])
            return p["replacesId"] or 100 + len(shown)
        import logging
        replies, withdrawn_now = [], []
        stub = SimpleNamespace(engine=self.h.engine, _cards=[], _cards_lock=threading.Lock(),
                               MAX_CARDS=Daemon.MAX_CARDS, notify_send=send, _withdraw_later=closed.append,
                               _details_cards=[], notify_withdraw=withdrawn_now.append, lockout="",
                               log=logging.getLogger("test"), emitter=SimpleNamespace(send=replies.append))
        stub.notify = lambda account, headline="h", replaces=0, urgency="normal", details=False, key="": Daemon._notify(
            stub, {"headline": headline, "account": account, "replacesId": replaces,
                   "urgency": urgency, "details": details, "key": key})
        stub._notify = lambda p: Daemon._notify(stub, p)
        stub._withdraw_now = lambda ids: Daemon._withdraw_now(stub, ids)
        stub._details_off = lambda: Daemon._details_off(stub)
        # a command through the daemon's own handler, in order, as the shell sends it
        stub.handle = lambda cmd, params: (Daemon.handle(stub, "r", cmd, params), replies.pop())[1]
        stub.withdrawn_now = withdrawn_now
        stub.reset = lambda: Daemon._withdraw_cards(stub)
        stub.closed_by_service = lambda nid: Daemon._card_closed(stub, nid)
        stub.sent = sent
        return stub, shown, closed

    def test_a_notification_is_shown_only_for_the_verified_account(self):
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        self.assertEqual(stub.notify("PL0XUEE", "mine"), 101)
        self.assertEqual(stub.notify("", "signed out"), 102, "a notice about no account")
        for account in ("someone-else",):
            with self.assertRaises(CommandError) as cm:
                stub.notify(account, "theirs")
            self.assertEqual(cm.exception.code, "account_changed")
        self.switch_unverified()  # gh switched: the old account's card on its way is dropped
        with self.assertRaises(CommandError):
            stub.notify(self.ME, "late")
        self.assertEqual(shown, ["mine", "signed out"])
        self.assertEqual(stub._cards, [101], "only cards about an account are kept to close")

    def test_an_account_change_closes_the_previous_accounts_cards(self):
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        self.h.engine.on_account_reset = stub.reset
        stub.notify(self.ME, "a")
        stub.notify("", "signed out")
        stub.notify(self.ME, "b")
        stub.notify(self.ME, "c")
        stub.closed_by_service(103)  # dismissed: gone, nothing to withdraw
        AccountSwitch.switch_token(self, "someone-else")
        self.h.sync()
        self.assertEqual(closed, [[101, 104]], "the old account's open cards, not the notice")
        self.assertEqual(stub._cards, [])
        stub.notify("someone-else", "new")
        self.assertEqual(stub._cards, [105])

    def test_turning_details_off_closes_open_cards_before_it_replies(self):
        self.details()
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        self.h.engine.on_details_off = stub._details_off
        on = {"notificationDetails": True}
        self.assertTrue(stub.handle("notify", {"headline": "acme/hidden · Secret plan", "account": self.ME,
                                                "details": True})["ok"])
        stub.notify("", "signed out")
        self.assertTrue(stub.handle("set_config", {"config": dict(on, ignoreDrafts=True)})["ok"])
        self.assertEqual(stub.withdrawn_now, [], "details still on")
        # the card the shell sent just before turning details off was handled
        # first (in order): it is withdrawn before set_config replies
        reply = stub.handle("set_config", {"config": {}})
        self.assertTrue(reply["ok"])
        self.assertEqual(stub.withdrawn_now, [[101]], "the account card, not the notice")
        self.assertEqual(closed, [], "not left to a background thread")
        self.assertEqual((stub._cards, stub._details_cards), ([], []))
        # and one sent after it is refused
        r = stub.handle("notify", {"headline": "acme/hidden · Late", "account": self.ME, "details": True})
        self.assertEqual(r["error"]["code"], "details_off")
        stub.notify(self.ME, "Review requested")  # a generic card, details off
        stub.handle("set_config", {"config": {"ignoreDrafts": True}})
        self.assertEqual(stub.withdrawn_now, [[101]], "only on the change")
        self.assertEqual(shown, ["acme/hidden · Secret plan", "signed out", "Review requested"])

    def test_a_card_whose_item_is_no_longer_wanted_is_refused(self):
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        e = self.h.engine
        key = "notif:9000000002"  # a mention in acme/widgets
        self.assertEqual(stub.notify(self.ME, "a", key=key), 101)
        e.cmd_set_config({"mutedRepos": ["acme/widgets"]})
        self.card_refused(stub, "suppressed", key=key)
        e.cmd_set_config({"excludeOrgs": ["ACME"]})
        self.card_refused(stub, "suppressed", key=key)
        e.cmd_set_config({"levels": {"mention": "badge"}})
        self.card_refused(stub, "suppressed", key=key)
        e.cmd_set_config({})
        e.cmd_snooze(key, 60)
        self.card_refused(stub, "suppressed", key=key)
        self.assertEqual(stub.notify(self.ME, "other", key="notif:9000000001"), 102, "another item")
        self.assertEqual(stub.notify(self.ME, "gone", key="notif:1"), 103, "an item no longer listed")
        self.assertEqual(stub.notify("", "notice", key="system:signed_out"), 104)
        self.assertEqual(shown, ["a", "other", "gone", "notice"])

    def card_refused(self, stub, code, **kw):
        with self.assertRaises(CommandError) as cm:
            stub.notify(self.ME, "x", **kw)
        self.assertEqual(cm.exception.code, code)

    def test_a_card_with_details_is_refused_once_details_are_off(self):
        self.details()
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        self.assertEqual(stub.notify(self.ME, "acme/hidden · Secret", details=True), 101)
        self.h.engine.cmd_set_config({})  # worded before this, displayed after
        self.card_refused(stub, "details_off", details=True)
        self.assertEqual(stub.notify(self.ME, "Review requested", details=False), 102, "the generic wording")
        self.assertEqual(stub.notify("", "signed out", details=False), 103)
        with self.assertRaises(CommandError):
            stub.notify("", "x", details=True)  # not even for a notice about no account
        self.assertEqual(shown, ["acme/hidden · Secret", "Review requested", "signed out"])
        self.assertNotIn(104, stub._cards)

    def test_cards_follow_the_settings_at_display_time(self):
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        e = self.h.engine
        e.cmd_set_config({"desktopNotifications": False})
        self.card_refused(stub, "suppressed")
        self.card_refused(stub, "suppressed", urgency="critical")
        e.cmd_set_config({})
        e.cmd_snooze_all(60)
        self.card_refused(stub, "suppressed")
        self.card_refused(stub, "suppressed", urgency="critical")
        e.cmd_snooze_all(0)
        # harness local time is 12:00 UTC
        e.cmd_set_config({"quietHoursEnabled": True, "quietHoursStart": "11:00", "quietHoursEnd": "13:00"})
        self.card_refused(stub, "suppressed")
        self.card_refused(stub, "suppressed", urgency="critical")
        e.cmd_set_config({"quietHoursEnabled": True, "quietHoursStart": "11:00", "quietHoursEnd": "13:00",
                          "quietHoursAllowUrgent": True})
        self.card_refused(stub, "suppressed")
        self.assertEqual(stub.notify(self.ME, "urgent", urgency="critical"), 101, "urgent let through")
        e.cmd_set_config({"quietHoursEnabled": True, "quietHoursStart": "13:00", "quietHoursEnd": "14:00"})
        self.assertEqual(stub.notify(self.ME, "after"), 102)
        self.assertEqual(shown, ["urgent", "after"])
        self.assertEqual(stub._cards, [101, 102])

    def test_the_daemon_withdraws_cards_on_both_hooks(self):
        import os
        import tempfile
        from fake import FakeTransport
        with tempfile.TemporaryDirectory() as d:
            t = FakeTransport.from_dir(support.FIXTURES)
            dm = daemon_mod.Daemon(state_path=d, transport=t, token_provider=t.token)
            try:
                self.assertEqual(dm.engine.on_account_reset, dm._withdraw_cards)
                self.assertEqual(dm.engine.on_details_off, dm._details_off)
            finally:
                dm.store.close()
                if isinstance(dm._lock_fd, int):
                    os.close(dm._lock_fd)

    def test_a_card_replaces_only_its_own_accounts_open_card(self):
        self.first_sync()
        stub, shown, closed = self.notifier_stub()
        self.h.engine.on_account_reset = stub.reset
        self.assertEqual(stub.notify(self.ME, "summary"), 101)
        self.assertEqual(stub.notify(self.ME, "summary 2", replaces=101), 101, "its own open card")
        self.assertEqual(stub.notify(self.ME, "x", replaces=7), 103, "not another app's card")
        self.assertEqual(stub.notify("", "notice", replaces=101), 104, "not from a notice about no account")
        stub.closed_by_service(103)
        self.assertEqual(stub.notify(self.ME, "y", replaces=103), 105, "not a closed one")
        AccountSwitch.switch_token(self, "someone-else")
        self.h.sync()
        self.assertEqual(stub.notify("someone-else", "new", replaces=101), 106, "not one being withdrawn")
        self.assertEqual([p["replacesId"] for p in stub.sent], [0, 101, 0, 0, 0, 0])

    def hidden_rows(self):
        return {r[0]: r[1] for r in self.h.store._all("SELECT key, until FROM hidden")}

    def snoozed_then_queued(self, cmd, params):
        """A snoozed thread (a row worth restoring), then a write that hides it."""
        self.first_sync()
        self.h.engine.cmd_snooze("notif:9000000001", 60)
        self.h.engine.cmd_snooze("notif:9000000002", 60)
        self.snoozed = self.hidden_rows()
        actions, _ = self.queue(cmd, params)
        return actions.get_nowait()

    def test_a_failed_old_action_restores_nothing_into_the_new_account(self):
        for cmd, params in self.CMDS[:3]:
            with self.subTest(cmd):
                self.tearDown()
                self.setUp()
                job = self.snoozed_then_queued(cmd, params)
                AccountSwitch.switch_token(self, "someone-else")
                self.h.sync()  # verified: the old account's data is gone
                self.assertEqual(self.hidden(), [])
                with self.assertRaises(httpclient.AccountChanged):
                    job.fn()  # bound to the old account: refused, then rolled back
                self.assertEqual(self.hidden(), [], "no old thread keys or snooze times")

    def test_an_old_action_expiring_after_a_switch_restores_nothing(self):
        for cmd, params in self.CMDS[:3]:
            with self.subTest(cmd):
                self.tearDown()
                self.setUp()
                job = self.snoozed_then_queued(cmd, params)
                AccountSwitch.switch_token(self, "someone-else")
                self.h.sync()
                self.h.engine.cmd_dismiss("notif:9000000001")  # the new account's own row
                job.undo()  # what the reaper does when the window ends
                self.assertEqual(self.hidden_rows(), {"notif:9000000001": 0}, "left as the new account has it")

    def test_a_new_token_for_the_same_account_still_rolls_back(self):
        job = self.snoozed_then_queued("mark_read", {"key": "notif:9000000001", "seen": self.SEEN})
        snoozed = self.snoozed["notif:9000000001"]
        self.assertGreater(snoozed, 0)
        self.assertEqual(self.h.store.hidden_all()["notif:9000000001"]["until"], 0, "hidden by the action")
        AccountSwitch.switch_token(self, self.ME)
        self.h.sync()
        job.undo()
        self.assertEqual(self.hidden_rows()["notif:9000000001"], snoozed, "still snoozed, as before")

    def test_login_case_does_not_matter(self):
        self.first_sync()
        actions, _ = self.queue("mark_all_read", self.ALL, account="PL0XUEE")
        self.assertFalse(actions.empty())

    def test_unknown_items_are_refused(self):
        self.first_sync()
        self.refused("mark_read", {"key": "notif:9000000999", "seen": self.SEEN}, code="not_found")
        self.refused("approve_run", {"repo": "pl0xuee/kvistcode", "runId": 7000000002, "seen": self.SEEN},
                     code="not_found")

    def test_local_only_mark_read_hides_without_a_request(self):
        self.first_sync()
        actions, sent = self.queue("mark_read", {"key": "run:123", "seen": 0})
        self.assertTrue(actions.empty())
        self.assertTrue(sent and sent[0]["ok"])
        self.assertIn("run:123", self.hidden())

    def test_local_only_mark_read_is_bound_to_the_account_too(self):
        self.first_sync()
        self.refused("mark_read", {"key": "run:124", "seen": 0}, account="someone-else")
        self.switch_unverified()
        self.refused("mark_read", {"key": "run:124", "seen": 0})
        self.h.auth.mark_rejected()  # signed out: no token at all
        self.refused("mark_read", {"key": "run:125", "seen": 0})
        self.assertEqual(self.hidden(), [], "nothing hidden")

    def local(self, cmd, params, account=ME):
        from types import SimpleNamespace
        from backend.daemon import Daemon
        from backend.protocol import validate
        p = dict(params, account=account)
        Daemon._local_action(SimpleNamespace(engine=self.h.engine), cmd, validate(cmd, p))

    LOCAL = (("dismiss", {"key": "run:123"}), ("snooze", {"key": "run:123", "minutes": 60}),
             ("mark_activity_seen", {}))

    def test_dismiss_and_snooze_are_bound_to_the_account(self):
        self.first_sync()
        for cmd, params in self.LOCAL:
            with self.assertRaises(CommandError) as cm:
                self.local(cmd, params, account="someone-else")
            self.assertEqual(cm.exception.code, "account_changed")
        self.assertEqual(self.hidden(), [])
        self.switch_unverified()
        for cmd, params in self.LOCAL:
            with self.assertRaises(CommandError):
                self.local(cmd, params)  # the shown login, not verified for this token
        self.assertEqual(self.hidden(), [], "a stale card cannot hide the next account's items")

    def test_dismiss_and_snooze_for_the_verified_account(self):
        self.first_sync()
        self.local("dismiss", {"key": "run:123"}, account="PL0XUEE")
        self.local("snooze", {"key": "run:124", "minutes": 60})
        self.assertTrue({"run:123", "run:124"} <= set(self.hidden()))

    def t_ms(self, tid):
        return self.h.engine.thread_updated(tid)

    def accept_patches(self):
        self.h.transport.routes.insert(0, {"method": "PATCH", "path": "/notifications/threads/",
                                           "responses": [{"status": 205, "json": None}]})

    def test_mark_all_read_marks_exactly_the_confirmed_threads(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        serve_thread(self.h, 9000000003)
        n = len(self.h.transport.calls)
        actions, sent = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": self.t_ms(9000000001)},
            {"key": "notif:9000000003", "seen": self.t_ms(9000000003)}]})
        job = actions.get_nowait()
        fn, data = job.fn, job.data
        self.assertEqual(set(self.hidden()), {"notif:9000000001", "notif:9000000003"},
                         "only the confirmed threads are hidden, no CI or other items")
        fn()
        self.assertEqual(data, {"marked": 2, "skipped": 0, "skippedKeys": [], "expired": 0})
        calls = [(c["method"], c["url"]) for c in self.h.transport.calls[n:]]
        self.assertIn(("PATCH", engine_mod.API + "/notifications/threads/9000000001"), calls)
        self.assertIn(("PATCH", engine_mod.API + "/notifications/threads/9000000003"), calls)
        self.assertFalse([c for c in calls if c == ("PUT", engine_mod.API + "/notifications")
                          or "threads/9000000002" in c[1]], "no account-wide write, nothing unconfirmed")

    def test_mark_all_read_skips_threads_changed_since_shown(self):
        self.first_sync()
        actions, sent = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": self.t_ms(9000000001) - 1},  # new activity since
            {"key": "notif:9000000999", "seen": self.SEEN},                   # not this account's
            {"key": "notif:9000000002", "seen": self.t_ms(9000000002)}]})
        job = actions.get_nowait()
        fn, data = job.fn, job.data
        self.assertEqual(data, {"marked": 0, "skipped": 2, "skippedKeys": ["notif:9000000001", "notif:9000000999"], "expired": 0})
        self.assertEqual(self.hidden(), ["notif:9000000002"])
        # nothing left to mark: a reply, no job
        actions, sent = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": 0}]})
        self.assertTrue(actions.empty())
        self.assertEqual(sent[0]["data"], {"marked": 0, "skipped": 1, "skippedKeys": ["notif:9000000001"], "expired": 0})

    def test_mark_read_refuses_a_thread_changed_since_shown(self):
        self.first_sync()
        for cmd in ("mark_read", "mute_thread"):
            self.refused(cmd, {"key": "notif:9000000001", "seen": self.t_ms(9000000001) - 1}, code="changed")
        self.assertEqual(self.hidden(), [])
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})
        self.assertFalse(actions.empty())

    def test_failed_mark_shows_the_unmarked_threads_again(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        serve_thread(self.h, 9000000002)
        actions, _ = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": self.SEEN}, {"key": "notif:9000000002", "seen": self.SEEN}]})
        fn = actions.get_nowait().fn
        real = self.h.engine.client.request

        def fail_second(method, url, *a, **kw):
            if method == "PATCH" and url.endswith("/9000000002"):
                raise httpclient.ApiError("boom", 500)
            return real(method, url, *a, **kw)
        self.h.engine.client.request = fail_second
        try:
            with self.assertRaises(httpclient.ApiError):
                fn()
        finally:
            self.h.engine.client.request = real
        self.assertEqual(self.hidden(), ["notif:9000000001"], "the unmarked thread is shown again")

    def test_threads_filtered_out_of_the_inbox_are_refused(self):
        self.first_sync()
        self.h.engine.cmd_set_config({"mutedRepos": ["acme/widgets"]})  # 9000000001 and 2
        for cmd in ("mark_read", "mute_thread"):
            self.refused(cmd, {"key": "notif:9000000001", "seen": self.SEEN}, code="not_found")
        actions, sent = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000002", "seen": self.SEEN}, {"key": "notif:9000000002", "seen": self.SEEN}]})
        self.assertTrue(actions.empty())
        self.assertEqual(sent[0]["data"], {"marked": 0, "skipped": 1, "skippedKeys": ["notif:9000000002"], "expired": 0},
                         "a key listed twice counts once")
        self.assertEqual(self.hidden(), [])

    def test_failed_mark_keeps_an_earlier_snooze(self):
        self.first_sync()
        e = self.h.engine
        serve_thread(self.h, 9000000001)
        e.cmd_snooze("notif:9000000001", 60)
        until = e.store.hidden_all()["notif:9000000001"]["until"]
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.SEEN})
        fn = actions.get_nowait().fn
        self.assertEqual(e.store.hidden_all()["notif:9000000001"]["until"], 0, "hidden as read")
        with self.assertRaises(httpclient.ApiError):
            fn()  # no PATCH route: GitHub answers 404
        self.assertEqual(e.store.hidden_all()["notif:9000000001"]["until"], until, "still snoozed, not shown early")

    def test_each_thread_is_checked_on_github_right_before_marking(self):
        self.first_sync()
        self.accept_patches()
        t1, t3 = self.t_ms(9000000001), self.t_ms(9000000003)
        serve_thread(self.h, 9000000001, t1 + 60000)  # new activity after the last fetch
        serve_thread(self.h, 9000000003)
        n = len(self.h.transport.calls)
        actions, _ = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": t1}, {"key": "notif:9000000003", "seen": t3}]})
        job = actions.get_nowait()
        fn, data = job.fn, job.data
        fn()
        self.assertEqual(data, {"marked": 1, "skipped": 1, "skippedKeys": ["notif:9000000001"], "expired": 0})
        patched = [c["url"] for c in self.h.transport.calls[n:] if c["method"] == "PATCH"]
        self.assertEqual(patched, [engine_mod.API + "/notifications/threads/9000000003"])
        self.assertEqual(self.hidden(), ["notif:9000000003"], "the changed thread is shown again")

    def test_single_writes_check_github_first(self):
        self.first_sync()
        self.accept_patches()
        t1 = self.t_ms(9000000001)
        serve_thread(self.h, 9000000001, t1 + 60000)
        for cmd in ("mark_read", "mute_thread"):
            n = len(self.h.transport.calls)
            actions, _ = self.queue(cmd, {"key": "notif:9000000001", "seen": t1})
            fn = actions.get_nowait().fn
            with self.assertRaises(engine_mod.Changed):
                fn()
            self.assertEqual([c for c in self.h.transport.calls[n:] if c["method"] != "GET"], [], cmd)
            self.assertEqual(self.hidden(), [], "shown again")

    def mute_routes(self, *updated, patch_status=205):
        """GitHub's copy of thread 9000000001 at each check, and its writes."""
        path = "/notifications/threads/9000000001"
        r = self.h.transport.routes
        r.insert(0, {"method": "PUT", "path": path + "/subscription",
                     "responses": [ok({"ignored": True})]})
        r.insert(0, {"method": "PATCH", "path": path, "responses": [{"status": patch_status, "json": None}]})
        r.insert(0, {"method": "GET", "path": path, "exact": True,
                     "responses": [ok({"updated_at": iso(u / 1000)}) for u in updated]})
        for i in range(3):  # hit counters are per index: start these afresh
            self.h.transport.counters.pop(i, None)
        return engine_mod.API + path

    def mute(self, seen):
        actions, _ = self.queue("mute_thread", {"key": "notif:9000000001", "seen": seen})
        job = actions.get_nowait()
        fn, data = job.fn, job.data
        self.assertEqual(self.hidden(), ["notif:9000000001"])
        n = len(self.h.transport.calls)
        fn()
        return data, [(c["method"], c["url"]) for c in self.h.transport.calls[n:]]

    def test_mute_checks_github_again_before_marking_read(self):
        self.first_sync()
        t1 = self.t_ms(9000000001)
        url = self.mute_routes(t1, t1)
        data, calls = self.mute(t1)
        self.assertEqual(calls, [("GET", url), ("PUT", url + "/subscription"), ("GET", url), ("PATCH", url)])
        self.assertEqual(data, {"markedRead": True})
        self.assertEqual(self.hidden(), ["notif:9000000001"])

    def test_mute_leaves_new_activity_during_the_mute_unread(self):
        self.first_sync()
        t1 = self.t_ms(9000000001)
        url = self.mute_routes(t1, t1 + 60000)  # a comment lands while the mute is sent
        data, calls = self.mute(t1)
        self.assertEqual(calls, [("GET", url), ("PUT", url + "/subscription"), ("GET", url)])
        self.assertEqual(data, {"markedRead": False})
        self.assertEqual(self.hidden(), [], "unread: shown again")
        self.assertTrue(self.h.engine.src["notifications"].forced, "fetched again")

    def test_mute_that_cannot_mark_read_still_reports_the_mute(self):
        self.first_sync()
        t1 = self.t_ms(9000000001)
        self.mute_routes(t1, t1, patch_status=500)
        data, calls = self.mute(t1)
        self.assertEqual([m for m, _ in calls][:3], ["GET", "PUT", "GET"])
        self.assertEqual(data, {"markedRead": False})
        self.assertEqual(self.hidden(), [])

    def late_after(self, method):
        """Make time run out right after the first `method` request."""
        real = self.h.engine.client.request

        def request(m, *a, **k):
            res = real(m, *a, **k)
            if m == method:
                self.h.clock.advance(daemon_mod.ACTION_WINDOW_S + daemon_mod.MARK_ALL_WINDOW_S)
            return res
        self.h.engine.client.request = request

    def writes_after(self, n):
        return [(c["method"], c["url"]) for c in self.h.transport.calls[n:] if c["method"] != "GET"]

    def test_no_write_starts_after_its_window(self):
        self.first_sync()
        self.accept_patches()
        shown = self.ci_run()
        serve_thread(self.h, 9000000001)
        serve(self.h, "/repos/pl0xuee/kvistcode/actions/runs/7000000002", shown)
        run = {"repo": "pl0xuee/kvistcode", "runId": 7000000002, "seen": shown}
        for cmd, params in (("rerun_failed", run),
                            ("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)}),
                            ("mute_thread", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})):
            actions, _ = self.queue(cmd, params)
            fn = actions.get_nowait().fn
            self.h.clock.advance(daemon_mod.ACTION_WINDOW_S)  # waited in the queue
            n = len(self.h.transport.calls)
            with self.assertRaises(engine_mod.Expired) as cm:
                fn()
            self.assertEqual(cm.exception.code, "expired")
            self.assertEqual(self.h.transport.calls[n:], [], f"{cmd}: no request at all, not even the check")
            self.assertEqual(self.hidden(), [], "shown again")

    def test_approval_is_not_sent_after_its_window(self):
        self.first_sync()
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(workflow_runs=[
            run(7000000007, status="action_required", updated=iso(self.h.clock() - 60))]))
        self.h.sync()
        shown = self.h.engine.run_shown("pl0xuee/kvistcode", 7000000007, True)[1]
        self.assertTrue(shown)
        serve(self.h, "/repos/pl0xuee/kvistcode/actions/runs/7000000007", shown)
        actions, _ = self.queue("approve_run", {"repo": "pl0xuee/kvistcode", "runId": 7000000007, "seen": shown})
        fn = actions.get_nowait().fn
        self.h.clock.advance(daemon_mod.ACTION_WINDOW_S)
        n = len(self.h.transport.calls)
        with self.assertRaises(engine_mod.Expired):
            fn()
        self.assertEqual(self.writes_after(n), [])

    def test_an_approval_is_not_resent_after_a_401_once_its_time_is_up(self):
        self.first_sync()
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(workflow_runs=[
            run(7000000007, status="action_required", updated=iso(self.h.clock() - 60))]))
        self.h.sync()
        shown = self.h.engine.run_shown("pl0xuee/kvistcode", 7000000007, True)[1]
        path = "/repos/pl0xuee/kvistcode/actions/runs/7000000007"
        serve(self.h, path, shown)
        self.h.transport.routes.insert(0, {"method": "POST", "path": path + "/approve", "responses": [
            {"status": 401, "json": {"message": "Bad credentials"}}, {"status": 204, "json": None}]})
        self.h.transport.counters.clear()
        actions, _ = self.queue("approve_run", {"repo": "pl0xuee/kvistcode", "runId": 7000000007, "seen": shown})
        fn = actions.get_nowait().fn
        t = self.h.transport
        real = t.request

        def request(method, *a, **k):  # the 401 comes back after the window
            res = real(method, *a, **k)
            if method == "POST":
                self.h.clock.advance(daemon_mod.ACTION_WINDOW_S)
            return res
        t.request = request
        n = len(self.h.transport.calls)
        with self.assertRaises(engine_mod.Expired):
            fn()
        self.assertEqual([c["method"] for c in self.h.transport.calls[n:]], ["GET", "POST"], "not sent again")

    def test_a_write_held_up_reading_the_token_is_not_sent_late(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})
        fn = actions.get_nowait().fn
        auth = self.h.engine.client.auth
        real = auth.token
        reads = []

        n = len(self.h.transport.calls)

        def token():  # the first read for the PATCH (the GET is out) waits past the window
            if len(self.h.transport.calls) > n and not reads:
                reads.append(1)
                self.h.clock.advance(daemon_mod.ACTION_WINDOW_S)
            return real()
        auth.token = token
        with self.assertRaises(engine_mod.Expired):
            fn()
        self.assertEqual([c["method"] for c in self.h.transport.calls[n:]], ["GET"], "the PATCH never left")

    def test_a_write_is_not_sent_if_another_account_is_verified_while_connecting(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})
        fn = actions.get_nowait().fn
        transport = self.h.transport
        real = transport.request

        def request(method, *a, **k):  # the PATCH connects; meanwhile another account is verified
            if method == "PATCH":
                self.h.engine.verified_fp = "f" * 16
                httpclient._conn_local.guard()
            return real(method, *a, **k)
        transport.request = request
        n = len(transport.calls)
        with self.assertRaises(httpclient.AccountChanged):
            fn()
        self.assertEqual(self.writes_after(n), [], "the PATCH never left")

    def test_writes_stop_when_the_backend_stops(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})
        fn = actions.get_nowait().fn
        self.h.engine.halt.set()
        n = len(self.h.transport.calls)
        with self.assertRaises(engine_mod.Expired):
            fn()
        self.assertEqual(self.writes_after(n), [])

    def test_mute_out_of_time_after_the_mute_stays_unread(self):
        self.first_sync()
        t1 = self.t_ms(9000000001)
        url = self.mute_routes(t1, t1)
        self.late_after("PUT")
        data, calls = self.mute(t1)
        self.assertEqual(calls, [("GET", url), ("PUT", url + "/subscription")])
        self.assertEqual(data, {"markedRead": False})
        self.assertEqual(self.hidden(), [])

    def test_mark_all_read_leaves_threads_not_reached_in_time_unread(self):
        self.first_sync()
        self.accept_patches()
        serve_thread(self.h, 9000000001)
        serve_thread(self.h, 9000000003)
        actions, _ = self.queue("mark_all_read", {"items": [
            {"key": "notif:9000000001", "seen": self.t_ms(9000000001)},
            {"key": "notif:9000000003", "seen": self.t_ms(9000000003)}]})
        job = actions.get_nowait()
        self.late_after("PATCH")
        n = len(self.h.transport.calls)
        job.fn()
        t1 = engine_mod.API + "/notifications/threads/9000000001"
        self.assertEqual([(c["method"], c["url"]) for c in self.h.transport.calls[n:]], [("GET", t1), ("PATCH", t1)])
        self.assertEqual(job.data, {"marked": 1, "skipped": 0, "skippedKeys": ["notif:9000000003"], "expired": 1})
        self.assertEqual(self.hidden(), ["notif:9000000001"], "the unmarked one is shown again")

    def test_a_job_that_waits_past_its_deadline_is_answered_unsent(self):
        from types import SimpleNamespace
        self.first_sync()
        actions, _ = self.queue("mark_read", {"key": "notif:9000000001", "seen": self.t_ms(9000000001)})
        sent = []
        stub = SimpleNamespace(engine=self.h.engine, actions=actions, emitter=SimpleNamespace(send=sent.append),
                               snap=SimpleNamespace(request=lambda: None))
        daemon_mod.Daemon.expire_waiting(stub)
        self.assertEqual(sent, [], "still in time")
        self.h.clock.advance(daemon_mod.ACTION_WINDOW_S)
        daemon_mod.Daemon.expire_waiting(stub)
        self.assertEqual([(m["ok"], m["error"]["code"]) for m in sent], [(False, "expired")])
        self.assertEqual(self.hidden(), [], "shown again")
        job = actions.get_nowait()
        ran = []
        job.fn = lambda: ran.append(1)
        daemon_mod.Daemon.run_job(stub, job)
        self.assertEqual((ran, len(sent)), ([], 1), "the worker never runs it, nor answers twice")

    def test_shutdown_stops_writes_first(self):
        import threading
        from types import SimpleNamespace
        worker = SimpleNamespace(join=lambda timeout: None, is_alive=lambda: True)
        stub = SimpleNamespace(engine=self.h.engine, stop=threading.Event(),
                               log=SimpleNamespace(info=lambda *a: None, handlers=[]))
        daemon_mod.Daemon.shutdown(stub, worker)
        self.assertTrue(self.h.engine.halt.is_set())

    def ci_run(self):
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(7000000002, updated=iso(self.h.clock() - 600), number=41)]))
        self.h.sync()
        return self.h.engine.run_shown("pl0xuee/kvistcode", 7000000002, False)[1]

    def test_rerun_acts_on_the_run_as_shown(self):
        self.first_sync()
        shown = self.ci_run()
        params = {"repo": "pl0xuee/kvistcode", "runId": 7000000002}
        self.refused("rerun_failed", dict(params, seen=shown - 1), code="changed")
        path = "/repos/pl0xuee/kvistcode/actions/runs/7000000002"
        serve(self.h, path, shown + 60000)  # re-run by someone else since
        actions, _ = self.queue("rerun_failed", dict(params, seen=shown))
        fn = actions.get_nowait().fn
        n = len(self.h.transport.calls)
        with self.assertRaises(engine_mod.Changed):
            fn()
        self.assertEqual([c for c in self.h.transport.calls[n:] if c["method"] == "POST"], [])
        serve(self.h, path, shown)
        self.h.transport.routes.insert(0, {"method": "POST", "path": path + "/rerun-failed-jobs",
                                           "responses": [{"status": 201, "json": None}]})
        n = len(self.h.transport.calls)
        fn()
        self.assertEqual([c["url"] for c in self.h.transport.calls[n:] if c["method"] == "POST"],
                         [engine_mod.API + path + "/rerun-failed-jobs"])

    def test_runs_filtered_out_of_the_ci_tab_are_refused(self):
        self.first_sync()
        self.ci_run()
        self.h.engine.cmd_set_config({"mutedRepos": ["pl0xuee/kvistcode"]})
        self.refused("rerun_failed", {"repo": "pl0xuee/kvistcode", "runId": 7000000002, "seen": self.SEEN},
                     code="not_found")

    def test_enterprise_managed_user_login(self):
        self.first_sync()
        AccountSwitch.switch_token(self, "jdoe_acme")
        self.h.sync()
        self.assertEqual(self.h.snapshot()["auth"]["login"], "jdoe_acme")
        actions, sent = self.queue("mark_all_read", self.ALL, account="jdoe_acme")
        self.assertTrue(sent or not actions.empty())

    def test_notification_without_an_account(self):
        self.h.auth.login = ""
        self.h.engine._notify({"mode": "single", "items": []})
        self.assertEqual(self.h.notifies[-1]["account"], "")

    def test_token_switch_mid_sync_fetches_nothing_more(self):
        self.first_sync()
        e = self.h.engine
        real = e._run_prs  # the first source of a sync

        def run_then_switch(now):
            out = real(now)
            # another thread re-reads the token mid-sync (gh auth switch);
            # GitHub would now answer as the other account
            AccountSwitch.switch_token(self, "someone-else")
            self.h.auth.load()
            return out
        e._run_prs = run_then_switch
        n = len(self.h.transport.calls)
        self.h.sync()
        e._run_prs = real
        other = [c for c in self.h.transport.calls[n:] if self.OTHER in c["headers"].get("Authorization", "")]
        self.assertEqual(other, [], "nothing fetched with the unverified token")
        self.assertEqual(self.h.snapshot()["auth"]["login"], self.ME, "viewer not taken from the new token")
        self.assertEqual(e.verified_account(), "")
        # the next tick checks the new account first, and resets for it
        n = len(self.h.transport.calls)
        self.h.sync()
        self.assertEqual(self.h.transport.calls[n]["url"], engine_mod.API + "/user")
        self.assertEqual(self.h.snapshot()["auth"]["login"], "someone-else")
        self.assertTrue(e.verified_account())

    def test_queued_job_is_bound_to_the_account_at_queue_time(self):
        self.first_sync()
        actions, _ = self.queue("mark_all_read", self.ALL)
        fn = actions.get_nowait().fn
        self.switch_unverified()
        n = len(self.h.transport.calls)
        with self.assertRaises(httpclient.AccountChanged):
            fn()
        self.assertEqual(self.h.transport.calls[n:], [])

    def test_notifications_carry_their_account(self):
        self.h.sync()
        self.h.take()
        self.h.set_data(lambda d: d["notifications"].append(
            thread(9000000077, "mention", "Ping", "acme/widgets", updated=iso(self.h.clock()))))
        self.h.sync()
        sent = self.h.notifies
        self.assertTrue(sent, "a new mention notifies")
        self.assertTrue(all(n.get("account") == self.ME for n in sent))

    def test_token_changing_during_the_account_check_is_not_recorded(self):
        self.first_sync()
        e, auth = self.h.engine, self.h.auth
        old_fp = e.verified_fp
        self.switch_unverified()
        third = "ghp_thirdACCOUNTtokendddddddddddddddddddd"
        real_clear = self.h.store.clear_http_cache

        def clear_then_switch():
            real_clear()
            # the token changes again between reading its fingerprint and GET /user
            auth.providers = [("env", lambda: third)]
            auth.load()
        self.h.store.clear_http_cache = clear_then_switch
        n = len(self.h.transport.calls)
        self.h.sync()
        self.h.store.clear_http_cache = real_clear
        self.assertEqual(self.h.transport.calls[n:], [], "GET /user not sent with a token other than the one checked")
        self.assertEqual(e.verified_fp, old_fp, "nothing recorded")
        self.assertEqual(e.verified_account(), "")
        self.assertEqual(self.h.snapshot()["auth"]["login"], self.ME)

    def test_notifications_without_a_verified_account_are_tagged_empty(self):
        self.first_sync()
        self.switch_unverified()
        self.h.engine._notify({"mode": "single", "items": []})
        self.assertEqual(self.h.notifies[-1]["account"], "")
