"""Regression tests for the backend review findings (one class per finding)."""

import io
from backend.engine import parse_version
from backend.version import VERSION
import json
import logging
import sys
import threading
import types
import unittest

import support
from support import API_HEADERS, Clock, Harness, iso, ok, routes_from, run, thread
from backend import daemon as daemon_mod
from backend import engine as engine_mod
from backend import logsetup, sanitize
from backend.auth import REJECT_RETRY_S, Auth
from backend.protocol import Emitter, reply_err
from backend.sources import followers as followers_mod
from backend.sources import notifications as notif_mod


def keys(items):
    return [i["key"] for i in items]


def calls_to(h, fragment):
    return [c for c in h.transport.calls if fragment in c["url"]]


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def first_sync(self):
        self.h.sync()
        self.assertEqual(self.h.take(), [])


# ------------------------------------------------------------------ 1

class NoSpinWhileBlocked(Base):
    def test_rate_limited_wakes_at_reset_not_every_200ms(self):
        self.first_sync()
        self.h.set_routes([{"method": "GET", "path": "/notifications", "responses": [
            {"status": 403, "headers": {**API_HEADERS, "Retry-After": "300"},
             "json": {"message": "secondary rate limit"}}]}])
        self.h.clock.advance(120)
        self.h.engine.tick()
        self.assertTrue(self.h.engine.src["notifications"].forced)
        self.assertGreater(self.h.engine.next_wake_in(), 29.0)  # MAX_WAKE cap, not 0.2
        self.h.clock.advance(290)
        self.assertAlmostEqual(self.h.engine.next_wake_in(), 10.5, delta=0.01)

    def test_offline_wakes_at_retry_time(self):
        self.first_sync()
        self.h.set_routes([{"method": "GET", "path": "", "responses": [{"error": "offline"}]},
                           {"method": "POST", "path": "", "responses": [{"error": "offline"}]}])
        self.h.clock.advance(3600)
        self.h.engine.tick()
        self.assertTrue(self.h.engine.offline)
        self.assertAlmostEqual(self.h.engine.next_wake_in(), engine_mod.OFFLINE_RETRY, delta=0.01)

    def test_pending_flap_dropped_when_repo_stops_being_polled(self):
        self.first_sync()
        self.h.clock.advance(60)
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(5555, updated=iso(self.h.clock() - 5))]))
        self.h.sync()
        self.assertEqual(len(self.h.engine.pending), 1)
        self.h.engine.cmd_set_config({"mutedCiRepos": ["pl0xuee/kvistcode"]})
        for _ in range(3):
            self.h.clock.advance(200)
            self.h.engine.tick()
            self.assertEqual(self.h.engine.pending, {})
            self.assertGreater(self.h.engine.next_wake_in(), 1.0)

    def test_overdue_fast_entry_of_a_broken_repo_is_rescheduled(self):
        self.first_sync()
        self.h.engine.ci_fast_due["pl0xuee/kvistcode"] = self.h.clock() - 1
        self.h.set_routes([{"method": "GET", "path": "/repos/", "responses": [
            {"status": 422, "headers": API_HEADERS, "json": {"message": "nope"}}]}] + routes_from(self.h.data))
        self.h.engine.tick()
        self.assertGreater(self.h.engine.ci_fast_due["pl0xuee/kvistcode"], self.h.clock())
        self.assertGreater(self.h.engine.next_wake_in(), 1.0)


# ------------------------------------------------------------------ 2

class NotificationsPageCache(Base):
    NEXT = '<https://api.github.com/notifications?all=false&participating=false&per_page=50&page=2>; rel="next"'
    PAGE2 = "/notifications?all=false&participating=false&per_page=50&page=2"

    def test_failed_page_two_does_not_commit_page_one_etag(self):
        self.first_sync()
        page1 = [thread(4242, title="NEW mention", updated=iso(support.NOW + 60))]
        page2 = [thread(4243, title="page two", updated=iso(support.NOW + 50))]
        self.h.set_routes([
            {"method": "GET", "path": self.PAGE2, "exact": True, "responses": [
                {"status": 502, "headers": API_HEADERS, "json": {}}, ok(page2)]},
            {"method": "GET", "path": "/notifications", "responses": [
                ok(page1, {"ETag": '"v2"', "Link": self.NEXT, "X-Poll-Interval": "60"})]},
        ] + routes_from(self.h.data)[1:])
        self.h.clock.advance(120)
        self.h.sync()
        self.assertEqual(self.h.engine.src["notifications"].status, "error")
        cached = self.h.store.cache_get(notif_mod.LIST_URL)
        self.assertNotEqual((cached or {}).get("etag"), '"v2"', "page 1 validator must not be committed")
        self.h.clock.advance(1000)
        self.h.sync()
        self.assertEqual(self.h.engine.src["notifications"].status, "ok")
        inbox = keys(self.h.snapshot()["inbox"])
        self.assertIn("notif:4242", inbox)
        self.assertIn("notif:4243", inbox)
        self.assertEqual(self.h.store.cache_get(notif_mod.LIST_URL)["etag"], '"v2"')
        # and now a 304 reuses the complete stored list
        self.h.clock.advance(1000)
        self.h.sync()
        self.assertIn("notif:4243", keys(self.h.snapshot()["inbox"]))


# ------------------------------------------------------------------ 3

