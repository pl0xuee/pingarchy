import unittest

import support  # noqa: F401
from backend import config, sanitize
from backend.sources import notifications


class SanitizeTests(unittest.TestCase):
    def test_markup_passes_through_as_plain_text(self):
        for title in ("<img src=https://evil.invalid/x>", "<b>bold</b>", "&amp; &lt;", '<a href="javascript:x">'):
            self.assertEqual(sanitize.clean_text(title), title)

    def test_control_chars_and_newlines(self):
        self.assertEqual(sanitize.clean_text("a\nb\r\nc\td"), "a b  c d")
        self.assertEqual(sanitize.clean_text("x\x00\x07\x1b[31my\x7f‮Z​"), "x[31myZ")
        self.assertEqual(sanitize.clean_text(None), "")
        self.assertEqual(sanitize.clean_text({"a": 1}), "")

    def test_caps(self):
        self.assertEqual(len(sanitize.clean_text("x" * 1000)), 300)
        self.assertEqual(len(sanitize.clean_text("x" * 1000, 200)), 200)

    def test_logins(self):
        self.assertEqual(sanitize.clean_login("mira-dev"), "mira-dev")
        self.assertEqual(sanitize.clean_login("dependabot[bot]"), "dependabot[bot]")
        self.assertEqual(sanitize.clean_login("x" * 40), "")
        self.assertEqual(sanitize.clean_login("<script>"), "")
        self.assertEqual(sanitize.bot_login("renovate", "Bot"), "renovate[bot]")

    def test_repo_validation(self):
        self.assertEqual(sanitize.clean_repo("pl0xuee/kvistcode"), "pl0xuee/kvistcode")
        for bad in ("a", "a/b/c", "../x", "a/..", "a b/c", "evil.com/x?y", "a/b#c", ""):
            self.assertEqual(sanitize.clean_repo(bad), "", bad)

    def test_urls_rebuilt_on_github_only(self):
        self.assertEqual(sanitize.issue_url("o/r", 5), "https://github.com/o/r/issues/5")
        self.assertEqual(sanitize.pull_url("o/r", "7"), "https://github.com/o/r/pull/7")
        self.assertEqual(sanitize.run_url("o/r", 99), "https://github.com/o/r/actions/runs/99")
        self.assertEqual(sanitize.discussions_url("o/r"), "https://github.com/o/r/discussions")
        self.assertEqual(sanitize.discussions_url("o/r", 3), "https://github.com/o/r/discussions/3")
        self.assertEqual(sanitize.user_url("dependabot[bot]"), "https://github.com/apps/dependabot")
        self.assertEqual(sanitize.commit_url("o/r", "ABCDEF1"), "https://github.com/o/r/commit/abcdef1")
        self.assertEqual(sanitize.commit_url("o/r", "javascript:x"), "https://github.com/o/r")
        self.assertEqual(sanitize.issue_url("evil.invalid/../../x", 1), "")
        self.assertEqual(sanitize.issue_url("o/r", -1), "")
        self.assertEqual(sanitize.issue_url("o/r", 2**53), "")

    def test_is_github_url(self):
        self.assertTrue(sanitize.is_github_url("https://github.com/o/r/pull/1"))
        for bad in ("http://github.com/o", "https://github.com.evil.invalid/x", "https://evil.invalid/github.com/",
                    "https://user@github.com/x", "https://github.com:8443/x", "javascript:alert(1)",
                    "https://github.com/o r", "https://github.com/x\n"):
            self.assertFalse(sanitize.is_github_url(bad), bad)

    def test_avatar(self):
        good = "https://avatars.githubusercontent.com/u/1?v=4"
        self.assertEqual(sanitize.safe_avatar(good), good)
        for bad in ("https://evil.invalid/a.png", "http://avatars.githubusercontent.com/u/1",
                    "https://avatars.githubusercontent.com.evil.invalid/u", "https://avatars.githubusercontent.com/u/1\"x"):
            self.assertEqual(sanitize.safe_avatar(bad), "", bad)

    def test_numbers_and_dates(self):
        self.assertEqual(sanitize.trailing_number("https://api.github.com/repos/o/r/issues/42"), 42)
        self.assertEqual(sanitize.trailing_number(None), 0)
        self.assertEqual(sanitize.valid_id("123"), 123)
        self.assertEqual(sanitize.valid_id(True), 0)
        self.assertEqual(sanitize.valid_id("12a"), 0)
        self.assertEqual(sanitize.parse_iso_ms("2026-11-30T12:00:00Z"), int(support.NOW * 1000))
        self.assertEqual(sanitize.parse_iso_ms("yesterday"), 0)

    def test_notification_with_foreign_urls_is_rebuilt(self):
        t = support.thread(1, "mention", repo="acme/widgets", number=3)
        t["subject"]["url"] = "https://evil.invalid/repos/acme/widgets/issues/3"
        rec = notifications.classify(notifications._trim(t), lambda r: False, lambda r: None)
        self.assertEqual(rec["item"]["url"], "https://github.com/acme/widgets/issues/3")
        t["repository"]["full_name"] = "evil.invalid/../x"
        self.assertIsNone(notifications.classify(notifications._trim(t), lambda r: False, lambda r: None))

    def test_ci_titles(self):
        self.assertEqual(notifications.parse_ci_title("CI workflow run failed for main branch"),
                         ("failed", "CI", "main"))
        self.assertEqual(notifications.parse_ci_title("iOS TestFlight workflow run succeeded for v1.3.0 branch"),
                         ("success", "iOS TestFlight", "v1.3.0"))
        self.assertEqual(notifications.parse_ci_title("ci workflow run cancelled for archive/wip branch")[0],
                         "cancelled")


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        c = config.normalize({})
        self.assertEqual(c["pollIntervalSec"], 60)
        self.assertEqual(c["starMode"], "digest")
        self.assertEqual(c["levels"]["release"], "off")
        self.assertEqual(c["levels"]["review_requested"], "notify")
        self.assertIn("dependabot[bot]", c["botLogins"])
        self.assertEqual(config.normalize(None), c)
        self.assertIs(c["notificationDetails"], False)
        self.assertIs(config.normalize({"notificationDetails": True})["notificationDetails"], True)
        self.assertEqual(config.normalize([1, 2]), c)

    def test_clamping_and_defaults_for_bad_values(self):
        c = config.normalize({
            "pollIntervalSec": 5, "ciRepoActivityDays": 9999, "starDigestHours": 0,
            "desktopNotifications": "yes", "notificationDetails": "yes", "quietHoursStart": "25:00", "quietHoursEnd": "7:00",
            "starMode": "loud", "levels": {"comment": "notify", "star": "LOUD", "nope": "off"},
            "mutedRepos": ["a/b", "a/b", "A/B", "bad", 5, "../x"], "excludeOrgs": ["ok-org", "bad org"],
            "botLogins": ["x[bot]", "<b>"] + [f"b{i}" for i in range(80)], "unknownKey": 1,
            "pollIntervalSec2": 1,
        })
        self.assertEqual(c["pollIntervalSec"], 60)
        self.assertEqual(c["ciRepoActivityDays"], 365)
        self.assertEqual(c["starDigestHours"], 1)
        self.assertTrue(c["desktopNotifications"])
        self.assertIs(c["notificationDetails"], False)
        self.assertEqual(c["quietHoursStart"], "22:00")
        self.assertEqual(c["quietHoursEnd"], "08:00")
        self.assertEqual(c["starMode"], "digest")
        self.assertEqual(c["levels"]["comment"], "notify")
        self.assertEqual(c["levels"]["star"], "badge")
        self.assertNotIn("nope", c["levels"])
        self.assertEqual(c["mutedRepos"], ["a/b"])
        self.assertEqual(c["excludeOrgs"], ["ok-org"])
        self.assertEqual(len(c["botLogins"]), 50)
        self.assertNotIn("unknownKey", c)
        self.assertEqual(config.normalize({"pollIntervalSec": 99999})["pollIntervalSec"], 3600)
        self.assertEqual(config.normalize({"pollIntervalSec": 120.0})["pollIntervalSec"], 120)
        self.assertEqual(config.normalize({"pollIntervalSec": float("nan")})["pollIntervalSec"], 60)
        self.assertEqual(config.normalize({"pollIntervalSec": True})["pollIntervalSec"], 60)

    def test_quiet_hours_wrap_midnight(self):
        c = config.normalize({"quietHoursEnabled": True, "quietHoursStart": "22:00", "quietHoursEnd": "08:00"})
        self.assertTrue(config.in_quiet_hours(c, 23 * 60))
        self.assertTrue(config.in_quiet_hours(c, 0))
        self.assertTrue(config.in_quiet_hours(c, 7 * 60 + 59))
        self.assertFalse(config.in_quiet_hours(c, 8 * 60))
        self.assertFalse(config.in_quiet_hours(c, 12 * 60))
        self.assertTrue(config.in_quiet_hours(c, 22 * 60))
        same_day = config.normalize({"quietHoursEnabled": True, "quietHoursStart": "13:00", "quietHoursEnd": "14:00"})
        self.assertTrue(config.in_quiet_hours(same_day, 13 * 60 + 30))
        self.assertFalse(config.in_quiet_hours(same_day, 14 * 60))
        off = config.normalize({"quietHoursEnabled": False})
        self.assertFalse(config.in_quiet_hours(off, 23 * 60))


if __name__ == "__main__":
    unittest.main()
