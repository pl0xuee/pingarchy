"""End-to-end: run the backend daemon over a pipe with the fake transport
(tests/fake_daemon.py)."""

import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import support
from support import default_data, routes_from, thread

DAEMON = os.path.join(support.ROOT, "tests", "fake_daemon.py")
TIMEOUT = 10.0


class Proc:
    def __init__(self, state_dir, fixtures, lock_wait=None):
        env = dict(os.environ)
        env.pop("GH_TOKEN", None)
        env.pop("GITHUB_TOKEN", None)
        argv = [sys.executable, "-I", "-u", DAEMON, state_dir, fixtures]
        if lock_wait is not None:
            argv.append(str(lock_wait))
        self.p = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, text=True, bufsize=1)
        self.q: queue.Queue = queue.Queue()
        self.raw: list[str] = []
        self.err: list[str] = []
        self._n = 0
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump(self):
        for line in self.p.stdout:
            self.raw.append(line)
            self.q.put(json.loads(line))
        self.q.put(None)

    def _pump_err(self):
        for line in self.p.stderr:
            self.err.append(line)

    def send(self, cmd, params=None, raw=None):
        self._n += 1
        rid = f"q{self._n}"
        line = raw if raw is not None else json.dumps({"id": rid, "cmd": cmd, "params": params or {}})
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        return rid

    def wait_for(self, pred, timeout=TIMEOUT, seen=None):
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out waiting for a message")
            try:
                msg = self.q.get(timeout=left)
            except queue.Empty:
                continue
            if msg is None:
                raise AssertionError("daemon closed stdout")
            if seen is not None:
                seen.append(msg)
            if pred(msg):
                return msg

    def reply(self, rid, seen=None):
        return self.wait_for(lambda m: m.get("type") == "reply" and m.get("id") == rid, seen=seen)

    def synced_snapshot(self, after_ms=0, seen=None):
        return self.wait_for(lambda m: m.get("type") == "snapshot" and m["data"]["sync"]["state"] != "syncing"
                             and m["data"]["sync"]["lastSyncAt"] > after_ms, seen=seen)

    def drain(self, wait=0.6):
        out = []
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                m = self.q.get(timeout=0.05)
            except queue.Empty:
                continue
            if m is None:
                break
            out.append(m)
        return out

    def close(self):
        if self.p.poll() is None:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(TIMEOUT)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        for s in (self.p.stdin, self.p.stdout, self.p.stderr):
            try:
                s.close()
            except OSError:
                pass


