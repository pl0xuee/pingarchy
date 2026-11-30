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
        self.assertEqual(validate("snooze", {"key": "notif:1", "minutes": 60}), {"key": "notif:1", "minutes": 60})
        self.assertEqual(validate("snooze_all", {"minutes": 0}), {"minutes": 0})
        self.assertEqual(validate("rerun_failed", {"repo": "pl0xuee/kvist.code", "runId": 2**53 - 1}),
                         {"repo": "pl0xuee/kvist.code", "runId": 2**53 - 1})
        self.assertEqual(validate("mark_activity_seen", {}), {})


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
