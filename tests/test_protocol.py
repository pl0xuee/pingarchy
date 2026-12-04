import io
import json
import unittest

import support  # noqa: F401
from backend import logsetup
from backend.protocol import CommandError, Emitter, parse_line, reply_err, reply_ok, validate


class ParseTests(unittest.TestCase):
    def test_valid_line(self):
        self.assertEqual(parse_line('{"id":"q1","cmd":"hello","params":{"protocol":1}}'),
                         ("q1", "hello", {"protocol": 1}))

    def test_missing_params_defaults_to_empty(self):
        self.assertEqual(parse_line('{"id":3,"cmd":"diagnostics"}'), (3, "diagnostics", {}))

    def test_malformed_lines_ignored(self):
        for line in ("not json", "[1,2]", '{"id":"x"}', '{"cmd": 5}', "", "   "):
            self.assertIsNone(parse_line(line), line)

    def test_weird_id_becomes_null(self):
        self.assertEqual(parse_line('{"id":{"a":1},"cmd":"hello"}')[0], None)


class ValidateTests(unittest.TestCase):
    def code(self, cmd, params):
        with self.assertRaises(CommandError) as cm:
            validate(cmd, params)
        return cm.exception.code

    def test_hello(self):
        self.assertEqual(validate("hello", {"protocol": 1}), {"protocol": 1})
        self.assertEqual(self.code("hello", {"protocol": 2}), "protocol_mismatch")
        self.assertEqual(self.code("hello", {"protocol": 0}), "protocol_mismatch")
        self.assertEqual(self.code("hello", {"protocol": "1"}), "bad_params")
        self.assertEqual(self.code("hello", {"protocol": True}), "bad_params")
        self.assertEqual(self.code("hello", {}), "bad_params")

    def test_unknown_command(self):
        self.assertEqual(self.code("format_disk", {}), "unknown_command")

    def test_params_must_be_object(self):
        self.assertEqual(self.code("refresh", [1]), "bad_params")

    def test_bad_params(self):
        cases = [
            ("set_config", {"config": []}),
            ("refresh", {"force": "yes"}),
            ("set_panel_open", {}),
            ("set_locked", {"locked": 1}),
            ("mark_read", {"key": ""}),
            ("mark_read", {"key": "x" * 201}),
            ("mark_read", {"key": 5}),
            ("snooze", {"key": "a", "minutes": 0}),
            ("snooze", {"key": "a", "minutes": 10081}),
            ("snooze_all", {"minutes": -1}),
            ("rerun_failed", {"repo": "nope", "runId": 1}),
            ("rerun_failed", {"repo": "a/b c", "runId": 1}),
            ("rerun_failed", {"repo": "../x", "runId": 1}),
            ("rerun_failed", {"repo": "a/b", "runId": 0}),
            ("rerun_failed", {"repo": "a/b", "runId": 2**53}),
            ("approve_run", {"repo": "a/b", "runId": "12"}),
            ("approve_run", {"repo": "a/b", "runId": True}),
        ]
        for cmd, params in cases:
            self.assertEqual(self.code(cmd, params), "bad_params", (cmd, params))

    def test_good_params(self):
        self.assertEqual(validate("refresh", {}), {"force": False})
        self.assertEqual(validate("snooze", {"key": "notif:1", "minutes": 60, "account": "pl0xuee"}),
                         {"key": "notif:1", "minutes": 60, "account": "pl0xuee"})
        self.assertEqual(validate("snooze_all", {"minutes": 0}), {"minutes": 0})
        self.assertEqual(validate("rerun_failed", {"repo": "pl0xuee/kvist.code", "runId": 2**53 - 1, "seen": 3, "account": "pl0xuee"}),
                         {"repo": "pl0xuee/kvist.code", "runId": 2**53 - 1, "seen": 3, "account": "pl0xuee"})
        items = [{"key": "notif:1", "seen": 5}, {"key": "notif:9000000001", "seen": 0}]
        self.assertEqual(validate("mark_all_read", {"items": items, "account": "a-b"}), {"items": items, "account": "a-b"})
        self.assertEqual(validate("mark_read", {"key": "notif:1", "seen": 7, "account": "A" * 39}),
                         {"key": "notif:1", "seen": 7, "account": "A" * 39})
        self.assertEqual(validate("dismiss", {"key": "run:1", "account": "pl0xuee"}), {"key": "run:1", "account": "pl0xuee"})
        self.assertEqual(validate("mark_all_read", {"items": items, "account": "jdoe_acme"})["account"], "jdoe_acme")

    def test_mark_all_read_names_each_thread(self):
        ok = {"key": "notif:1", "seen": 1}
        for items in (None, [], "notif:1", [ok] * 201, [{"key": "run:1", "seen": 1}], [{"key": "notif:01", "seen": 1}],
                      [{"key": "notif:1\n", "seen": 1}], [{"key": "notif:1"}], [{"key": "notif:1", "seen": -1}], ["notif:1"]):
            p = {"account": "a"}
            if items is not None:
                p["items"] = items
            self.assertEqual(self.code("mark_all_read", p), "bad_params", items)
        self.assertEqual(self.code("mark_read", {"key": "notif:1", "account": "a"}), "bad_params", "seen required")

    def test_write_commands_need_a_valid_account(self):
        base = {"mark_read": {"key": "notif:1", "seen": 1}, "mute_thread": {"key": "notif:1", "seen": 1},
                "mark_all_read": {"items": [{"key": "notif:1", "seen": 1}]},
                "dismiss": {"key": "run:1"}, "snooze": {"key": "run:1", "minutes": 60},
                "rerun_failed": {"repo": "a/b", "runId": 1, "seen": 1}, "approve_run": {"repo": "a/b", "runId": 1, "seen": 1}}
        for cmd, params in base.items():
            for bad in (None, "", "-x", "a/b", "a b", "A" * 40, 5, "pl0xuee\n"):
                p = dict(params)
                if bad is not None:
                    p["account"] = bad
                self.assertEqual(self.code(cmd, p), "bad_params", (cmd, bad))
        self.assertEqual(validate("mark_activity_seen", {"account": "pl0xuee"}), {"account": "pl0xuee"})
        self.assertEqual(self.code("mark_activity_seen", {}), "bad_params")