class RefreshRespectsCadence(Base):
    def forced(self):
        return {n for n, s in self.h.engine.src.items() if s.forced}

    def test_panel_open_refresh_only_polls_notifications_and_prs_when_stale(self):
        self.first_sync()
        self.h.clock.advance(10)
        self.assertEqual(self.h.engine.cmd_refresh(False), {"queued": False})
        self.assertEqual(self.forced(), set())
        self.h.clock.advance(25)  # 35 s: PRs may refresh; notifications wait for X-Poll-Interval (60)
        self.h.engine.cmd_refresh(False)
        self.assertEqual(self.forced(), {"prs"})
        self.h.clock.advance(30)
        self.h.engine.cmd_refresh(False)
        self.assertEqual(self.forced(), {"prs", "notifications"})
        n_ci = len(calls_to(self.h, "/actions/runs"))
        n_gql = len(calls_to(self.h, "/graphql"))
        self.h.engine.tick()
        self.assertEqual(len(calls_to(self.h, "/actions/runs")), n_ci, "no CI re-poll on panel open")
        self.assertEqual(len(calls_to(self.h, "/graphql")), n_gql + 1, "only the PR query")

    def test_refresh_never_skips_error_backoff(self):
        self.first_sync()
        self.h.set_routes([{"method": "GET", "path": "", "responses": [{"status": 502, "headers": {}, "text": "x"}]},
                           {"method": "POST", "path": "", "responses": [{"status": 502, "headers": {}, "text": "x"}]}])
        self.h.clock.advance(3600)
        self.h.sync()
        st = self.h.engine.src["notifications"]
        self.assertEqual(st.failures, 1)
        for force in (False, True):
            self.h.engine.cmd_refresh(force)
            self.assertNotIn("notifications", self.forced())
            self.assertEqual(st.failures, 1, "force must not reset the backoff")
        self.h.clock.advance(st.backoff_until - self.h.clock() + 1)
        self.assertLessEqual(self.h.engine.due("notifications"), self.h.clock(), "due again once backoff ends")

    def test_force_refresh_runs_everything(self):
        self.first_sync()
        self.h.clock.advance(1)
        self.assertEqual(self.h.engine.cmd_refresh(True), {"queued": True})
        self.assertEqual(self.forced(), set(engine_mod.SOURCE_ORDER))


# ------------------------------------------------------------------ 4

class CiTiers(Base):
    def setUp(self):
        super().setUp()
        repos = [("pl0xuee/hot", support.NOW - 3600), ("pl0xuee/warm", support.NOW - 5 * 86400),
                 ("pl0xuee/cold", support.NOW - 90 * 86400)]

        def mutate(d):
            d["repos"]["data"]["viewer"]["repositories"]["nodes"] = [
                {"nameWithOwner": n, "stargazerCount": 0, "forkCount": 0, "isPrivate": False, "isArchived": False,
                 "isFork": False, "pushedAt": iso(t), "defaultBranchRef": {"name": "main"},
                 "issues": {"totalCount": 0}, "pullRequests": {"totalCount": 0}} for n, t in repos]
            d["runs"] = {n: {"total_count": 0, "workflow_runs": []} for n, _ in repos}
        self.h.set_data(mutate)

    def polled(self):
        out = {c["url"].split("/repos/")[1].split("/actions")[0] for c in calls_to(self.h, "/actions/runs")}
        self.h.transport.calls.clear()
        return out

    def ci_tick(self, seconds):
        self.h.clock.advance(seconds)
        self.h.engine.src["ci"].forced = True
        self.h.engine.tick()

    def test_warm_repos_poll_every_15_minutes(self):
        self.h.sync()
        self.assertEqual(self.polled(), {"pl0xuee/hot", "pl0xuee/warm"})
        self.ci_tick(200)
        self.assertEqual(self.polled(), {"pl0xuee/hot"})
        self.ci_tick(200)
        self.assertEqual(self.polled(), {"pl0xuee/hot"})
        self.ci_tick(600)  # 1000 s since the warm repo's last poll
        self.assertEqual(self.polled(), {"pl0xuee/hot", "pl0xuee/warm"})

    def test_running_warm_repo_stays_on_normal_cadence(self):
        self.h.set_data(lambda d: d["runs"]["pl0xuee/warm"].update(workflow_runs=[
            run(8100, status="in_progress", head_repo="pl0xuee/warm", updated=iso(support.NOW - 30))]))
        self.h.sync()
        self.polled()
        self.ci_tick(200)
        self.assertEqual(self.polled(), {"pl0xuee/hot", "pl0xuee/warm"})


# ------------------------------------------------------------------ 5

class WorkerSurvives(unittest.TestCase):
    def test_exception_in_next_wake_in_does_not_kill_the_worker(self):
        stop = threading.Event()
        calls = {"n": 0}

        class Eng:
            wake = threading.Event()

            def tick(self):
                calls["n"] += 1
                if calls["n"] >= 3:
                    stop.set()

            def next_wake_in(self):
                raise RuntimeError("boom")

        stub = types.SimpleNamespace(lockout="x", stop=stop, engine=Eng(), log=logging.getLogger("pingarchy"))
        old = daemon_mod.WORKER_ERROR_SLEEP
        daemon_mod.WORKER_ERROR_SLEEP = 0.01
        try:
            t = threading.Thread(target=daemon_mod.Daemon.worker, args=(stub,))
            t.start()
            t.join(5)
        finally:
            daemon_mod.WORKER_ERROR_SLEEP = old
        self.assertFalse(t.is_alive())
        self.assertEqual(calls["n"], 3)

    def test_threading_excepthook_logs_scrubbed(self):
        logsetup.register_secret(support.TOKEN)
        log = logging.getLogger("pingarchy.test-hook")
        log.propagate = False
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        handler.addFilter(logsetup.ScrubFilter())
        log.addHandler(handler)
        old = threading.excepthook
        try:
            daemon_mod.install_excepthook(log)

            def bad():
                raise ValueError("leak " + support.TOKEN)
            t = threading.Thread(target=bad, name="bad-thread")
            t.start()
            t.join()
        finally:
            threading.excepthook = old
            log.removeHandler(handler)
        out = buf.getvalue()
        self.assertIn("bad-thread", out)
        self.assertIn("ValueError", out)
        self.assertNotIn(support.TOKEN, out)


