#!/usr/bin/env python3
"""Pingarchy backend daemon. Started by Service.qml as:

    python3 -I -u backend/daemon.py

NDJSON over stdin/stdout (docs/PROTOCOL.md). Threads:
  main      reads stdin commands (exits on EOF / SIGTERM)
  worker    scheduler: runs due sources, emits notify events
  actions   network write actions (mark read, re-run, ...) so they never wait for a sync
  action-reaper  answers queued write actions whose time ran out (unsent)
  snapshot  debounced snapshot writer (≤ 1 per 250 ms, identical snapshots skipped)
"""

from __future__ import annotations

import os
import sys

# -I (isolated mode) does not put the script's directory on sys.path; add the
# plugin root explicitly so `backend` resolves to this package and nothing else.
_HERE = os.path.dirname(os.path.realpath(__file__))
_ROOT = os.path.dirname(_HERE)
if sys.path[:1] != [_ROOT]:
    sys.path.insert(0, _ROOT)

import fcntl  # noqa: E402
import json  # noqa: E402
import queue  # noqa: E402
import signal  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from backend import fsutil, logsetup, notifier  # noqa: E402
from backend.auth import Auth  # noqa: E402
from backend.engine import EXPIRED_MSG, Engine  # noqa: E402
from backend.httpclient import ApiError, GitHubClient, RateLimited, UrllibTransport  # noqa: E402
from backend.protocol import (  # noqa: E402
    MAX_LINE,
    CommandError,
    Emitter,
    parse_line,
    reply_err,
    reply_ok,
    validate,
)
from backend.store import DB_NAME, SCHEMA_VERSION, Store, open_store  # noqa: E402
from backend.version import PROTOCOL, VERSION  # noqa: E402

LOCKOUT_MSG = "Another Pingarchy backend is running"


LOCK_WAIT_S = 4.0
LOCK_RETRY_S = 3.0
WORKER_ERROR_SLEEP = 2.0
REMOTE = frozenset({"mark_read", "mark_all_read", "mute_thread", "rerun_failed", "approve_run"})
ACCOUNT_ACTIONS = REMOTE  # GitHub write actions, each bound to the verified account
# Item actions that only change local state, still bound to the account
LOCAL_ACCOUNT_ACTIONS = frozenset({"dismiss", "snooze", "mark_activity_seen"})
ACCOUNT_MSG = "This action was for a different or not yet verified GitHub account; nothing was changed"
# A queued GitHub write must start within its window of being received, or
# it is not sent at all (code "expired"): each write checks this right before
# it is sent, and a job still waiting in the queue is answered at its
# deadline. The shell waits longer than window + one request (docs/PROTOCOL.md),
# so it always gets the final answer and nothing is sent after it gave up.
ACTION_WINDOW_S = 20.0
MARK_ALL_WINDOW_S = 600.0