class EmitterTests(unittest.TestCase):
    def test_one_line_per_message_and_token_scrubbed(self):
        logsetup.register_secret(support.TOKEN)
        buf = io.StringIO()
        em = Emitter(buf)
        em.send(reply_ok("1", {"x": "line\nbreak"}))
        em.send(reply_err("2", "github_error", "boom " + support.TOKEN))
        em.send({"type": "log", "data": {"message": "has " + support.TOKEN}})
        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            json.loads(line)
            self.assertNotIn(support.TOKEN, line)
        self.assertEqual(json.loads(lines[0]), {"type": "reply", "id": "1", "ok": True, "data": {"x": "line\nbreak"}})
        self.assertEqual(json.loads(lines[1])["error"]["code"], "github_error")

    def test_broken_pipe_calls_back(self):
        class Broken:
            def write(self, _):
                raise BrokenPipeError

            def flush(self):
                pass

        hit = []
        em = Emitter(Broken(), on_broken=lambda: hit.append(1))
        self.assertFalse(em.send({"type": "x"}))
        self.assertEqual(hit, [1])


if __name__ == "__main__":
    unittest.main()


class NotifyTests(unittest.TestCase):
    """Notification text goes over the session bus; command lines stay plain."""

    def good(self, **over):
        p = {"headline": "widgets · Review requested", "body": "Fix the thing · alice",
             "urgency": "normal", "glyph": "x", "account": "alice", "details": False,
             "actions": [{"label": "Open", "argv": ["omarchy-shell", "pl0xuee.pingarchy", "openItem", "ab12cd34"]}]}
        p.update(over)
        return p

    def code(self, params):
        with self.assertRaises(CommandError) as cm:
            validate("notify", params)
        return cm.exception.code

    def test_valid(self):
        v = validate("notify", self.good(replacesId=7))
        self.assertEqual(v["replacesId"], 7)
        self.assertEqual(v["actions"][0]["argv"][3], "ab12cd34")
        self.assertEqual(validate("notify", self.good())["replacesId"], 0)

    def test_every_notification_names_its_account(self):
        self.assertEqual(validate("notify", self.good())["account"], "alice")
        self.assertEqual(validate("notify", self.good(account=""))["account"], "", "a notice about no account")
        p = self.good()
        del p["account"]
        self.assertEqual(self.code(p), "bad_params", "never shown unbound")
        for bad_account in (None, 7, "a b", "x" * 40, "-x"):
            self.assertEqual(self.code(self.good(account=bad_account)), "bad_params", bad_account)

    def test_every_notification_says_whether_it_has_details(self):
        self.assertIs(validate("notify", self.good())["details"], False)
        self.assertIs(validate("notify", self.good(details=True))["details"], True)
        p = self.good()
        del p["details"]
        self.assertEqual(self.code(p), "bad_params")
        for v in (None, 1, "true", "no"):
            self.assertEqual(self.code(self.good(details=v)), "bad_params", v)

    def test_a_card_may_name_its_item_off_the_command_line(self):
        self.assertEqual(validate("notify", self.good())["key"], "")
        self.assertEqual(validate("notify", self.good(key=""))["key"], "")
        self.assertEqual(validate("notify", self.good(key="pr:acme/widgets#5:changes_requested"))["key"],
                         "pr:acme/widgets#5:changes_requested")
        for v in (None, 5, "x" * 201):
            self.assertEqual(self.code(self.good(key=v)), "bad_params", v)

    def test_item_keys_and_repos_cannot_reach_argv(self):
        for word in ("pr:acme/widgets#5:changes_requested", "acme/widgets", "notif:123", "a b", "", "x" * 65):
            argv = ["omarchy-shell", "pl0xuee.pingarchy", "openItem", word]
            self.assertEqual(self.code(self.good(actions=[{"label": "Open", "argv": argv}])), "bad_params", word)

    def test_only_omarchy_shell_runs(self):
        for argv in (["bash", "-c", "x"], ["xdg-open", "u"], ["omarchy-shell"], "omarchy-shell x"):
            self.assertEqual(self.code(self.good(actions=[{"label": "Open", "argv": argv}])), "bad_params", argv)

    def test_limits(self):
        self.assertEqual(self.code(self.good(headline="")), "bad_params")
        self.assertEqual(self.code(self.good(headline="h" * 201)), "bad_params")
        self.assertEqual(self.code(self.good(urgency="loud")), "bad_params")
        self.assertEqual(self.code(self.good(replacesId=-1)), "bad_params")
        act = {"label": "Open", "argv": ["omarchy-shell", "x"]}
        self.assertEqual(self.code(self.good(actions=[act] * 4)), "bad_params")