# ------------------------------------------------------------------ 7

class RejectedTokenRetry(unittest.TestCase):
    def test_rejected_token_is_retried_after_backoff(self):
        clock = Clock()
        auth = Auth(providers=[("env", support.token_provider)], clock=clock)
        self.assertTrue(auth.load())
        auth.mark_rejected()
        self.assertFalse(auth.load())
        self.assertEqual(auth.state, "signed_out")
        clock.advance(REJECT_RETRY_S - 1)
        self.assertFalse(auth.load())
        clock.advance(2)
        self.assertTrue(auth.load())
        self.assertEqual(auth.state, "checking")

    def test_engine_recovers_after_transient_401_without_renotifying(self):
        h = Harness()
        try:
            h.sync()
            good = routes_from(h.data)
            bad = {"status": 401, "headers": {}, "json": {"message": "Bad credentials"}}
            h.set_routes([{"method": "GET", "path": "", "responses": [bad]},
                          {"method": "POST", "path": "", "responses": [bad]}])
            h.clock.advance(120)
            h.sync()
            self.assertEqual(h.snapshot()["auth"]["state"], "signed_out")
            self.assertEqual([p["items"][0]["detail"] for p in h.take()], ["signed_out"])
            n = len(h.transport.calls)
            h.clock.advance(120)
            h.engine.tick()
            self.assertEqual(len(h.transport.calls), n, "no retry with the refused token yet")
            # still refused after the backoff: one more try, no second system notify
            h.clock.advance(REJECT_RETRY_S)
            h.engine.tick()
            self.assertGreater(len(h.transport.calls), n)
            self.assertEqual(h.take(), [])
            # GitHub accepts it again
            h.set_routes(good)
            h.clock.advance(REJECT_RETRY_S + 1)
            h.engine.tick()
            self.assertEqual(h.snapshot()["auth"]["state"], "ok")
        finally:
            h.close()


# ------------------------------------------------------------------ 8

class EnrichFailureIsPerItem(Base):
    def test_server_error_on_enrich_keeps_item_and_source_ok(self):
        self.first_sync()
        self.h.data["notifications"].insert(0, thread(9900, reason="author", repo="pl0xuee/kvistcode",
                                                      stype="PullRequest", number=77, opened=True,
                                                      updated=iso(support.NOW + 30)))
        self.h.set_routes([{"method": "GET", "path": "/repos/pl0xuee/kvistcode/pulls/77", "responses": [
            {"status": 502, "headers": API_HEADERS, "json": {}}]}] + routes_from(self.h.data))
        self.h.clock.advance(120)
        self.h.sync()
        self.assertEqual(self.h.engine.src["notifications"].status, "ok")
        items = {i["key"]: i for i in self.h.snapshot()["inbox"]}
        self.assertEqual(items["notif:9900"]["kind"], "pr_opened")
        self.assertEqual(items["notif:9900"]["actor"], "")
        self.assertNotIn("9900", self.h.engine.thread_actors, "transient failure is retried later")


# ------------------------------------------------------------------ 9

def follower_routes(logins, per_page=100):
    pages = [logins[i:i + per_page] for i in range(0, len(logins), per_page)] or [[]]
    routes = []
    for n, page in enumerate(pages, start=1):
        extra = {"ETag": f'"f{n}-{len(logins)}-{hash(tuple(page)) & 0xffff:x}"'}
        if n < len(pages):
            extra["Link"] = f'<https://api.github.com/user/followers?per_page=100&page={n + 1}>; rel="next"'
        path = "/user/followers?per_page=100" + (f"&page={n}" if n > 1 else "")
        routes.append({"method": "GET", "path": path, "exact": True,
                       "responses": [ok([{"login": x} for x in page], extra)]})
    return routes