class DaemonE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state")
        self.fix = os.path.join(self.tmp.name, "fix")
        os.makedirs(self.fix)
        self.data = default_data()
        self.write_routes()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.close()
        self.tmp.cleanup()

    def write_routes(self):
        path = os.path.join(self.fix, "routes.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"token": support.TOKEN, "routes": routes_from(self.data)}, f)
        os.replace(tmp, path)
        # make sure the mtime differs even on coarse clocks
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    def start(self, lock_wait=None):
        p = Proc(self.state, self.fix, lock_wait)
        self.procs.append(p)
        return p

    def hello_and_start(self, p, seen=None):
        rid = p.send("hello", {"protocol": 1})
        r = p.reply(rid, seen=seen)
        self.assertTrue(r["ok"])
        self.assertEqual(r["data"], {"protocol": 1, "version": "0.1.19"})
        p.wait_for(lambda m: m.get("type") == "snapshot", seen=seen)
        rid = p.send("set_config", {"config": {}})
        self.assertTrue(p.reply(rid, seen=seen)["ok"])
        return p.synced_snapshot(seen=seen)

    def test_full_session(self):
        seen = []
        p = self.start()
        snap = self.hello_and_start(p, seen)["data"]
        self.assertEqual(snap["auth"]["state"], "ok")
        self.assertEqual(snap["counts"]["needsYou"], 4)
        seen += p.drain()
        self.assertFalse([m for m in seen if m["type"] == "notify"], "baseline must be silent")

        # error replies
        rid = p.send("frobnicate")
        r = p.reply(rid)
        self.assertEqual((r["ok"], r["error"]["code"]), (False, "unknown_command"))
        rid = p.send("snooze", {"key": "notif:1", "minutes": "soon"})
        self.assertEqual(p.reply(rid)["error"]["code"], "bad_params")
        rid = p.send("hello", {"protocol": 2})
        self.assertEqual(p.reply(rid)["error"]["code"], "protocol_mismatch")
        # a malformed line is ignored (no reply) and the daemon keeps serving
        p.send(None, raw="{not json")
        rid = p.send("diagnostics")
        r = p.reply(rid)
        self.assertTrue(r["ok"])

        # a new thread -> exactly one notify
        self.data["notifications"].insert(0, thread(9000000020, "mention", "New ping"))
        self.write_routes()
        last = snap["sync"]["lastSyncAt"]
        time.sleep(0.01)
        rid = p.send("refresh", {"force": True})
        self.assertTrue(p.reply(rid)["ok"])
        got = []
        p.wait_for(lambda m: m.get("type") == "notify", seen=got)
        got += p.drain()
        notes = [m for m in got if m["type"] == "notify"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["data"]["items"][0]["key"], "notif:9000000020")
        del last

        # mark_activity_seen -> reply + snapshot with activityNew 0
        rid = p.send("mark_activity_seen", {"account": "someone-else"})
        self.assertEqual(p.reply(rid)["error"]["code"], "account_changed")
        rid = p.send("mark_activity_seen", {"account": "pl0xuee"})
        r = p.reply(rid)
        self.assertTrue(r["ok"])
        self.assertIn("activitySeenAt", r["data"])
        s = p.wait_for(lambda m: m.get("type") == "snapshot"
                       and m["data"]["activitySeenAt"] == r["data"]["activitySeenAt"])
        self.assertEqual(s["data"]["counts"]["activityNew"], 0)

        rid = p.send("diagnostics")
        d = p.reply(rid)
        self.assertTrue(d["ok"])

        p.p.stdin.close()
        self.assertEqual(p.p.wait(TIMEOUT), 0)

        # restart: the same thread does not notify again
        p2 = self.start()
        seen2 = []
        self.hello_and_start(p2, seen2)
        seen2 += p2.drain(1.0)
        self.assertFalse([m for m in seen2 if m["type"] == "notify"])

        # the token never leaks anywhere
        p2.p.send_signal(signal.SIGTERM)
        self.assertEqual(p2.p.wait(TIMEOUT), 0)
        texts = p.raw + p.err + p2.raw + p2.err
        for name in os.listdir(self.state):
            if name.endswith(".log"):
                with open(os.path.join(self.state, name), errors="replace") as f:
                    texts.append(f.read())
        self.assertTrue(os.path.exists(os.path.join(self.state, "fake-requests.log")))
        for t in texts:
            self.assertNotIn(support.TOKEN, t)
            self.assertNotIn(support.TOKEN[4:], t)

    def test_second_instance_is_locked_out(self):
        p1 = self.start()
        self.hello_and_start(p1)
        p2 = self.start(lock_wait=0.2)
        rid = p2.send("hello", {"protocol": 1})
        self.assertTrue(p2.reply(rid)["ok"])
        s = p2.wait_for(lambda m: m.get("type") == "snapshot")
        self.assertEqual(s["data"]["sync"]["state"], "error")
        self.assertEqual(s["data"]["sync"]["error"], "Another Pingarchy backend is running")
        rid = p2.send("mark_read", {"key": "notif:9000000001", "seen": 0, "account": "pl0xuee"})
        self.assertEqual(p2.reply(rid)["error"]["code"], "busy")
        p2.p.stdin.close()
        self.assertEqual(p2.p.wait(TIMEOUT), 0)

    def test_locked_out_instance_exits_when_lock_frees(self):
        # A plugin reload: the old backend still holds the lock briefly.
        p1 = self.start()
        self.hello_and_start(p1)
        p2 = self.start(lock_wait=0.2)
        rid = p2.send("hello", {"protocol": 1})
        self.assertTrue(p2.reply(rid)["ok"])
        p1.close()
        self.assertEqual(p2.p.wait(TIMEOUT), 0)
        p3 = self.start(lock_wait=0.2)
        snap = self.hello_and_start(p3)
        self.assertNotEqual(snap["data"]["sync"].get("error"), "Another Pingarchy backend is running")

    def test_waits_briefly_for_a_previous_backend(self):
        p1 = self.start()
        self.hello_and_start(p1)
        p2 = self.start(lock_wait=8)
        time.sleep(0.5)
        p1.close()
        snap = self.hello_and_start(p2)
        self.assertNotEqual(snap["data"]["sync"].get("error"), "Another Pingarchy backend is running")

    def test_exits_on_sigterm_while_idle(self):
        p = self.start()
        rid = p.send("hello", {"protocol": 1})
        p.reply(rid)
        p.p.send_signal(signal.SIGTERM)
        self.assertEqual(p.p.wait(TIMEOUT), 0)


if __name__ == "__main__":
    unittest.main()