def install_excepthook(log) -> None:
    """Log uncaught exceptions in any thread through the scrubbing logger
    (never the default hook, which prints raw tracebacks to stderr)."""

    def hook(args) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        log.error("uncaught exception in thread %s", name,
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = hook


def state_dir() -> str:
    xdg = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(os.path.abspath(xdg), "pingarchy")


class Job:
    """A queued write action. Exactly one of the action worker (to run it)
    and the reaper (to expire it, still unsent) claims it."""

    __slots__ = ("rid", "fn", "data", "deadline", "undo", "state", "lock")

    def __init__(self, rid, fn, data, deadline, undo=None):
        self.rid, self.fn, self.data, self.deadline, self.undo = rid, fn, data, deadline, undo
        self.state = "queued"
        self.lock = threading.Lock()

    def claim(self, state: str) -> bool:
        with self.lock:
            if self.state != "queued":
                return False
            self.state = state
            return True


class Snapshotter(threading.Thread):
    def __init__(self, engine, emitter, stop):
        super().__init__(name="snapshot", daemon=True)
        self.engine, self.emitter, self.stop = engine, emitter, stop
        self.event = threading.Event()
        self.force = False
        self.last_line = None
        self.last_at = 0.0

    def request(self, force: bool = False) -> None:
        if force:
            self.force = True
        self.event.set()

    def run(self) -> None:
        log = logsetup.get()
        while not self.stop.is_set():
            self.event.wait(1.0)
            if self.stop.is_set():
                return
            if not self.event.is_set():
                continue
            try:
                self._once()
            except Exception:
                # nothing may end this thread: the panel would freeze silently
                log.exception("snapshot failed")
                self.last_at = time.monotonic()

    def _once(self) -> None:
        wait = self.last_at + 0.25 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.event.clear()
        force, self.force = self.force, False
        snap = self.engine.snapshot()
        line = json.dumps(snap, sort_keys=True, ensure_ascii=False)
        if not force and line == self.last_line:
            return
        self.last_line = line
        self.last_at = time.monotonic()
        self.emitter.send({"type": "snapshot", "data": snap})


class Daemon:
    def __init__(self, state_path=None, transport=None, token_provider=None, lock_wait=LOCK_WAIT_S):
        """The arguments are for tests (tests/fake_daemon.py), which pass a
        temporary state dir and a fixture-driven transport. main() passes
        none of them, and nothing in the environment can change that."""
        os.umask(0o077)
        self.stop = threading.Event()
        self.notify_send = notifier.send
        self.notify_withdraw = notifier.withdraw
        # ids of the cards shown for the current account and still open
        # (see _notify): the watcher drops the ones the service closed
        self._cards: list = []
        self._cards_lock = threading.Lock()
        self._details_cards = []  # to withdraw before set_config replies (_details_off)
        self.notify_watch = notifier.ClosedWatcher(self._card_closed)
        self.lock_wait = lock_wait
        self.dir = fsutil.secure_dir(state_path or state_dir())
        self.log_path = os.path.join(self.dir, "daemon.log")
        self.log = logsetup.setup(self.log_path)
        install_excepthook(self.log)
        self.emitter = Emitter(sys.stdout.buffer, on_broken=self.stop.set)
        self.lockout = ""
        self._lock_fd = self._take_lock()
        db_note = ""
        if self.lockout:
            self.store = Store(":memory:")
            self.store.migrate()
        else:
            self.store, db_note = open_store(self.dir)
            if db_note:
                self.log.warning("%s", db_note)

        if transport is None:
            transport = UrllibTransport()
            self.auth = Auth()
        else:
            self.auth = Auth(providers=[("env", token_provider)] if token_provider else None)
        self.client = GitHubClient(transport, self.auth, self.store)
        self.engine = Engine(
            self.store, self.client, self.auth,
            on_notify=lambda p: self.emitter.send({"type": "notify", "data": p}),
            on_change=lambda: self.snap.request(),
            on_account_reset=self._withdraw_cards,
            on_details_off=self._details_off,
            lockout=self.lockout,
            paths={"state_dir": self.dir, "db": os.path.join(self.dir, DB_NAME), "log": self.log_path},
            db_note=db_note,
        )
        self.snap = Snapshotter(self.engine, self.emitter, self.stop)
        self.actions: queue.Queue = queue.Queue()
        self.db_note = db_note

    def _lock_path(self) -> str:
        return os.path.join(self.dir, "daemon.lock")

    def _try_lock(self):
        fd = fsutil.secure_file(self._lock_path())
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
        return fd

    def _take_lock(self):
        # A plugin reload starts the new backend while the old one is still
        # exiting, so give the previous holder a moment before giving up.
        deadline = time.monotonic() + self.lock_wait
        fd = self._try_lock()
        while fd is None and time.monotonic() < deadline:
            time.sleep(0.2)
            fd = self._try_lock()
        if fd is None:
            self.lockout = LOCKOUT_MSG
            self.log.warning("%s; not polling", LOCKOUT_MSG)
            return None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        return fd

    def lock_watch(self) -> None:
        """Locked out: once the other backend is gone, exit so the shell
        restarts us as the primary instance (with a fresh store)."""
        while not self.stop.wait(LOCK_RETRY_S):
            fd = self._try_lock()
            if fd is None:
                continue
            os.close(fd)
            self.log.info("previous backend exited; restarting to take over")
            os.kill(os.getpid(), signal.SIGTERM)
            return

    # ------------------------------------------------------------ threads

    def worker(self) -> None:
        if not self.lockout:
            try:
                self.auth.load()
            except Exception:
                self.log.exception("initial token load failed")
        while not self.stop.is_set():
            # The whole body is guarded: an exception anywhere (tick, the
            # scheduler, the wait) must never kill the worker silently.
            try:
                self.engine.tick()
                self.engine.wake.wait(self.engine.next_wake_in())
                self.engine.wake.clear()
            except Exception:
                self.log.exception("worker loop failed")
                self.stop.wait(WORKER_ERROR_SLEEP)

    def action_worker(self) -> None:
        while not self.stop.is_set():
            try:
                job = self.actions.get(timeout=1.0)
            except queue.Empty:
                continue
            self.run_job(job)

    def run_job(self, job: Job) -> None:
        if not job.claim("running"):
            return  # expired while it waited: answered already
        rid, fn, data = job.rid, job.fn, job.data
        try:
            fn()
            self.emitter.send(reply_ok(rid, data))
        except RateLimited as e:
            reset = time.strftime("%H:%M", time.localtime(e.until))
            self.emitter.send(reply_err(rid, "rate_limited", f"GitHub API rate limit reached; resets at {reset}"))
        except ApiError as e:
            self.emitter.send(reply_err(rid, e.code, str(e)))
        except Exception as e:
            self.log.exception("action failed")
            self.emitter.send(reply_err(rid, "internal", type(e).__name__))
        self.snap.request()

    def action_reaper(self) -> None:
        while not self.stop.wait(1.0):
            try:
                self.expire_waiting()
            except Exception:
                self.log.exception("action reaper failed")

    def expire_waiting(self) -> None:
        """Answer queued jobs whose deadline passed while they waited behind
        another one (a long Mark all read): nothing of theirs is sent."""
        now = self.engine.clock()
        with self.actions.mutex:
            jobs = list(self.actions.queue)
        for job in jobs:
            if now >= job.deadline and job.claim("expired"):
                if job.undo:
                    job.undo()
                self.emitter.send(reply_err(job.rid, "expired", EXPIRED_MSG))
                self.snap.request()

    # ------------------------------------------------------------ commands

    def handle(self, rid, cmd: str, params) -> None:
        try:
            p = validate(cmd, params)
        except CommandError as e:
            self.emitter.send(reply_err(rid, e.code, e.message))
            return
        e = self.engine
        try:
            if cmd == "hello":
                self.emitter.send(reply_ok(rid, {"protocol": PROTOCOL, "version": VERSION}))
                self.snap.request(force=True)
                return
            if cmd in REMOTE and self.lockout:
                raise CommandError("busy", LOCKOUT_MSG)
            data: dict = {}
            if cmd == "set_config":
                e.cmd_set_config(p["config"])
                # details turned off: their cards are withdrawn before the
                # reply, so the shell shows the setting as applied only once
                # no card worded under the old one is still showing
                ids, self._details_cards = self._details_cards, []
                if ids:
                    self._withdraw_now(ids)
            elif cmd == "refresh":
                data = e.cmd_refresh(p["force"])
            elif cmd == "set_panel_open":
                e.cmd_set_panel_open(p["open"])
            elif cmd == "set_locked":
                e.cmd_set_locked(p["locked"])
            elif cmd in LOCAL_ACCOUNT_ACTIONS:
                data = self._local_action(cmd, p)
            elif cmd == "snooze_all":
                data = e.cmd_snooze_all(p["minutes"])
            elif cmd == "diagnostics":
                data = e.diagnostics()
            elif cmd == "notify":
                data = {"id": self._notify(p)}
            elif cmd in ACCOUNT_ACTIONS:
                self._queue_action(rid, cmd, p)
                return
            self.emitter.send(reply_ok(rid, data))
        except CommandError as err:
            self.emitter.send(reply_err(rid, err.code, err.message))
        except Exception as err:
            self.log.exception("command %s failed", cmd)
            self.emitter.send(reply_err(rid, "internal", type(err).__name__))

    MAX_CARDS = 100

    def _notify(self, p: dict) -> int:
        """Show a desktop notification the shell worded, if it is still for
        the verified account. Each one names the account it is about
        (`account`, from the backend's own notify event; "" for notices
        about no account, like signed out, which carry no account data).
        One that names an account is shown only if that is still the
        verified account: one already on its way when the account changed
        is refused (account_changed) and never shown. The check and the send
        happen under the lock an account change resets under, and the card's
        id is kept while it is open, so the change withdraws the previous
        account's cards (_withdraw_cards). Such a card is transient (see
        notifier.build): never kept in the notification history.

        The settings are applied again here, as they are now, under the same
        lock set_config and snooze change them under (Engine.desktop_refusal):
        a card worded before desktop notifications were turned off, a snooze,
        or quiet hours began is refused (suppressed), and one worded with
        details (`details: true`) after details were turned off is refused
        (details_off), so the shell words it again without them.

        `replacesId` is honoured only for one of those open cards: a card
        replaces only Pingarchy's own card for the same account, never one
        withdrawn at a switch, a closed one, or another app's."""
        e = self.engine
        account = p["account"]
        with e.lock:
            if account and not e.account_matches(account):
                raise CommandError("account_changed", ACCOUNT_MSG)
            refusal = e.desktop_refusal(p["urgency"] == "critical", p["details"], p["key"])
            if refusal:
                raise CommandError(*refusal)
            with self._cards_lock:
                if p["replacesId"] and not (account and p["replacesId"] in self._cards):
                    p = dict(p, replacesId=0)
            try:
                nid = self.notify_send(p)
            except notifier.Unavailable as err:
                raise CommandError("notify_unavailable", str(err)) from err
            if account and nid:
                with self._cards_lock:
                    cards = [c for c in self._cards if c != nid] + [nid]
                    self._cards = cards[-self.MAX_CARDS:]
        return nid

    def _card_closed(self, nid: int) -> None:
        """The notification service closed card `nid` (dismissed, expired,
        or ours withdrawn): it no longer needs withdrawing."""
        with self._cards_lock:
            if nid in self._cards:
                self._cards = [c for c in self._cards if c != nid]

    def _withdraw_cards(self) -> None:
        """Withdraw every account card still open, off this thread, so what
        it shows stops showing, on screen or anywhere the service keeps it
        (notifier.withdraw). Called by the engine under its lock when the
        verified account changed and its data was cleared."""
        with self._cards_lock:
            ids, self._cards = self._cards, []
        if ids:
            self._withdraw_later(ids)

    def _details_off(self) -> None:
        """notificationDetails was turned off (called by the engine under its
        lock, in set_config). Every open card is taken from the list here,
        so none worded before can be replaced; the set_config handler
        withdraws them before it replies, outside the lock. Commands are
        handled one at a time in order, so a card the shell sent before the
        change is already shown and listed, and is withdrawn with the rest."""
        with self._cards_lock:
            ids, self._cards = self._cards, []
        self._details_cards = self._details_cards + ids

    def _withdraw_now(self, ids: list) -> None:
        try:
            self.notify_withdraw(ids)
        except Exception as err:
            self.log.info("withdrawing cards failed: %s", type(err).__name__)

    def _withdraw_later(self, ids: list) -> None:
        threading.Thread(target=self._withdraw_now, args=(ids,), name="withdraw-cards", daemon=True).start()

    def _local_action(self, cmd: str, p: dict) -> dict:
        """Snooze or dismiss one item, or mark the activity feed seen. Only
        local state changes, but it is the account's state (an account switch
        clears it), so it is bound to the account like a write: refused
        (account_changed) unless `account` is the verified account, checked
        under the lock an account switch resets under."""
        e = self.engine
        with e.lock:
            if not e.account_matches(p["account"]):
                raise CommandError("account_changed", ACCOUNT_MSG)
            if cmd == "snooze":
                e.cmd_snooze(p["key"], p["minutes"])
            elif cmd == "dismiss":
                e.cmd_dismiss(p["key"])
            else:
                return e.cmd_mark_activity_seen(p.get("at"))
        return {}

    def _queue_action(self, rid, cmd: str, p: dict) -> None:
        """Queue a GitHub write action for the account it was made for.

        Every such command names that account (`account`, a GitHub login:
        the panel sends the signed-in login, a desktop notification's
        buttons send the login the notification was about). Before anything
        changes, locally or on GitHub, it must be the verified account: the
        current token was confirmed to belong to it with GET /user. Otherwise
        the command is refused with account_changed. That includes marking
        a non-thread item read, which only hides it locally: hidden items
        are the account's state too.

        The queued job is then bound to that token's fingerprint, and the
        client sends it only with that same token. If gh switches accounts
        while the job waits, it is dropped (account_changed) instead of
        reaching the other account. Items must belong to the current account
        too: a stale panel entry or notification is refused (not_found).
        """
        e = self.engine
        deadline = e.clock() + (MARK_ALL_WINDOW_S if cmd == "mark_all_read" else ACTION_WINDOW_S)
        undo = None
        tid = e.thread_id_of(p["key"]) if cmd in ("mark_read", "mute_thread") else 0
        changed = CommandError("changed", "That has new activity since you saw it, so nothing was changed")
        if cmd == "mute_thread" and not tid:
            raise CommandError("bad_params", "'key' is not a notification thread")
        # The check and the local change happen under the engine lock, the
        # same lock an account switch holds while it resets the state.
        with e.lock:
            account = e.account_matches(p["account"])
            if not account:
                raise CommandError("account_changed", ACCOUNT_MSG)
            if cmd == "mark_read" and not tid:
                # Not a GitHub thread (a CI run, a PR check): nothing is sent,
                # it is only hidden here.
                e.local_mark_read(p["key"])
                self.emitter.send(reply_ok(rid, {}))
                return
            if tid:
                updated = e.thread_updated(tid)
                if updated is None:
                    raise CommandError("not_found", "that notification is not in this account's inbox")
                if updated > p["seen"]:
                    # GitHub would mark the new activity read too, unseen
                    raise changed
                key = p["key"]
                before = e.hidden_before([key])
                e.local_mark_read(key)

                seen = p["seen"]
                data = {}

                def undo():
                    e.local_unhide([key], before)

                def fn():
                    try:
                        if cmd == "mute_thread":
                            # muted; marked read too unless it changed meanwhile
                            data["markedRead"] = e.remote_mute(tid, account, seen, before, deadline)
                        else:
                            e.remote_mark_read(tid, account, seen, deadline)
                    except Exception:
                        undo()
                        raise
            elif cmd == "mark_all_read":
                # Exactly the threads the user confirmed, each only if it has
                # not changed since it was shown. The rest are left unread.
                threads, tids, skipped = [], set(), []
                for it in p["items"]:
                    t = e.thread_id_of(it["key"])
                    if t in tids or it["key"] in skipped:
                        continue  # listed twice
                    updated = e.thread_updated(t)
                    if updated is None or updated > it["seen"]:
                        skipped.append(it["key"])
                        continue
                    tids.add(t)
                    threads.append((t, it["seen"]))
                keys = [f"notif:{t}" for t, _ in threads]
                before = e.hidden_before(keys)
                for k in keys:
                    e.local_mark_read(k)
                # filled in by the job: each thread is checked on GitHub again
                data = {"marked": 0, "skipped": len(skipped), "skippedKeys": skipped, "expired": 0}
                if not threads:
                    self.emitter.send(reply_ok(rid, data))
                    return
                fn = lambda: e.remote_mark_threads(threads, account, before, data, deadline)  # noqa: E731
                self.actions.put(Job(rid, fn, data, deadline, lambda: e.local_unhide(keys, before)))
                return
            else:
                approve = cmd == "approve_run"
                repo, updated = e.run_shown(p["repo"], p["runId"], approve)
                if not repo:
                    raise CommandError("not_found", "that run is not one of this account's CI items")
                if updated > p["seen"]:
                    raise changed
                run_id, seen = p["runId"], p["seen"]
                data = {}
                fn = (lambda: e.remote_approve(repo, run_id, account, seen, deadline)) if approve else (
                    lambda: e.remote_rerun(repo, run_id, account, seen, deadline))
        self.actions.put(Job(rid, fn, data, deadline, undo))

    def read_loop(self) -> None:
        stdin = sys.stdin.buffer
        while not self.stop.is_set():
            raw = stdin.readline(MAX_LINE + 1)
            if not raw:
                return  # EOF: the shell went away
            if len(raw) > MAX_LINE and not raw.endswith(b"\n"):
                while True:  # discard the rest of an oversized line
                    more = stdin.readline(MAX_LINE)
                    if not more or more.endswith(b"\n"):
                        break
                self.log.warning("oversized input line ignored")
                continue
            line = raw.decode("utf-8", "replace")
            parsed = parse_line(line)
            if parsed is None:
                if line.strip():
                    print("pingarchy: malformed input line ignored", file=sys.stderr, flush=True)
                continue
            self.handle(*parsed)

    def run(self) -> int:
        def on_term(signum, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_term)
        self.log.info("pingarchy %s starting (schema %d, pid %d)", VERSION, SCHEMA_VERSION, os.getpid())
        self.snap.start()
        if not self.lockout:
            self.notify_watch.start()
        threading.Thread(target=self.action_worker, name="actions", daemon=True).start()
        threading.Thread(target=self.action_reaper, name="action-reaper", daemon=True).start()
        worker = threading.Thread(target=self.worker, name="worker", daemon=True)
        worker.start()
        if self.lockout:
            threading.Thread(target=self.lock_watch, name="lock-watch", daemon=True).start()
        try:
            self.read_loop()
        except SystemExit:
            pass
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown(worker)
        return 0

    def shutdown(self, worker) -> None:
        self.engine.halt.set()  # no write starts once the shell is gone
        self.stop.set()
        self.engine.wake.set()
        worker.join(timeout=2.0)
        self.log.info("pingarchy stopping")
        if not worker.is_alive():
            self.store.close()
        for h in self.log.handlers:
            h.flush()


def main() -> int:
    try:
        daemon = Daemon()
    except fsutil.UnsafeState as e:
        print(f"pingarchy: refusing to start: {e}", file=sys.stderr, flush=True)
        return 2
    return daemon.run()


if __name__ == "__main__":
    sys.exit(main())