class FollowersFullSet(Base):
    def set_followers(self, logins, total=None):
        total = len(logins) if total is None else total

        def mutate(d):
            d["repos"]["data"]["viewer"]["followers"]["totalCount"] = total
        self.h.set_data(mutate)
        self.h.set_routes(follower_routes(logins) + routes_from(self.h.data))

    def follower_events(self):
        acts = [i for i in self.h.snapshot()["activity"] if i["kind"] == "follower"]
        return sorted(i["actor"] for i in acts)

    def test_shrinking_count_creates_no_false_new_followers(self):
        people = [f"user{i:03d}" for i in range(250)]
        self.set_followers(people)
        self.h.sync()
        self.assertEqual(self.follower_events(), [])
        # two people from the first page unfollow: everyone shifts by two
        self.set_followers(people[2:])
        self.h.clock.advance(3600)
        self.h.sync()
        self.assertEqual(self.follower_events(), [])
        # a real new follower lands on the last page
        self.set_followers(people[2:] + ["newbie"])
        self.h.clock.advance(3600)
        self.h.sync()
        self.assertEqual(self.follower_events(), ["newbie"])

    def test_above_cap_skips_fetch_and_events(self):
        self.set_followers(["alice"], total=followers_mod.FOLLOWER_CAP + 1)
        self.h.sync()  # repos runs before followers, so the count is known
        self.assertEqual(calls_to(self.h, "/user/followers"), [])
        self.assertEqual(self.follower_events(), [])

    def test_legacy_partial_set_rebaselines_silently(self):
        people = [f"user{i:03d}" for i in range(250)]
        self.h.store.baseline_mark("followers", 1)
        self.h.store.followers_add(people[:100] + people[200:], 1)  # old first+last page storage
        self.set_followers(people)
        self.h.sync()
        self.assertEqual(self.follower_events(), [])
        self.assertEqual(len(self.h.store.followers_all()), 250)


# ------------------------------------------------------------------ 10

class CleanErrorsAndScopes(unittest.TestCase):
    def test_reply_err_message_is_clean_text(self):
        r = reply_err("1", "github_error", "bad\x1b[31m‮title\nnext " + "x" * 400)
        msg = r["error"]["message"]
        self.assertNotIn("\x1b", msg)
        self.assertNotIn("‮", msg)
        self.assertNotIn("\n", msg)
        self.assertLessEqual(len(msg), sanitize.ERROR_MAX)

    def test_scopes_are_clean_text(self):
        auth = Auth(providers=[])
        auth.set_scopes("repo, ‮evil\x07, , workflow\n")
        self.assertEqual(auth.scopes, ["evil", "repo", "workflow"])


# ------------------------------------------------------------------ 11

class SanitizeFormatChars(unittest.TestCase):
    def test_cf_and_cc_stripped(self):
        for ch in ("؜", "᠎", "­", "\U000e0001", "\U000e0041", "\U000e007f", "⁦",
                   "‍", "﻿", "\x85", "\x9b"):
            self.assertEqual(sanitize.clean_text(f"a{ch}b"), "ab" if ch != "\x85" else "a b", ascii(ch))

    def test_printable_text_untouched(self):
        for s in ("Ünïcödé 日本語 🚀 emoji", "tab-free plain", "<b>markup</b>"):
            self.assertEqual(sanitize.clean_text(s), s)

    def test_url_check_uses_same_rules(self):
        self.assertFalse(sanitize.is_github_url("https://github.com/a/b­"))
        self.assertTrue(sanitize.is_github_url("https://github.com/a/b"))


# ------------------------------------------------------------------ 12

class CiRecoveryFromNotifications(Base):
    def ci_thread(self, tid, verb, updated):
        return {"id": str(tid), "unread": True, "reason": "ci_activity", "updated_at": iso(updated),
                "subject": {"title": f"Build workflow run {verb} for main branch", "url": None,
                            "latest_comment_url": None, "type": "CheckSuite"},
                "repository": {"full_name": "acme/tooling", "owner": {"login": "acme"}}}

    def test_success_thread_recovers_failure_on_same_workflow_branch(self):
        self.first_sync()
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9601, "failed", support.NOW - 600)))
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual([p["items"][0]["kind"] for p in self.h.take()], ["ci_failed_default"])
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9602, "succeeded", support.NOW + 100)))
        self.h.clock.advance(120)
        self.h.sync()
        self.assertEqual([p["items"][0]["kind"] for p in self.h.take()], ["ci_recovered"])

    def test_flap_cancelled_by_success_thread(self):
        self.first_sync()
        self.h.clock.advance(60)
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9611, "failed", self.h.clock() - 10)))
        self.h.sync()
        self.assertEqual(len(self.h.engine.pending), 1)
        self.h.clock.advance(60)
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9612, "succeeded", self.h.clock() - 5)))
        self.h.sync()
        self.h.clock.advance(300)
        self.h.sync()
        self.assertEqual(self.h.engine.pending, {})
        self.assertEqual(self.h.take(), [])


# ------------------------------------------------------------------ 13

class EmitterBytes(unittest.TestCase):
    def test_non_utf8_locale_stream_gets_utf8_bytes(self):
        raw = io.BytesIO()
        text = io.TextIOWrapper(raw, encoding="ascii")
        em = Emitter(text)
        self.assertTrue(em.send({"type": "log", "data": {"message": "Ünïcödé 🚀"}}))
        line = raw.getvalue().decode("utf-8")
        self.assertEqual(json.loads(line)["data"]["message"], "Ünïcödé 🚀")
        self.assertTrue(line.endswith("\n"))
        text.detach()


# ------------------------------------------------------------------ 14