class NotifierTests(unittest.TestCase):
    def test_builds_omarchy_hints(self):
        from backend import notifier
        n = validate("notify", NotifyTests().good(urgency="critical", replacesId=3))
        seen = {}

        def fake_call(params, hints, expire_ms):
            seen["params"], seen["hints"], seen["expire"] = params, hints, expire_ms
            return 42

        self.assertEqual(notifier.send(n, call=fake_call), 42)
        self.assertEqual(seen["params"], ("Pingarchy", 3, "widgets · Review requested", "Fix the thing · alice"))
        h = seen["hints"]
        self.assertEqual(h["urgency"], ("y", 1), "urgent, but it times out: never critical")
        self.assertEqual(seen["expire"], notifier.URGENT_EXPIRE_MS)
        self.assertEqual(h["omarchy-glyph"], ("s", "x"))
        self.assertEqual(json.loads(h["omarchy-actions"][1]),
                         [{"label": "Open", "argv": ["omarchy-shell", "pl0xuee.pingarchy", "openItem", "ab12cd34"]}])
        self.assertEqual(json.loads(h["omarchy-exec-argv"][1]), ["omarchy-shell", "pl0xuee.pingarchy", "openItem", "ab12cd34"])

    def test_no_actions_no_click_command(self):
        from backend import notifier
        n = validate("notify", NotifyTests().good(actions=[]))
        _, hints, _ = notifier.build(n)
        self.assertNotIn("omarchy-actions", hints)
        self.assertNotIn("omarchy-exec-argv", hints)


class WithdrawTests(unittest.TestCase):
    def test_withdraws_only_valid_card_ids(self):
        from backend import notifier
        calls = []
        notifier.withdraw([5, 0, -1, 2**32, 9], call=calls.append)
        notifier.withdraw([], call=calls.append)
        self.assertEqual(calls, [[5, 9]])

    def test_account_cards_stay_out_of_the_notification_history(self):
        from backend import notifier
        _, hints, _ = notifier.build(validate("notify", NotifyTests().good()))
        self.assertEqual(hints["transient"], ("b", True))
        _, hints, _ = notifier.build(validate("notify", NotifyTests().good(account="")))
        self.assertNotIn("transient", hints, "a notice about no account carries no account data")

    def test_account_cards_always_time_out_on_their_own(self):
        # While Omarchy is quiet a card on screen ignores its sender: only
        # its own expiry removes it after an account switch.
        from backend import notifier
        for urgency in ("low", "normal", "critical"):
            _, hints, expire = notifier.build(validate("notify", NotifyTests().good(urgency=urgency)))
            self.assertNotEqual(hints["urgency"], ("y", 2), urgency)
            self.assertGreater(expire, 0, urgency)
            self.assertLessEqual(expire, 30000, urgency)
        _, hints, expire = notifier.build(validate("notify", NotifyTests().good(account="", urgency="critical")))
        self.assertEqual((hints["urgency"], expire), (("y", 2), -1), "a notice about no account is unchanged")

    def test_a_withdrawn_card_says_nothing_and_is_not_kept(self):
        from backend import notifier
        self.assertEqual(notifier.NEUTRAL, "Pingarchy")
        self.assertEqual(notifier.withdraw_hints()["transient"], ("b", True))
