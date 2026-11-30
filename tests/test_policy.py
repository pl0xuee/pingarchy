import time
import unittest
from datetime import datetime, timezone

import support
from backend.config import normalize
from backend.engine import make_item
from backend.policy import Event, Policy
from backend.store import Store


def at(h, m=0, day=30):
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc).timestamp()


def ev(kind="mention", key=None, n=[0], **kw):
    n[0] += 1
    key = key or f"k{n[0]}"
    item = make_item(kind, key, repo="acme/widgets", number=n[0], title=f"t{n[0]}",
                     url="https://github.com/acme/widgets", updated=n[0])
    return Event(kind, item, [key], **kw)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.store.migrate()
        self.clock = support.Clock(at(12))
        self.p = Policy(self.store, self.clock, time.gmtime)
        self.cfg = normalize({})

    def tearDown(self):
        self.store.close()

    def test_single_and_dedupe_forever(self):
        e = ev(key="notif:1:a")
        payloads, out = self.p.process([e], self.cfg)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["mode"], "single")
        self.assertEqual(payloads[0]["total"], 1)
        self.assertEqual(payloads[0]["counts"], {"mention": 1})
        self.assertEqual(out[id(e)], "emitted")
        again = ev(key="notif:1:a")
        payloads, out = self.p.process([again], self.cfg)
        self.assertEqual(payloads, [])
        self.assertEqual(out[id(again)], "duplicate")

    def test_dedupe_survives_new_policy_instance(self):
        self.p.process([ev(key="x:1")], self.cfg)
        p2 = Policy(self.store, self.clock, time.gmtime)
        self.assertEqual(p2.process([ev(key="x:1")], self.cfg)[0], [])

    def test_baseline_records_silently(self):
        e = ev(key="b:1", baseline=True)
        payloads, out = self.p.process([e], self.cfg)
        self.assertEqual((payloads, out[id(e)]), ([], "baseline"))
        self.assertEqual(self.p.process([ev(key="b:1")], self.cfg)[0], [])

    def test_more_than_three_becomes_summary(self):
        events = [ev("review_requested"), ev("mention"), ev("mention"), ev("ci_failed_default")]
        payloads, _ = self.p.process(events, self.cfg)
        self.assertEqual(len(payloads), 1)
        s = payloads[0]
        self.assertEqual(s["mode"], "summary")
        self.assertEqual(s["total"], 4)
        self.assertEqual(s["counts"], {"review_requested": 1, "mention": 2, "ci_failed_default": 1})
        self.assertTrue(s["urgent"])
        self.assertEqual(s["items"][0]["kind"], "ci_failed_default")  # urgent first
        self.assertLessEqual(len(s["items"]), 5)

    def test_exactly_three_are_singles(self):
        payloads, _ = self.p.process([ev(), ev(), ev()], self.cfg)
        self.assertEqual([p["mode"] for p in payloads], ["single"] * 3)

    def test_summary_examples_capped_at_five(self):
        payloads, _ = self.p.process([ev() for _ in range(9)], self.cfg)
        self.assertEqual(payloads[0]["total"], 9)
        self.assertEqual(len(payloads[0]["items"]), 5)

    def test_gap_rolls_into_summary(self):
        payloads, _ = self.p.process([ev(), ev()], self.cfg, gap=True)
        self.assertEqual([p["mode"] for p in payloads], ["summary"])

    def test_levels_and_master_switch(self):
        cfg = normalize({"levels": {"mention": "badge"}})
        e = ev("mention")
        payloads, out = self.p.process([e], cfg)
        self.assertEqual((payloads, out[id(e)]), ([], "dropped"))
        cfg = normalize({"desktopNotifications": False})
        self.assertEqual(self.p.process([ev()], cfg)[0], [])
        # comment defaults to badge
        self.assertEqual(self.p.process([ev("comment")], self.cfg)[0], [])

    def test_snooze_drops(self):
        e = ev()
        payloads, out = self.p.process([e], self.cfg, snoozed_until=self.clock() + 60)
        self.assertEqual((payloads, out[id(e)]), ([], "dropped"))

    def test_quiet_hours_across_midnight_then_away_release(self):
        cfg = normalize({"quietHoursEnabled": True, "quietHoursStart": "22:00", "quietHoursEnd": "08:00"})
        self.clock.t = at(23, 30)
        a, b = ev(), ev("review_requested")
        payloads, out = self.p.process([a, b], cfg)
        self.assertEqual(payloads, [])
        self.assertEqual(out[id(a)], "held")
        self.clock.t = at(3, 0, day=1) + 30 * 86400  # still night, next day
        self.clock.t = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.p.process([ev()], cfg)[0], [])
        self.assertEqual(self.p.housekeeping(cfg), [])  # still quiet
        self.clock.t = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc).timestamp()
        released = self.p.housekeeping(cfg)
        self.assertEqual(len(released), 1)
        self.assertEqual(released[0]["mode"], "away")
        self.assertEqual(released[0]["total"], 3)
        self.assertEqual(self.p.housekeeping(cfg), [])  # only once

    def test_urgent_breaks_through_quiet_hours_when_allowed(self):
        cfg = normalize({"quietHoursEnabled": True, "quietHoursStart": "22:00", "quietHoursEnd": "08:00",
                         "quietHoursAllowUrgent": True})
        self.clock.t = at(23)
        payloads, _ = self.p.process([ev("ci_failed_default"), ev("mention")], cfg)
        self.assertEqual(len(payloads), 1)
        self.assertTrue(payloads[0]["urgent"])
        cfg2 = dict(cfg, quietHoursAllowUrgent=False)
        self.assertEqual(self.p.process([ev("security_alert")], cfg2)[0], [])

    def test_away_release_drops_irrelevant(self):
        cfg = normalize({"quietHoursEnabled": True, "quietHoursStart": "22:00", "quietHoursEnd": "08:00"})
        self.clock.t = at(23)
        self.p.process([ev(key="drop-me"), ev(key="keep-me")], cfg)
        self.clock.t = at(9, day=30) + 86400
        out = self.p.housekeeping(cfg, relevant=lambda it: it["key"] != "drop-me")
        self.assertEqual([i["key"] for i in out[0]["items"]], ["keep-me"])

    def test_soft_alias_dedupes_across_sources_for_24h(self):
        a = ev("review_requested", key="notif:5:x", soft_keys=["review_requested:acme/widgets#42"])
        b = ev("review_requested", key="review:acme/widgets#42:1", soft_keys=["review_requested:acme/widgets#42"])
        self.assertEqual(len(self.p.process([a], self.cfg)[0]), 1)
        self.assertEqual(self.p.process([b], self.cfg)[0], [])
        self.clock.advance(25 * 3600)
        c = ev("review_requested", key="notif:5:y", soft_keys=["review_requested:acme/widgets#42"])
        self.assertEqual(len(self.p.process([c], self.cfg)[0]), 1)

    def test_star_modes(self):
        each = normalize({"starMode": "each"})
        self.assertEqual(len(self.p.process([ev("star")], each)[0]), 1)
        off = normalize({"starMode": "off"})
        self.assertEqual(self.p.process([ev("star"), ev("milestone")], off)[0], [])
        ms = normalize({"starMode": "milestones"})
        payloads, _ = self.p.process([ev("star"), ev("milestone")], ms)
        self.assertEqual([p["items"][0]["kind"] for p in payloads], ["milestone"])
        star_off = normalize({"starMode": "each", "levels": {"star": "off"}})
        self.assertEqual(self.p.process([ev("star")], star_off)[0], [])

    def test_star_digest_timing(self):
        cfg = normalize({"starMode": "digest", "starDigestHours": 24})
        payloads, out = self.p.process([ev("star"), ev("star")], cfg)
        self.assertEqual(payloads, [])
        self.assertEqual(self.p.housekeeping(cfg), [])
        self.clock.advance(23 * 3600)
        self.p.process([ev("star")], cfg)
        self.assertEqual(self.p.housekeeping(cfg), [])
        self.assertAlmostEqual(self.p.next_timer(cfg), 3600, delta=1)
        self.clock.advance(3600)
        out = self.p.housekeeping(cfg)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["mode"], "summary")
        self.assertEqual(out[0]["counts"], {"star": 3})
        # next digest no sooner than 24 h after the last one
        self.p.process([ev("star")], cfg)
        self.clock.advance(12 * 3600)
        self.assertEqual(self.p.housekeeping(cfg), [])
        self.clock.advance(12 * 3600)
        self.assertEqual(self.p.housekeeping(cfg)[0]["total"], 1)

    def test_digest_waits_for_quiet_hours(self):
        cfg = normalize({"starDigestHours": 1, "quietHoursEnabled": True, "quietHoursStart": "11:00",
                         "quietHoursEnd": "14:00"})
        self.p.process([ev("star")], cfg)
        self.clock.advance(3600 + 60)  # 13:01: digest is due but it is quiet time
        self.assertEqual(self.p.housekeeping(cfg), [])
        self.clock.advance(3600)  # 14:01
        self.assertEqual(len(self.p.housekeeping(cfg)), 1)


if __name__ == "__main__":
    unittest.main()