class WallClockJump(unittest.TestCase):
    def test_backward_wall_clock_step_does_not_stall_polling(self):
        mono = Clock(1000.0)
        h = Harness(mono=mono)
        try:
            h.sync()
            st = h.engine.src["notifications"]
            h.clock.advance(10)
            mono.advance(10)
            h.engine.tick()
            h.clock.advance(-3600)  # NTP/manual step back one hour
            mono.advance(5)
            h.engine.tick()
            self.assertLess(st.last_run, h.clock())
            self.assertLessEqual(h.engine.due("notifications") - h.clock(), 60)
            mono.advance(50)
            h.clock.advance(50)
            n = len(calls_to(h, "/notifications"))
            h.engine.tick()
            self.assertGreater(len(calls_to(h, "/notifications")), n)
        finally:
            h.close()

    def test_suspend_resume_is_not_a_jump(self):
        mono = Clock(1000.0)
        h = Harness(mono=mono)
        try:
            h.sync()
            last = h.engine.src["notifications"].last_run
            h.clock.advance(7200)  # wall moved, monotonic did not (suspended)
            h.engine.tick()
            self.assertGreater(h.engine.src["notifications"].last_run, last)
        finally:
            h.close()


# ------------------------------------------------------------------ product: stale CI branches

class StaleCiBranches(Base):
    DAY = 86400

    def set_runs(self, runs):
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(workflow_runs=runs))

    def ci_keys(self):
        return keys(self.h.snapshot()["ci"])

    def test_only_pr_heads_and_own_recent_failures_count(self):
        self.first_sync()  # repos known, so the PR-rollup path skips this polled repo
        now = support.NOW

        def with_pr(d):
            d["prs"]["data"]["mine"]["nodes"].append({
                "__typename": "PullRequest", "number": 9, "title": "Feature y", "updatedAt": iso(now - 100),
                "url": "https://github.com/pl0xuee/kvistcode/pull/9", "isDraft": False, "reviewDecision": "",
                "mergeable": "MERGEABLE", "headRefName": "feature/y",
                "headRepository": {"nameWithOwner": "pl0xuee/kvistcode"},
                "author": {"__typename": "User", "login": "pl0xuee"},
                "repository": {"nameWithOwner": "pl0xuee/kvistcode"},
                "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]}})
        self.h.set_data(with_pr)
        stale = run(8201, branch="archive/old", updated=iso(now - 9 * self.DAY), workflow_id=21)
        release = run(8202, branch="v1.0.0", updated=iso(now - 20 * self.DAY), workflow_id=22, name="Release")
        other = run(8203, branch="their-branch", actor="mira-dev", updated=iso(now - 600), workflow_id=23)
        pr_head = run(8204, branch="feature/y", updated=iso(now - 5 * self.DAY), workflow_id=24)
        listed = run(8205, branch="listed", actor="mira-dev", updated=iso(now - 5 * self.DAY), workflow_id=25)
        listed["pull_requests"] = [{"number": 12, "head": {"ref": "listed"}}]
        mine_recent = run(8206, branch="spike", updated=iso(now - 3600), workflow_id=26)
        main_ok = run(8200, "success", branch="main", updated=iso(now - 7200))
        self.set_runs([main_ok, stale, release, other, pr_head, listed, mine_recent])
        self.h.sync()
        self.assertEqual(sorted(self.ci_keys()), ["run:8204", "run:8205", "run:8206"])
        snap = self.h.snapshot()
        self.assertEqual(snap["counts"]["ci"], 3)
        self.assertEqual(snap["repos"][0]["ci"], "passing", "stale branches do not make the repo failing")
        # the user's own non-PR failure ages out after 48 h, even before the next poll
        self.h.clock.advance(48 * 3600)
        self.assertEqual(sorted(self.ci_keys()), ["run:8204", "run:8205"])

    def test_existing_stale_items_disappear_on_next_poll(self):
        self.first_sync()
        stale = run(8301, branch="backup/2025", updated=iso(support.NOW - 30 * self.DAY))
        # what an older backend would have put in the CI list
        item = engine_mod.make_item("ci_failed_pr", "run:8301", repo="pl0xuee/kvistcode", title="x",
                                    url="https://github.com/pl0xuee/kvistcode/actions/runs/8301",
                                    updated=support.NOW * 1000 - 30 * self.DAY * 1000, run_id=8301)
        self.h.engine.ci_recs["pl0xuee/kvistcode"] = {"run:8301": engine_mod._rec(item, attempt=1, wfb="w")}
        self.assertIn("run:8301", self.ci_keys())
        self.set_runs([stale])
        self.h.clock.advance(300)
        self.h.sync()
        self.assertNotIn("run:8301", self.ci_keys())
        self.assertEqual(self.h.take(), [])

    def test_old_ci_activity_failure_on_branch_is_dropped(self):
        self.first_sync()
        self.h.set_data(lambda d: d["notifications"].insert(0, {
            "id": "9650", "unread": True, "reason": "ci_activity", "updated_at": iso(support.NOW - 5 * self.DAY),
            "subject": {"title": "CI workflow run failed for archive/x branch", "url": None,
                        "latest_comment_url": None, "type": "CheckSuite"},
            "repository": {"full_name": "acme/tooling", "owner": {"login": "acme"}}}))
        self.h.sync()
        self.assertNotIn("notif:9650", self.ci_keys())


# ------------------------------------------------------------------ restart keeps CI/PR state

class RestartRestoresState(Base):
    def test_first_snapshot_after_restart_matches_before(self):
        self.first_sync()
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(8401, updated=iso(support.NOW - 3600), number=50)]))
        self.h.clock.advance(60)
        self.h.sync()
        self.h.engine.cmd_dismiss("notif:9000000002")  # hidden filtering still applies after restart
        before = self.h.snapshot()
        self.assertEqual(before["repos"][0]["ci"], "failing")
        self.assertIn("run:8401", keys(before["ci"]))
        self.assertIn("pr:acme/widgets#5:changes_requested", keys(before["inbox"]))
        n = len(self.h.transport.calls)
        self.h.restart()
        after = self.h.snapshot()  # before any poll
        self.assertEqual(len(self.h.transport.calls), n)
        self.assertEqual(after["ci"], before["ci"])
        self.assertEqual([(r["name"], r["ci"]) for r in after["repos"]],
                         [(r["name"], r["ci"]) for r in before["repos"]])
        pr_items = lambda snap: [i for i in snap["inbox"] if i["key"].startswith("pr:")]  # noqa: E731
        self.assertEqual(pr_items(after), pr_items(before))
        self.assertEqual(after["counts"]["ci"], before["counts"]["ci"])
        # the next poll replaces the restored state
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(8402, "success", updated=iso(self.h.clock()), number=51)]))
        self.h.clock.advance(60)
        self.h.sync()
        snap = self.h.snapshot()
        self.assertNotIn("run:8401", keys(snap["ci"]))
        self.assertEqual(snap["repos"][0]["ci"], "passing")


# ================================================================== review 2

class OfflineProbeDoesNotSpin(Base):
    def go_offline(self):
        self.first_sync()
        self.h.set_routes([{"method": "GET", "path": "", "responses": [{"error": "offline"}]},
                           {"method": "POST", "path": "", "responses": [{"error": "offline"}]}])
        self.h.clock.advance(100)
        self.h.engine.tick()
        self.assertTrue(self.h.engine.offline)

    def test_non_offline_transport_error_backs_off(self):
        self.go_offline()
        self.h.set_routes([{"method": "GET", "path": "", "responses": [{"error": "tls"}]},
                           {"method": "POST", "path": "", "responses": [{"error": "tls"}]}])
        n0, t0 = len(self.h.transport.calls), self.h.clock()
        for _ in range(50):
            w = self.h.engine.next_wake_in()
            self.h.clock.advance(w)
            self.h.engine.tick()
        elapsed = self.h.clock() - t0
        reqs = len(self.h.transport.calls) - n0
        self.assertLess(reqs / elapsed, 0.2, f"{reqs} requests in {elapsed:.0f}s")

    def test_http_5xx_means_online_with_error_backoff(self):
        self.go_offline()
        err = {"status": 503, "headers": API_HEADERS, "json": {"message": "unavailable"}}
        self.h.set_routes([{"method": "GET", "path": "", "responses": [err]},
                           {"method": "POST", "path": "", "responses": [err]}])
        self.h.clock.advance(engine_mod.OFFLINE_RETRY + 1)
        self.h.engine.tick()
        self.assertFalse(self.h.engine.offline)
        st = self.h.engine.src["notifications"]
        self.assertEqual(st.failures, 1)
        self.assertGreater(self.h.engine.next_wake_in(), 1.0)


class CiRecoveryNeedsNewerSuccess(Base):
    ci_thread = CiRecoveryFromNotifications.ci_thread

    def kinds(self):
        return [p["items"][0]["kind"] for p in self.h.take()]

    def test_old_unread_success_does_not_recover_newer_failure(self):
        self.first_sync()
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9700, "succeeded", support.NOW - 3000)))
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual(self.kinds(), [])
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9701, "failed", self.h.clock() - 300)))
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual(self.kinds(), ["ci_failed_default"])
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual(self.kinds(), [])
        # survives a restart; a genuinely newer success still recovers
        self.h.restart()
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual(self.kinds(), [])
        self.h.set_data(lambda d: d["notifications"].insert(0, self.ci_thread(9702, "succeeded", self.h.clock())))
        self.h.clock.advance(60)
        self.h.sync()
        self.assertEqual(self.kinds(), ["ci_recovered"])

    def test_actions_success_must_be_newer_than_failure(self):
        self.first_sync()
        self.h.engine.ci_emitted["x"] = 5000
        self.assertFalse(self.h.engine._recovers("x", 5000))
        self.assertFalse(self.h.engine._recovers("x", 4000))
        self.assertTrue(self.h.engine._recovers("x", 5001))
        self.assertFalse(self.h.engine._recovers("y", 9999))


class ClockStepShiftsPending(unittest.TestCase):
    def test_pending_ci_failure_released_on_time_after_step_back(self):
        mono = Clock(1000.0)
        h = Harness(mono=mono)
        try:
            h.sync()
            h.take()
            h.clock.advance(60)
            mono.advance(60)
            h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
                workflow_runs=[run(5555, updated=iso(h.clock() - 5))]))
            h.sync()
            self.assertEqual(len(h.engine.pending), 1)
            h.store.kv_set("star_digest_at", int(h.clock() * 1000))
            before = h.store.kv_get("star_digest_at")
            h.clock.advance(-3600)
            mono.advance(5)
            h.engine.tick()
            self.assertEqual(h.store.kv_get("star_digest_at"), before - 3605 * 1000)
            waited, out = 0.0, []
            while waited < 600 and not out:
                w = h.engine.next_wake_in()
                h.clock.advance(w)
                mono.advance(w)
                waited += w
                h.engine.tick()
                out = h.take()
            self.assertEqual([p["items"][0]["kind"] for p in out], ["ci_failed_default"])
            self.assertLess(waited, engine_mod.FLAP_SEC + 10)
        finally:
            h.close()


class Followers304WithoutLink(FollowersFullSet):
    def test_304_pages_keep_pagination_and_full_set(self):
        self.h.transport.drop_on_304 = {"link"}
        people = [f"user{i:03d}" for i in range(130)]
        self.set_followers(people)
        self.h.sync()
        self.assertEqual(len(self.h.store.followers_all()), 130)
        self.h.clock.advance(3600)
        self.h.sync()  # every page answers 304, without Link
        self.assertEqual(len(self.h.store.followers_all()), 130)
        self.assertEqual(self.follower_events(), [])
        self.set_followers(["newbie"] + people)
        self.h.clock.advance(3600)
        self.h.sync()
        self.assertEqual(self.follower_events(), ["newbie"])
        self.assertEqual(len(self.h.store.followers_all()), 131)

    def test_unknown_next_link_on_304_refetches_page(self):
        people = [f"user{i:03d}" for i in range(130)]
        self.set_followers(people)
        self.h.sync()
        self.h.transport.drop_on_304 = {"link"}
        self.h.store.kv_set(followers_mod.KV_LINKS, {})  # e.g. state from an older version
        self.h.clock.advance(3600)
        self.h.sync()
        self.assertEqual(len(self.h.store.followers_all()), 130)
        self.assertEqual(self.follower_events(), [])

    def test_shrunken_set_with_304_pages_is_refetched_unconditionally(self):
        people = [f"user{i:03d}" for i in range(130)]
        self.set_followers(people)
        self.h.sync()
        self.h.transport.drop_on_304 = {"link"}
        # a wrong stored link makes the 304 walk stop after page 1
        self.h.store.kv_set(followers_mod.KV_LINKS, {followers_mod.URL: ""})
        self.h.clock.advance(3600)
        self.h.sync()
        self.assertEqual(len(self.h.store.followers_all()), 130)
        self.assertEqual(self.follower_events(), [])


class AuthChainSkipsRefusedToken(unittest.TestCase):
    def test_rejected_first_provider_falls_through_to_next(self):
        clock = Clock(0.0)
        auth = Auth(providers=[("gh", lambda: "ghp_REVOKEDtoken000000000"),
                               ("env", lambda: "ghp_GOODenvtoken111111111")], clock=clock)
        self.assertTrue(auth.load())
        self.assertEqual(auth.source, "gh")
        auth.mark_rejected()
        clock.advance(5)
        self.assertTrue(auth.load())
        self.assertEqual((auth.source, auth.token()), ("env", "ghp_GOODenvtoken111111111"))
        # both refused: signed out, and neither is retried before the backoff
        auth.mark_rejected()
        clock.advance(5)
        self.assertFalse(auth.load())
        self.assertEqual(auth.state, "signed_out")
        clock.advance(REJECT_RETRY_S)
        self.assertTrue(auth.load())


class RateLimitBlockFloor(unittest.TestCase):
    def client(self, routes):
        from backend.httpclient import GitHubClient
        from backend.store import Store
        store = Store(":memory:")
        store.migrate()
        self.addCleanup(store.close)
        auth = Auth(providers=[("env", support.token_provider)])
        auth.load()
        clock = Clock()
        return GitHubClient(support.FakeTransport(routes), auth, store, clock=clock), clock

    def assert_floor(self, headers, method="GET", path="/user", body=None):
        from backend.httpclient import RateLimited
        resp = {"status": 403, "headers": headers, "json": body or {"message": "rate limit"}}
        if body is not None:
            resp["status"] = 200
        c, clock = self.client([{"method": method, "path": path, "responses": [resp]}])
        with self.assertRaises(RateLimited) as cm:
            if method == "POST":
                c.graphql("query { viewer { login } }")
            else:
                c.get("/user")
        self.assertGreaterEqual(cm.exception.until, clock() + 60)
        self.assertGreaterEqual(c.blocked(), clock() + 60)

    def test_retry_after_zero(self):
        self.assert_floor({"Retry-After": "0"})

    def test_stale_primary_reset(self):
        self.assert_floor({"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "5000",
                           "X-RateLimit-Reset": str(int(support.NOW) - 600)})

    def test_stale_graphql_reset(self):
        self.assert_floor({"X-RateLimit-Reset": str(int(support.NOW) - 600)}, method="POST", path="/graphql",
                          body={"errors": [{"type": "RATE_LIMITED", "message": "limited"}]})


class CrossThreadCiDicts(Base):
    def test_action_threads_writing_ci_dicts_never_break_the_worker(self):
        self.first_sync()
        eng = self.h.engine
        stop = threading.Event()
        errors = []

        def writer():
            i = 0
            while not stop.is_set():
                i += 1
                with eng.lock:
                    eng.ci_fast_due[f"pl0xuee/x{i % 500}"] = 1e12
                    eng.ci_last_poll[f"pl0xuee/x{i % 500}"] = 0.0
                    if i % 7 == 0:
                        eng.ci_fast_due.pop(f"pl0xuee/x{(i - 3) % 500}", None)
                eng._poll_repo_soon("pl0xuee/kvistcode")

        old_switch = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)  # make a racy iteration likely to be interrupted
        self.addCleanup(sys.setswitchinterval, old_switch)
        t = threading.Thread(target=writer)
        t.start()
        try:
            for _ in range(300):
                try:
                    eng._clock_ref = (eng.clock() + 100, eng.mono())  # force a "step back" each time
                    eng._check_clock()
                    eng.next_wake_in()
                except RuntimeError as e:  # dictionary changed size during iteration
                    errors.append(e)
        finally:
            stop.set()
            t.join()
        self.assertEqual(errors, [])


class RunningOnlyNewestAndFresh(unittest.TestCase):
    NOW_MS = int(support.NOW * 1000)

    def runs(self, *raw):
        from backend.sources import actions
        return [actions._run(r) for r in raw]

    def analyse(self, *raw):
        from backend.sources import actions
        return actions.analyse("pl0xuee/kvistcode", self.runs(*raw), "main", now_ms=self.NOW_MS)

    def test_superseded_queued_run_is_not_running(self):
        info = self.analyse(run(2, "success", number=2, updated=iso(support.NOW - 60)),
                            run(1, status="queued", number=1, updated=iso(support.NOW - 600)))
        self.assertFalse(info["running"])
        self.assertEqual(info["status"], "passing")

    def test_ancient_waiting_run_is_not_running(self):
        info = self.analyse(run(1, status="waiting", updated=iso(support.NOW - 3 * 86400)))
        self.assertFalse(info["running"])

    def test_fresh_queued_and_old_in_progress_are_running(self):
        self.assertTrue(self.analyse(run(1, status="queued", updated=iso(support.NOW - 60)))["running"])
        self.assertTrue(self.analyse(run(1, status="in_progress", updated=iso(support.NOW - 3 * 86400)))["running"])


class SeenFailureGetsNoPending(Base):
    def test_bumped_updated_at_does_not_hold_or_fast_poll_an_emitted_failure(self):
        self.first_sync()
        self.h.clock.advance(60)
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(7001, updated=iso(self.h.clock() - 5))]))
        self.h.sync()
        self.h.clock.advance(engine_mod.FLAP_SEC + 5)
        self.h.sync()
        self.assertEqual([p["items"][0]["kind"] for p in self.h.take()], ["ci_failed_default"])
        # GitHub bumps the run's updated_at (same id, attempt, conclusion):
        # already notified, so no new flap hold and no fast polling for it
        self.h.set_data(lambda d: d["runs"]["pl0xuee/kvistcode"].update(
            workflow_runs=[run(7001, updated=iso(self.h.clock() - 5))]))
        self.h.clock.advance(5)
        self.h.sync()
        self.assertEqual(self.h.engine.pending, {})
        self.assertNotIn("pl0xuee/kvistcode", self.h.engine.ci_fast_due)
        self.assertEqual(self.h.take(), [])
        self.assertIn("run:7001", keys(self.h.snapshot()["ci"]))


class EmitterAndSnapshotterRobust(unittest.TestCase):
    def test_lone_surrogate_does_not_raise(self):
        for stream in (io.BytesIO(), io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            em = Emitter(stream)
            self.assertTrue(em.send({"type": "log", "data": {"message": "bad \udc80 text"}}))
            self.assertFalse(em.broken)

    def test_snapshotter_survives_emitter_exception(self):
        stop = threading.Event()
        sent = []

        class Eng:
            def snapshot(self):
                return {"n": len(sent)}

        class Em:
            def send(self, obj):
                sent.append(obj)
                if len(sent) == 1:
                    raise RuntimeError("boom")
                return True

        s = daemon_mod.Snapshotter(Eng(), Em(), stop)
        s.start()
        try:
            s.request(force=True)
            for _ in range(100):
                if sent:
                    break
                threading.Event().wait(0.02)
            s.request(force=True)
            for _ in range(100):
                if len(sent) >= 2:
                    break
                threading.Event().wait(0.02)
            self.assertTrue(s.is_alive())
            self.assertGreaterEqual(len(sent), 2)
        finally:
            stop.set()
            s.join(3)


# ------------------------------------------------------------------ update check

class UpdateCheck(Base):
    def release_route(self, tag, **extra):
        body = {"tag_name": tag, "html_url": "https://github.com/pl0xuee/pingarchy/releases/tag/" + tag,
                "draft": False, "prerelease": False, **extra}
        return {"method": "GET", "path": "/repos/pl0xuee/pingarchy/releases/latest", "responses": [ok(body)]}

    def with_release(self, route):
        self.h.data["extra_routes"] = [route]
        self.h.set_data()
        self.h.sync()

    def test_no_release_means_no_update(self):
        self.h.sync()
        self.assertIsNone(self.h.snapshot()["update"])

    def test_newer_release_is_offered_and_survives_restart(self):
        self.with_release(self.release_route("v9.0.0"))
        upd = self.h.snapshot()["update"]
        self.assertEqual(upd["version"], "9.0.0")
        self.assertTrue(upd["url"].startswith("https://github.com/pl0xuee/pingarchy/"))
        self.h.restart()
        self.assertEqual(self.h.snapshot()["update"]["version"], "9.0.0")

    def test_same_older_prerelease_or_junk_is_ignored(self):
        for route in (self.release_route("v" + VERSION), self.release_route("v0.0.1"),
                      self.release_route("v9.0.0", prerelease=True), self.release_route("latest"),
                      self.release_route("v9.0.0", html_url="https://evil.example/x")):
            self.with_release(route)
            self.assertIsNone(self.h.snapshot()["update"], route)

    def test_parse_version(self):
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("0.10.0"), (0, 10, 0))
        for bad in ("1.2", "v1.2.3-beta", "", None, "1.2.3.4"):
            self.assertIsNone(parse_version(bad))


if __name__ == "__main__":
    unittest.main()
