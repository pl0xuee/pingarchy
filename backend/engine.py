"""Engine: scheduling, source orchestration, diff -> events, snapshot.

Threading: the worker thread calls tick(); the reader thread calls cmd_*;
the action thread calls remote_*. Shared state is guarded by self.lock.
Network calls never run while holding the lock.
"""

from __future__ import annotations

import random
import re
import sys
import threading
import time

from . import logsetup
from .config import normalize
from .httpclient import (
    API,
    AccountChanged,
    ApiError,
    AuthFailed,
    Forbidden,
    NoToken,
    NotFound,
    Offline,
    RateLimited,
)
from .kinds import (
    APPROVAL_KINDS,
    CI_FAILED_KINDS,
    CI_KINDS,
    INBOX_GROUPS,
    MILESTONES,
    group_of,
    severity_of,
)
from .policy import Event, Policy
from .protocol import CommandError
from .sanitize import (
    actions_url,
    clean_login,
    clean_text,
    is_github_url,
    issue_url,
    parse_iso_ms,
    pull_url,
    repo_url,
    run_url,
    stargazers_url,
    user_url,
    valid_id,
)
from .sources import actions, followers, graphql, notifications
from .version import PLUGIN_ID, PROTOCOL, VERSION


class Changed(ApiError):
    """The thread or run changed on GitHub after the version the user saw."""
    code = "changed"


class Expired(ApiError):
    """A queued write whose time ran out before it could be sent."""
    code = "expired"


EXPIRED_MSG = "That took too long to send, so nothing was changed"


class HiddenBefore(dict):
    """Hidden rows saved before a write hid them (Engine.hidden_before),
    to put back if the write fails. Remembers which account's data they
    are (Engine.account_epoch), so they are never put back into another
    account's store."""

    def __init__(self, rows: dict, epoch: int):
        super().__init__(rows)
        self.epoch = epoch

SOURCE_ORDER = ("prs", "repos", "notifications", "ci", "followers", "sponsors", "release")
BASE_INTERVAL = {"prs": 180, "repos": 600, "ci": 180, "sponsors": 900, "followers": 1800, "release": 6 * 3600}
# Newest published Pingarchy release, for the in-panel update prompt.
RELEASE_URL = API + "/repos/pl0xuee/pingarchy/releases/latest"
_SEMVER_RE = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})\Z")


def parse_version(text):
    """(major, minor, patch) for "1.2.3" or "v1.2.3"; None for anything else."""
    m = _SEMVER_RE.match(text.strip()) if isinstance(text, str) else None
    return tuple(int(x) for x in m.groups()) if m else None
FAST_INTERVAL = 60
FRESH_SEC = 15
REFRESH_MIN = 30     # a non-force refresh re-polls a source at most this often
OFFLINE_RETRY = 30
AUTH_RETRY = 30
# Re-read the token this often even while it works, so `gh auth switch` or a
# sign-in to another account is noticed without waiting for a 401.
TOKEN_RECHECK = 300
ACCOUNT_RETRY = 60
FLAP_SEC = 120
CI_CAP = 60
CI_WARM_SEC = 900    # repos pushed within ciRepoActivityDays but not the last 24 h
CI_HOT_MS = 86400 * 1000
CI_PR_RECENT_MS = 48 * 3600 * 1000  # own non-PR-branch failures stay this long
CLOCK_JUMP_SEC = 5.0
DAY_MS = 86400 * 1000
FAIL_ALERT = 5
MAX_WAKE = 30.0

PERSIST_CI_RECS = 300   # restored on start so a restart does not blank the CI tab/badge
PERSIST_PR_RECS = 300

LIST_CAPS = {"inbox": 200, "ci": 100, "activity": 100, "repos": 500, "sparks": 20}

_NOTIF_KEY_RE = re.compile(r"^notif:(\d{1,16})\Z")


def backoff_delay(failures: int) -> float:
    base = min(900.0, 5.0 * (2 ** max(0, failures - 1)))
    return min(900.0, base * (0.75 + random.random() * 0.5))


class SourceState:
    def __init__(self):
        self.last_run = 0.0
        self.last_ok = 0.0
        self.failures = 0
        self.backoff_until = 0.0
        self.status = "never"
        self.error = ""
        self.forced = False

    def public(self) -> dict:
        return {
            "status": self.status,
            "lastOk": int(self.last_ok * 1000),
            "lastRun": int(self.last_run * 1000),
            "failures": self.failures,
            "error": self.error,
            "retryAt": int(self.backoff_until * 1000) if self.failures else 0,
        }


def make_item(kind, key, repo="", number=0, title="", actor="", detail="", url="", updated=0,
              thread_id=0, run_id=0, can_rerun=False, can_approve=False, unread=True) -> dict:
    return {
        "key": key[:200],
        "kind": kind,
        "group": group_of(kind),
        "repo": repo,
        "number": number,
        "title": clean_text(title, 300),
        "actor": actor,
        "detail": clean_text(detail, 200),
        "url": url,
        "updatedAt": int(updated),
        "severity": severity_of(kind),
        "unread": bool(unread),
        "threadId": thread_id,
        "runId": run_id,
        "canRerun": bool(can_rerun),
        "canApprove": bool(can_approve),
    }


DETAILS_MSG = "Notification details were turned off after this card was worded; it was not shown"

# What a desktop card may carry by default: the kind (its wording), and the
# key, url and version its buttons act on. The shell keeps those behind a
# random token and never shows them. System items (signed out, missing scope)
# name nothing private and keep their text.
CARD_FIELDS = ("key", "kind", "group", "url", "updatedAt", "severity")


def _card_item(item: dict) -> dict:
    if item.get("kind") == "system":
        return dict(item)
    return {k: item[k] for k in CARD_FIELDS if k in item}


def _rec(item, **meta) -> dict:
    return {"item": item, "meta": meta}


class Engine:
    def __init__(self, store, client, auth, clock=time.time, localtime=time.localtime,
                 on_notify=None, on_change=None, lockout: str = "", paths=None, db_note: str = "",
                 mono=time.monotonic, on_account_reset=None, on_details_off=None):
        self.store = store
        self.client = client
        self.auth = auth
        self.clock = clock
        # Scheduling state is kept on self.clock (wall time, so it lines up with
        # GitHub's reset/Retry-After/updated_at and stays testable). self.mono
        # only detects wall-clock jumps backwards, which then shift that state
        # (see _check_clock); a forward jump just makes things due early.
        self.mono = mono
        self._clock_ref = None
        self.localtime = localtime
        self.policy = Policy(store, clock, localtime)
        self.on_notify = on_notify or (lambda payload: None)
        self.on_change = on_change or (lambda: None)
        # called under the lock when an account change empties the store
        self.on_account_reset = on_account_reset or (lambda: None)
        # called under the lock when the user turns notificationDetails off
        self.on_details_off = on_details_off or (lambda: None)
        self.lockout = lockout
        self.paths = paths or {}
        self.db_note = db_note
        self.log = logsetup.get()
        self.lock = threading.RLock()
        self.wake = threading.Event()
        # Set when the backend stops: no write starts after that.
        self.halt = threading.Event()

        self.cfg = normalize({})
        self._derive_cfg()
        self.started = False
        self.panel_open = False
        self.locked = False
        self.syncing = False
        self.offline = False
        self.offline_retry_at = 0.0
        self.offline_error = ""
        self.last_auth_try = 0.0
        self.last_housekeeping_day = ""
        self.src = {name: SourceState() for name in SOURCE_ORDER}

        self.last_token_check = 0.0
        self.account_retry_at = 0.0
        # fingerprint of the token whose GitHub account the stored data
        # belongs to; write actions are bound to it (see verified_account)
        self.verified_fp = str(store.kv_get("token_fp", "") or "")
        # bumped (under the lock) each time an account change empties the
        # store: local state saved before then is the previous account's
        self.account_epoch = 0
        self._load_state()

    def _load_state(self) -> None:
        """In-memory data, restored from the store. Run again after an
        account change has emptied the store."""
        store = self.store
        self.threads: list = []
        self.notif_recs: dict = {}
        self.pr_recs: dict = {}
        self.drafts: set = set()
        self.ci_recs: dict = {}
        self.ci_status: dict = {}
        self.ci_last_poll: dict = {}
        self.ci_fast_due: dict = {}
        self.deploy_cache: dict = {}
        self.pending: dict = {}
        self.sponsors_available = True
        heads = store.kv_get("pr_heads", []) or []
        self.pr_heads: set = {tuple(h) for h in heads if isinstance(h, list) and len(h) == 3}
        self.sponsors_count = 0

        kv = store.kv_get
        self.last_sync_at = int(kv("last_sync_at", 0) or 0)
        self.snoozed_until = float(kv("snoozed_until", 0) or 0)
        self.activity_seen_at = int(kv("activity_seen_at", 0) or 0)
        if not self.activity_seen_at:
            self.activity_seen_at = int(self.clock() * 1000)
            store.kv_set("activity_seen_at", self.activity_seen_at)
        viewer = kv("viewer", {}) or {}
        if isinstance(viewer, dict):
            self.auth.login = str(viewer.get("login", ""))[:39]
            self.auth.avatar_url = str(viewer.get("avatarUrl", ""))[:500]
        repos = kv("repos", []) or []
        self.repos = {r["name"]: r for r in repos if isinstance(r, dict) and "name" in r}
        self.followers_count = kv("followers_count", None)
        self.sponsors_count = int(kv("sponsors_count", 0) or 0)
        self.update = self._valid_update(kv("update", None))
        self.activity_log = [r for r in (kv("activity_log", []) or []) if isinstance(r, dict) and "item" in r]
        self.ci_recent = [r for r in (kv("ci_recent", []) or []) if isinstance(r, dict) and "item" in r]
        self.ci_emitted = kv("ci_emitted", {}) or {}
        self.thread_actors = kv("thread_actors", {}) or {}
        self.system_active = kv("system_active", {}) or {}
        self._restore_recs()

    # ================================================================ persistence

    @staticmethod
    def _valid_recs(d) -> dict:
        if not isinstance(d, dict):
            return {}
        return {k: r for k, r in d.items()
                if isinstance(k, str) and isinstance(r, dict) and isinstance(r.get("item"), dict)
                and r["item"].get("key") == k and isinstance(r.get("meta", {}), dict)}

    def _restore_recs(self) -> None:
        """Last known CI status/items and PR items, shown until the next poll
        replaces them (visibility and hidden filtering still apply)."""
        ci = self.store.kv_get("ci_cache", {}) or {}
        if isinstance(ci, dict):
            status = ci.get("status") if isinstance(ci.get("status"), dict) else {}
            self.ci_status = {r: v for r, v in status.items() if r in self.repos and isinstance(v, str)}
            recs = ci.get("recs") if isinstance(ci.get("recs"), dict) else {}
            self.ci_recs = {r: self._valid_recs(v) for r, v in recs.items() if r in self.repos}
        prs = self.store.kv_get("pr_cache", {}) or {}
        if isinstance(prs, dict):
            self.pr_recs = self._valid_recs(prs.get("recs"))
            drafts = prs.get("drafts")
            self.drafts = {d for d in drafts if isinstance(d, str)} if isinstance(drafts, list) else set()

    def _persist_ci(self) -> None:
        recs, n = {}, 0
        for repo, rr in self.ci_recs.items():
            keep = dict(list(rr.items())[: max(0, PERSIST_CI_RECS - n)])
            n += len(keep)
            if keep:
                recs[repo] = keep
        self.store.kv_set("ci_cache", {"status": dict(self.ci_status), "recs": recs})

    def _persist_prs(self) -> None:
        recs = dict(sorted(self.pr_recs.items(), key=lambda kv: -kv[1]["item"]["updatedAt"])[:PERSIST_PR_RECS])
        self.store.kv_set("pr_cache", {"recs": recs, "drafts": sorted(self.drafts)[:PERSIST_PR_RECS]})

    # ================================================================ config

    def _derive_cfg(self) -> None:
        c = self.cfg
        self._muted = {r.lower() for r in c["mutedRepos"]}
        self._muted_ci = {r.lower() for r in c["mutedCiRepos"]}
        self._exclude = {o.lower() for o in c["excludeOrgs"]}
        self._only = {o.lower() for o in c["onlyOrgs"]}
        self._bots = {b.lower() for b in c["botLogins"]}

    def owned(self, repo: str) -> bool:
        if repo in self.repos:
            return True
        login = self.auth.login
        return bool(login) and repo.split("/", 1)[0].lower() == login.lower()

    def default_branch(self, repo: str):
        r = self.repos.get(repo)
        return r.get("defaultBranch") or None if r else None

    def _owner_allowed(self, owner: str) -> bool:
        owner = owner.lower()
        if owner in self._exclude:
            return False
        return not self._only or owner in self._only

    def visible(self, item: dict, meta: dict | None = None) -> bool:
        c = self.cfg
        kind = item["kind"]
        if c["levels"].get(kind) == "off":
            return False
        repo = (item.get("repo") or "").lower()
        if repo:
            if repo in self._muted:
                return False
            if kind in CI_KINDS and repo in self._muted_ci:
                return False
            if not self._owner_allowed(repo.split("/", 1)[0]):
                return False
        actor = (item.get("actor") or "").lower()
        if c["ignoreBots"] and actor and actor in self._bots:
            return False
        if c["ignoreDrafts"]:
            if meta and meta.get("draft"):
                return False
            if item.get("number") and kind not in ("milestone",) and f"{repo}#{item['number']}" in self.drafts:
                return False
        return True

    @staticmethod
    def _hidden(item: dict, hidden: dict, now_ms: int) -> bool:
        h = hidden.get(item["key"])
        if not h:
            return False
        if h["until"] and now_ms >= h["until"]:
            return False
        return not item.get("updatedAt", 0) > h["updated_at"]

    # ================================================================ scheduling

    def interval(self, name: str) -> float:
        if name == "notifications":
            return float(max(self.cfg["pollIntervalSec"], self.client.poll_interval))
        base = BASE_INTERVAL[name]
        if self.panel_open and name in ("prs", "ci"):
            base = FAST_INTERVAL
        if self.client.low_budget():
            base *= 4
        return float(base)

    def due(self, name: str) -> float:
        st = self.src[name]
        if st.failures and st.backoff_until > self.clock():
            return st.backoff_until  # an active error backoff beats forced (refresh, unlock)
        if st.forced:
            return 0.0
        if st.failures:
            return st.backoff_until
        if not st.last_run:
            return 0.0
        return st.last_run + self.interval(name)

    def next_wake_in(self) -> float:
        now = self.clock()
        if self.lockout or not self.started:
            return MAX_WAKE
        cands = []
        if not self.locked:
            b = self.client.blocked()
            if not self.auth.has_token():
                cands.append(self.last_auth_try + AUTH_RETRY)
            elif b:
                # nothing can run before the block lifts (forced sources would
                # otherwise look due "now" and spin the worker)
                cands.append(b + 0.5)
            elif self.offline:
                cands.append(self.offline_retry_at)
            elif self.account_retry_at > now:
                cands.append(self.account_retry_at)
            else:
                cands += [self.due(s) for s in SOURCE_ORDER]
                # CI flap pendings are released by the poll that re-checks
                # them: ci_fast_due (runs) or the notifications cadence.
                with self.lock:
                    cands += list(self.ci_fast_due.values())
        t = self.policy.next_timer(self.cfg) if self.verified_account() else None  # see _housekeeping
        if t is not None:
            cands.append(now + t)
        if self.snoozed_until > now:
            cands.append(self.snoozed_until)
        nxt = min(cands) if cands else now + MAX_WAKE
        return max(0.2, min(MAX_WAKE, nxt - now))

    # ================================================================ tick

    def _check_clock(self) -> None:
        """Wall clock stepped backwards (NTP, manual change): shift every
        scheduling timestamp by the same amount so nothing stalls for the
        size of the jump. Suspend/resume moves wall time forward relative to
        the monotonic clock, which only makes sources due, so it is ignored."""
        wall, mono = self.clock(), self.mono()
        ref, self._clock_ref = self._clock_ref, (wall, mono)
        if ref is None:
            return
        skew = (wall - ref[0]) - (mono - ref[1])
        if skew >= -CLOCK_JUMP_SEC:
            return
        self.log.warning("wall clock moved back %.0f s; rescheduling", -skew)
        for st in self.src.values():
            if st.last_run:
                st.last_run += skew
            if st.backoff_until:
                st.backoff_until += skew
        if self.offline_retry_at:
            self.offline_retry_at += skew
        if self.last_auth_try:
            self.last_auth_try += skew
        with self.lock:
            # ci_last_poll / ci_fast_due are also written by the reader and
            # action threads (cmd_refresh, _poll_repo_soon)
            self.ci_last_poll = {r: (t + skew if t else t) for r, t in list(self.ci_last_poll.items())}
            self.ci_fast_due = {r: t + skew for r, t in list(self.ci_fast_due.items())}
        for p in self.pending.values():
            p["due"] += skew  # CI flap holds would otherwise wait out the jump
        skew_ms = int(skew * 1000)
        try:
            last = int(self.store.kv_get("star_digest_at", 0) or 0)
            if last:
                self.store.kv_set("star_digest_at", last + skew_ms)
            self.store.held_shift(skew_ms)
        except Exception as e:
            self.log.warning("clock shift of held state failed: %s", e)
        self.client.clamp_block(wall + 6 * 3600)

    def tick(self) -> None:
        if self.lockout or not self.started:
            return
        self._check_clock()
        now = self.clock()
        self._housekeeping(now)
        if self.locked:
            self.on_change()
            return
        events: list = []
        if not self.auth.has_token():
            if now - self.last_auth_try >= AUTH_RETRY or self.auth.state == "checking":
                self.last_auth_try = now
                self.auth.load()
            if not self.auth.has_token():
                events += self._system_check(now)
                self._finish(events, False)
                return
        if self.client.blocked():
            self.on_change()
            return
        if self.offline and now < self.offline_retry_at:
            return
        if now - self.last_token_check >= TOKEN_RECHECK:
            self.last_token_check = now
            self.auth.load()
            if not self.auth.has_token():
                self.on_change()
                return
        if not self._account_checked(now):
            return
        # Everything fetched from here on is bound to the account just
        # verified: if the token changes mid-sync, nothing more is fetched
        # (AccountChanged) and the next tick checks the new account first.
        with self.client.bound(self.verified_fp):
            self._sync(now, events)

    def _sync(self, now: float, events: list) -> None:
        due = [s for s in SOURCE_ORDER if self.due(s) <= now]
        if self.offline:
            # cheap probe first: a conditional GET of /notifications (304 is free)
            due = ["notifications"] + [s for s in due if s != "notifications"]
        with self.lock:
            fast_dues = list(self.ci_fast_due.values())
        ci_fast = "ci" not in due and any(d <= now for d in fast_dues)
        if not due and not ci_fast:
            events += self._system_check(now)
            self._finish(events, False)
            return

        gap = self.last_sync_at > 0 and int(now * 1000) - self.last_sync_at > DAY_MS
        was_offline = self.offline
        self.syncing = True
        self.on_change()
        try:
            if ci_fast:
                try:
                    events += self._run_ci(now, fast_only=True)
                except (Offline, RateLimited, AuthFailed, NoToken) as e:
                    self._interrupt(e, now)
                    due = []
                except Exception as e:
                    if not isinstance(e, ApiError):
                        self.log.exception("ci fast poll crashed")
                    else:
                        self.log.info("ci fast poll failed: %s", e)
                    # never leave an overdue entry behind: it would spin the worker
                    for r, d in list(self.ci_fast_due.items()):
                        if d <= now:
                            self.ci_fast_due[r] = now + FAST_INTERVAL
            for name in due:
                st = self.src[name]
                st.forced = False
                st.last_run = now
                try:
                    events += getattr(self, "_run_" + name)(now)
                except (Offline, RateLimited, AuthFailed, NoToken) as e:
                    st.last_run = 0.0 if not st.last_ok else st.last_run
                    st.forced = True  # retry as soon as the condition clears
                    self._interrupt(e, now)
                    break
                except Exception as e:  # ApiError and unexpected bugs alike
                    if not isinstance(e, ApiError):
                        self.log.exception("source %s crashed", name)
                    self._source_failed(name, e, now)
                    continue
                st.failures = 0
                st.status = "ok"
                st.error = ""
                st.last_ok = now
                st.backoff_until = 0.0
                if self.offline:
                    self.offline = False
                    self.offline_error = ""
                    self.log.info("back online")
                if name == "notifications":
                    self.auth.set_missing("notifications", None)
        finally:
            self.syncing = False
            if was_offline and self.offline and self.offline_retry_at <= now:
                # nothing got through (e.g. TLS broken by a captive portal):
                # probe again after OFFLINE_RETRY, never on every tick
                self.offline_retry_at = now + OFFLINE_RETRY
        events += self._system_check(now)
        self._finish(events, gap)

    # ---------------------------------------------------------------- account

    def _account_checked(self, now: float) -> bool:
        """True when the current token is known to belong to the account the
        stored data came from. A new token is checked with GET /user first;
        if it is another account, everything from the old one is dropped
        before anything is fetched with the new token."""
        fp = self.auth.fingerprint()
        if not fp or fp == self.verified_fp:
            return True
        if now < self.account_retry_at:
            return False
        try:
            # never answer this from a cached response of another token
            self.store.clear_http_cache()
            # bound to the token being checked: if it changes again before
            # the request goes out, the answer would be about another token
            # (AccountChanged, retried later) instead of recorded for this one
            res = self.client.request("GET", API + "/user", account=fp)
            data = res.data if isinstance(res.data, dict) else {}
            login = clean_login(data.get("login"))
            if not login:
                raise ApiError("GET /user returned no usable login")
        except (Offline, RateLimited, AuthFailed, NoToken) as e:
            self._interrupt(e, now)
            self.account_retry_at = now + ACCOUNT_RETRY
            self.on_change()
            return False
        except Exception as e:
            self.log.info("account check failed: %s", logsetup.scrub(str(e) if isinstance(e, ApiError) else type(e).__name__))
            self.account_retry_at = now + ACCOUNT_RETRY
            self.on_change()
            return False
        self.account_retry_at = 0.0
        # one step under the lock, so a command checking the account
        # (Daemon._queue_action) sees either the old account or the new one
        with self.lock:
            previous = self.auth.login
            if previous and previous.lower() != login.lower():
                self._reset_account()
            self._set_viewer(login, str(data.get("avatar_url") or ""))
            self.store.kv_set("token_fp", fp)
            self.verified_fp = fp
        if self.offline:
            self.offline = False
            self.offline_error = ""
        return True

    def _reset_account(self) -> None:
        self.log.info("GitHub account changed; cleared the previous account's data")
        with self.lock:
            self.account_epoch += 1
            self.store.reset_account()
            self.src = {name: SourceState() for name in SOURCE_ORDER}
            self._load_state()
            self.last_sync_at = 0
            self.on_account_reset()  # closes the previous account's cards
        self.on_change()

    def _interrupt(self, e: Exception, now: float) -> None:
        if isinstance(e, Offline):
            if not self.offline:
                self.log.warning("offline: %s", e)
            self.offline = True
            self.offline_error = str(e)
            self.offline_retry_at = now + OFFLINE_RETRY
        elif isinstance(e, RateLimited):
            self.log.warning("rate limited until %s", time.strftime("%H:%M:%S", time.localtime(e.until)))
        else:
            self.log.warning("auth problem: %s", e)

    def _source_failed(self, name: str, e: Exception, now: float) -> None:
        st = self.src[name]
        st.failures += 1
        st.status = "error"
        st.error = clean_text(logsetup.scrub(str(e) if isinstance(e, ApiError) else type(e).__name__), 200)
        st.backoff_until = now + backoff_delay(st.failures)
        if self.offline and isinstance(e, ApiError) and e.status:
            # GitHub answered (5xx, 4xx): the network is up, so plain error
            # backoff applies instead of the offline probe
            self.offline = False
            self.offline_error = ""
            self.log.info("back online (HTTP %s)", e.status)
        if name == "notifications" and isinstance(e, Forbidden):
            self.auth.set_missing("notifications", "notifications")
        self.log.warning("source %s failed (%d): %s", name, st.failures, st.error)

    def _finish(self, events: list, gap: bool) -> None:
        if events:
            payloads, outcomes = self.policy.process(events, self.cfg, self.snoozed_until, gap)
            changed = False
            for ev in events:
                if ev.ci_wfb and ev.kind in CI_FAILED_KINDS and outcomes.get(id(ev)) in ("emitted", "held"):
                    # the failure's own timestamp: only a strictly newer
                    # success on the same workflow+branch is a recovery
                    upd = int(ev.item.get("updatedAt") or 0)
                    self.ci_emitted[ev.ci_wfb] = max(upd, int(self.ci_emitted.get(ev.ci_wfb) or 0))
                    changed = True
            if changed:
                if len(self.ci_emitted) > 500:
                    keep = sorted(self.ci_emitted.items(), key=lambda kv: kv[1])[-500:]
                    self.ci_emitted = dict(keep)
                self.store.kv_set("ci_emitted", self.ci_emitted)
            for p in payloads:
                self._notify(p)
        self.on_change()

    def _notify(self, payload: dict) -> None:
        """Emit a desktop-notification payload tagged with the account it is
        about: the verified login, or "" when there is none (signed out, or a
        new token not checked yet). The shell keeps that login on the
        notification's buttons and sends it back with any action, so a card
        or a queued notification from before an account switch can never act
        on the new account, and one tagged "" can't act on any.

        Unless the user turned on notificationDetails, the items lose every
        field that names a repository, person or title before they leave the
        backend, so the card can only say what kind of event it was. A card
        can outlive an account switch on screen (the notification service
        keeps a visible card while its list is open or Do Not Disturb is on,
        and a sender can't remove it then), so by default there is nothing of
        the previous account on it to show."""
        details = self.cfg["notificationDetails"] is True
        out = dict(payload, account=self.auth.login if self.verified_account() else "", details=details)
        if not details:
            out["items"] = [_card_item(it) for it in payload.get("items") or []]
        self.on_notify(out)

    def _housekeeping(self, now: float) -> None:
        if self.snoozed_until and now >= self.snoozed_until:
            self.snoozed_until = 0.0
            self.store.kv_set("snoozed_until", 0)
        # Held notifications (away release, star digest) are the stored
        # account's items: released only while the current token is verified
        # to be that account. After a gh switch they wait, and are dropped
        # with the rest of its data if the new token is another account.
        if self.verified_account():
            for p in self.policy.housekeeping(self.cfg, self.snoozed_until, relevant=self._relevant):
                self._notify(p)
        day = self._day(now)
        if day != self.last_housekeeping_day:
            self.last_housekeeping_day = day
            now_ms = int(now * 1000)
            try:
                self.store.hidden_prune(now_ms)
                self.store.cache_prune(now_ms - 30 * DAY_MS)
                self.store.snapshot_prune(self._day(now - 60 * 86400))
            except Exception as e:
                self.log.warning("housekeeping failed: %s", e)
        self.on_change()

    def _relevant(self, item: dict) -> bool:
        if item.get("kind") == "system":
            return True
        hidden = self.store.hidden_all()
        return self.visible(item) and not self._hidden(item, hidden, int(self.clock() * 1000))

    def _day(self, ts: float) -> str:
        return time.strftime("%Y-%m-%d", self.localtime(ts))

    # ================================================================ system

    def _system_check(self, now: float) -> list:
        conds = {}
        if self.auth.state in ("signed_out", "no_token"):
            conds["signed_out"] = ("Signed out of GitHub", "https://github.com/login")
        for feature, scope in sorted(self.auth.missing.items()):
            conds[f"missing_scope:{feature}"] = (
                f"Missing GitHub scope {scope} for {feature}", "https://github.com/settings/tokens")
        if self.src["notifications"].failures >= FAIL_ALERT:
            conds["sync_failing"] = ("GitHub sync keeps failing", "https://github.com/notifications")
        now_ms = int(now * 1000)
        events = []
        changed = False
        for cond, (title, url) in conds.items():
            if cond in self.system_active:
                continue
            self.system_active[cond] = now_ms
            changed = True
            item = make_item("system", f"system:{cond}", title=title, detail=cond, url=url, updated=now_ms)
            events.append(Event("system", item, [f"system:{cond}:{now_ms}"], source="system"))
        for cond in list(self.system_active):
            if cond not in conds:
                del self.system_active[cond]
                changed = True
        if changed:
            self.store.kv_set("system_active", self.system_active)
        return events

    # ================================================================ sources

    def _ci_repo_list(self, now: float) -> list:
        cutoff = int(now * 1000) - self.cfg["ciRepoActivityDays"] * DAY_MS
        out = []
        for r in sorted(self.repos.values(), key=lambda r: -r.get("pushedAt", 0)):
            name = r["name"]
            low = name.lower()
            if r.get("archived") or r.get("pushedAt", 0) < cutoff:
                continue
            if low in self._muted or low in self._muted_ci or not self._owner_allowed(low.split("/", 1)[0]):
                continue
            out.append(name)
        return out

    def _ci_polled_set(self, now: float) -> set:
        return {r.lower() for r in self._ci_repo_list(now)}

    # ---------------------------------------------------------------- A

    def _run_notifications(self, now: float) -> list:
        threads = notifications.fetch(self.client, self.store)
        now_ms = int(now * 1000)
        baseline = not self.store.baseline_done("notifications")
        polled = self._ci_polled_set(now)
        recs, ci_other, succeeded = {}, [], {}
        for t in threads:
            rec = notifications.classify(t, self.owned, self.default_branch)
            if rec is None:
                continue
            meta = rec["meta"]
            if meta["ci_state"]:
                if rec["repo"].lower() in polled:
                    continue  # the Actions source is authoritative for polled repos
                if rec["item"] is None:
                    ci_other.append(rec)
                    if meta["ci_state"] == "success":
                        succeeded[meta["wfb"]] = max(succeeded.get(meta["wfb"], 0), rec["updated"])
                    continue
                if (rec["item"]["kind"] == "ci_failed_pr" and rec["updated"] < now_ms - CI_PR_RECENT_MS
                        and not self._pr_head(rec["repo"], rec["repo"], meta.get("branch", ""))):
                    continue  # stale failure on a branch without an open PR of yours
            recs[rec["item"]["key"]] = rec
        # A failure thread whose workflow+branch has a newer success thread is
        # resolved: no list item, and its event is only recorded as seen (so a
        # flap cancelled here is not emitted by a later poll either).
        superseded = [r for r in recs.values()
                      if r["item"]["kind"] in CI_FAILED_KINDS and succeeded.get(r["meta"]["wfb"], 0) >= r["updated"]]
        for r in superseded:
            del recs[r["item"]["key"]]

        # author (+draft) of newly opened issues/PRs, for bot/draft filters
        if not baseline:
            cands = [
                r for r in recs.values()
                if r["item"]["kind"] in ("issue_opened", "pr_opened") and str(r["thread_id"]) not in self.thread_actors
                and r["item"]["number"]
            ]
            if cands:
                seen = self.store.seen_get(self._notif_event_key(r) for r in cands)
                for r in [r for r in cands if self._notif_event_key(r) not in seen][:10]:
                    try:
                        actor, draft = notifications.enrich(
                            self.client, r["repo"], r["meta"]["stype"], r["item"]["number"])
                    except (Offline, RateLimited, AuthFailed, NoToken):
                        raise
                    except (NotFound, Forbidden):
                        actor, draft = "", None  # permanent: do not ask again
                    except ApiError as e:
                        # transient (5xx, bad JSON, ...): keep the item un-enriched
                        # and try again next sync; never fail the whole source
                        self.log.info("enrich %s#%s failed: %s", r["repo"], r["item"]["number"], e)
                        continue
                    self.thread_actors[str(r["thread_id"])] = {"a": actor, "d": draft}
        live = {str(r["thread_id"]) for r in recs.values()}
        self.thread_actors = {k: v for k, v in self.thread_actors.items() if k in live}
        self.store.kv_set("thread_actors", self.thread_actors)
        for r in recs.values():
            ta = self.thread_actors.get(str(r["thread_id"]))
            if ta:
                r["item"]["actor"] = ta.get("a") or ""
                r["meta"]["draft"] = ta.get("d")

        events = []
        for r in recs.values():
            item, meta = r["item"], r["meta"]
            kind = item["kind"]
            soft = []
            if kind in ("review_requested", "assign") and item["number"]:
                soft = [f"{kind}:{item['repo'].lower()}#{item['number']}"]
            ev = Event(kind, dict(item), [self._notif_event_key(r)], soft, "notifications",
                       baseline=baseline or not self.visible(item, meta))
            if kind in CI_FAILED_KINDS:
                ev.ci_wfb = meta["wfb"]
                if (not ev.baseline and ev.keys[0] not in self.pending
                        and not self.store.seen_get(ev.keys[:1])):
                    due = self._flap_due(r["updated"], now)
                    if now < due:
                        self.pending[ev.keys[0]] = {
                            "event": ev, "due": due, "check": ("notif", r["thread_id"], meta["thread_updated"])}
                        continue
                elif ev.keys[0] in self.pending:
                    continue
            events.append(ev)

        for r in superseded:
            events.append(Event(r["item"]["kind"], dict(r["item"]), [self._notif_event_key(r)],
                                source="notifications", baseline=True))
        for r in ci_other:
            meta = r["meta"]
            if meta["ci_state"] == "success" and self._recovers(meta["wfb"], r["updated"]):
                del self.ci_emitted[meta["wfb"]]
                self.store.kv_set("ci_emitted", self.ci_emitted)
                item = make_item(
                    "ci_recovered", f"recovered:notif:{r['thread_id']}", repo=r["repo"],
                    title=clean_text(r.get("title") or meta.get("workflow") or ""),
                    detail=" · ".join(x for x in (meta.get("workflow"), meta.get("branch")) if x),
                    url=actions_url(r["repo"]), updated=r["updated"], thread_id=r["thread_id"])
                self._ci_recent_add(item)
                events.append(Event("ci_recovered", item, [f"recovered:notif:{r['thread_id']}:{meta['thread_updated']}"],
                                    source="notifications", baseline=baseline or not self.visible(item)))

        for k, p in list(self.pending.items()):
            if p["check"][0] != "notif":
                continue
            cur = recs.get(f"notif:{p['check'][1]}")
            if cur is None or cur["meta"]["thread_updated"] != p["check"][2]:
                del self.pending[k]  # gone, changed, or superseded by a success (flap)
            elif now >= p["due"]:
                del self.pending[k]
                events.append(p["event"])

        with self.lock:
            self.threads = threads
            self.notif_recs = recs
        self.last_sync_at = now_ms
        self.store.kv_set("last_sync_at", now_ms)
        if baseline:
            self.store.baseline_mark("notifications", now_ms)
        return events

    def _recovers(self, wfb: str, success_updated_ms) -> bool:
        """A success recovers an emitted failure only if it is newer than it
        (an older success thread that is still unread is not a recovery)."""
        if wfb not in self.ci_emitted:
            return False
        try:
            failed_at = int(self.ci_emitted[wfb] or 0)
        except (TypeError, ValueError):
            failed_at = 0
        return int(success_updated_ms or 0) > failed_at

    @staticmethod
    def _flap_due(updated_ms: int, now: float) -> float:
        # capped at now + window: a local clock behind GitHub's must not hold
        # a failure (and the worker's fast polling) for the size of the skew
        return min(updated_ms / 1000 + FLAP_SEC, now + FLAP_SEC)

    def _pr_head(self, repo: str, head_repo: str, branch: str) -> bool:
        """branch (of head_repo) is the head of one of the user's open PRs on repo."""
        return bool(branch) and (repo.lower(), (head_repo or repo).lower(), branch) in self.pr_heads

    @staticmethod
    def _notif_event_key(rec) -> str:
        return f"notif:{rec['thread_id']}:{rec['meta']['thread_updated']}"

    # ---------------------------------------------------------------- D/E

    def _set_viewer(self, login: str, avatar: str) -> None:
        if login and (login != self.auth.login or (avatar and avatar != self.auth.avatar_url)):
            self.auth.login = login
            if avatar:
                self.auth.avatar_url = avatar
            self.store.kv_set("viewer", {"login": login, "avatarUrl": self.auth.avatar_url})

    def _run_prs(self, now: float) -> list:
        data = graphql.fetch_prs(self.client)
        self._set_viewer(data["login"], data["avatarUrl"])
        now_ms = int(now * 1000)
        baseline = not self.store.baseline_done("prs")
        polled = self._ci_polled_set(now)
        recs, drafts = {}, set()

        def add(kind, pr, key, url, actor=""):
            item = make_item(kind, key, repo=pr["repo"], number=pr["number"], title=pr["title"],
                             actor=actor, url=url, updated=pr["updatedAt"])
            recs[key] = _rec(item, draft=pr["draft"], owner=pr["repo"].split("/")[0])

        heads = set()
        for pr in data["mine"]:
            if pr.get("head"):
                heads.add((pr["repo"].lower(), (pr.get("headRepo") or pr["repo"]).lower(), pr["head"]))
            if pr["draft"]:
                drafts.add(f"{pr['repo'].lower()}#{pr['number']}")
            url = pull_url(pr["repo"], pr["number"])
            failing = pr["rollup"] in ("FAILURE", "ERROR")
            base = f"pr:{pr['repo']}#{pr['number']}"
            if pr["reviewDecision"] == "CHANGES_REQUESTED":
                add("changes_requested", pr, base + ":changes_requested", url)
            if pr["mergeable"] == "CONFLICTING":
                add("merge_conflict", pr, base + ":merge_conflict", url)
            if pr["reviewDecision"] == "APPROVED" and not failing:
                add("pr_approved", pr, base + ":pr_approved", url)
            if failing and pr["repo"].lower() not in polled:
                add("ci_failed_pr", pr, base + ":ci_failed_pr", url)
        for pr in data["review"]:
            if pr["draft"]:
                drafts.add(f"{pr['repo'].lower()}#{pr['number']}")
            add("review_requested", pr, f"review:{pr['repo']}#{pr['number']}",
                pull_url(pr["repo"], pr["number"]), pr["author"])
        for pr in data["assigned"]:
            if pr.get("draft") and pr["type"] == "PullRequest":
                drafts.add(f"{pr['repo'].lower()}#{pr['number']}")
            url = pull_url(pr["repo"], pr["number"]) if pr["type"] == "PullRequest" else issue_url(pr["repo"], pr["number"])
            add("assign", pr, f"assigned:{pr['repo']}#{pr['number']}", url, pr["author"])

        prev = set(self.store.kv_get("present:prs", []) or [])
        events = []
        for key, r in recs.items():
            if key in prev:
                continue
            item = r["item"]
            soft = []
            if item["kind"] in ("review_requested", "assign"):
                soft = [f"{item['kind']}:{item['repo'].lower()}#{item['number']}"]
            events.append(Event(item["kind"], dict(item), [f"{key}:{item['updatedAt']}"], soft, "prs",
                                baseline=baseline or not self.visible(item, r["meta"])))
        self.store.kv_set("present:prs", sorted(recs))
        if heads != self.pr_heads:
            self.store.kv_set("pr_heads", sorted(list(h) for h in heads))
        with self.lock:
            self.pr_recs = recs
            self.drafts = drafts
            self.pr_heads = heads
            self._persist_prs()
        if baseline:
            self.store.baseline_mark("prs", now_ms)
        return events

    # ---------------------------------------------------------------- F/G

    def _run_repos(self, now: float) -> list:
        data = graphql.fetch_repos(self.client)
        if not data["login"]:
            raise ApiError("repository query returned no viewer")
        self._set_viewer(data["login"], data["avatarUrl"])
        now_ms = int(now * 1000)
        repos = {r["name"]: r for r in data["repos"]}
        baseline = not self.store.baseline_done("repos")
        prev = self.store.kv_get("repo_counts", {}) or {}
        star_up, fork_up, events = [], [], []
        for name, r in repos.items():
            p = prev.get(name)
            if not isinstance(p, list) or len(p) != 2:
                continue  # first time we see this repo: baseline silently
            if r["stars"] > p[0]:
                star_up.append(name)
            if r["forks"] > p[1]:
                fork_up.append(name)
            crossed = [t for t in MILESTONES if p[0] < t <= r["stars"]]
            if crossed:
                for t in crossed:
                    top = t == max(crossed)
                    item = make_item("milestone", f"milestone:{name}:{t}", repo=name, number=t, title=name,
                                     detail=str(t), url=stargazers_url(name), updated=now_ms)
                    ev = Event("milestone", item, [f"milestone:{name}:{t}"], source="repos",
                               baseline=baseline or not top or not self.visible(item))
                    events.append(ev)
                    if top and not baseline:
                        self._activity_add(item)
        people = {}
        if not baseline and (star_up or fork_up):
            people = graphql.fetch_new_people(self.client, star_up, fork_up)
        for name in star_up:
            delta = min(10, repos[name]["stars"] - prev[name][0])
            gazers = sorted(people.get(name, {}).get("stars", []), key=lambda x: -x[1])
            for i, (login, ts) in enumerate(gazers):
                item = make_item("star", f"star:{name}:{login.lower()}", repo=name, title=name, actor=login,
                                 url=user_url(login), updated=ts or now_ms)
                fresh = i < delta
                events.append(Event("star", item, [item["key"]], source="repos",
                                    baseline=not fresh or not self.visible(item)))
                if fresh:
                    self._activity_add(item)
        for name in fork_up:
            delta = min(10, repos[name]["forks"] - prev[name][1])
            forks_ = sorted(people.get(name, {}).get("forks", []), key=lambda x: -x[2])
            for i, (fname, owner, ts) in enumerate(forks_):
                item = make_item("fork", f"fork:{name}:{fname.lower()}", repo=name, title=fname, actor=owner,
                                 url=repo_url(fname), updated=ts or now_ms)
                fresh = i < delta
                events.append(Event("fork", item, [item["key"]], source="repos",
                                    baseline=not fresh or not self.visible(item)))
                if fresh:
                    self._activity_add(item)

        day = self._day(now)
        self.store.snapshot_put([(n, r["stars"], r["forks"]) for n, r in repos.items()], day)
        self._history_put("stars", sum(r["stars"] for r in repos.values()), day)
        self._history_put("forks", sum(r["forks"] for r in repos.values()), day)
        if isinstance(data["followers"], int):
            self.followers_count = data["followers"]
            self.store.kv_set("followers_count", self.followers_count)
            self._history_put("followers", self.followers_count, day)
        self.store.kv_set("repo_counts", {n: [r["stars"], r["forks"]] for n, r in repos.items()})
        self.store.kv_set("repos", list(repos.values()))
        with self.lock:
            self.repos = repos
            for gone in [k for k in self.ci_status if k not in repos]:
                self.ci_status.pop(gone, None)
        if baseline:
            self.store.baseline_mark("repos", now_ms)
        return events

    # ---------------------------------------------------------------- B/C

    def _ci_hot(self, repo: str, now_ms: int) -> bool:
        """Polled at the normal CI cadence: pushed in the last 24 h, running
        workflows (ci_fast_due) or a pending flap check."""
        if repo in self.ci_fast_due:
            return True
        if self.repos.get(repo, {}).get("pushedAt", 0) >= now_ms - CI_HOT_MS:
            return True
        return any(p["check"][0] == "run" and p["check"][1] == repo for p in self.pending.values())

    def _run_ci(self, now: float, fast_only: bool = False) -> list:
        now_ms = int(now * 1000)
        if not self.repos:
            self.ci_fast_due.clear()
            self._drop_run_pending(lambda repo: True)
            return []
        repo_list = self._ci_repo_list(now)
        allowed = set(repo_list)
        # a repo that is no longer polled (muted, archived, inactive) must not
        # keep a flap check alive: nothing would ever release it
        self._drop_run_pending(lambda repo: repo not in allowed)
        to_poll = []
        if not fast_only:
            # tiered: hot repos every CI run, warm ones at most every 15 min
            due = [r for r in repo_list
                   if self._ci_hot(r, now_ms) or now - self.ci_last_poll.get(r, 0.0) >= CI_WARM_SEC]
            to_poll = sorted(due, key=lambda r: self.ci_last_poll.get(r, 0.0))[:CI_CAP]
        for r, d in list(self.ci_fast_due.items()):
            if r not in allowed:
                self.ci_fast_due.pop(r, None)
            elif d <= now and r not in to_poll:
                to_poll.append(r)
        login = self.auth.login
        baseline_src = not self.store.baseline_done("ci")
        known = set(self.store.kv_get("ci_known_repos", []) or [])
        can_rerun = self.auth.has_scope("repo", "workflow")
        deploy_checks = 0
        events = []
        for repo in to_poll:
            try:
                runs = actions.fetch_runs(self.client, repo)
            except (Offline, RateLimited, AuthFailed, NoToken):
                raise
            except ApiError as e:
                # one broken repo must not stall the others (nor stay overdue)
                self.log.info("ci: %s skipped: %s", repo, e)
                self.ci_last_poll[repo] = now
                if self.ci_fast_due.get(repo, now + 1) <= now:
                    self.ci_fast_due[repo] = now + FAST_INTERVAL
                continue
            self.ci_last_poll[repo] = now
            info = actions.analyse(
                repo, runs, self.default_branch(repo) or "",
                relevant=lambda run, repo=repo: actions.failure_relevance(
                    repo, run, self._pr_head, login, now_ms, CI_PR_RECENT_MS),
                now_ms=now_ms)
            repo_baseline = baseline_src or repo.lower() not in known
            recs = {}
            for wfb, run in info["newest"].items():
                st, concl, rid = run["status"], run["conclusion"], run["id"]
                common = dict(repo=repo, title=run["title"] or run["name"], actor=run["actor"],
                              detail=actions.detail_for(run), url=run_url(repo, rid), updated=run["updated"],
                              run_id=rid)
                if st == "completed" and concl in actions.FAILED:
                    if not run["relevant"]:
                        continue  # stale branch/tag without an open PR: not "needs you"
                    kind = "ci_failed_default" if run["is_default"] else "ci_failed_pr"
                    item = make_item(kind, f"run:{rid}", can_rerun=can_rerun, **common)
                    recs[item["key"]] = _rec(item, attempt=run["attempt"], wfb=wfb, until=run["until"])
                    ev = Event(kind, dict(item), [f"run:{rid}:{run['attempt']}:{concl}"], source="ci", ci_wfb=wfb,
                               baseline=repo_baseline or not self.visible(item))
                    if ev.baseline or (ev.keys[0] not in self.pending and self.store.seen_get(ev.keys[:1])):
                        events.append(ev)  # already handled: no flap hold / fast polling
                    elif ev.keys[0] not in self.pending:
                        due = self._flap_due(run["updated"], now)
                        if now >= due:
                            events.append(ev)
                        else:
                            self.pending[ev.keys[0]] = {"event": ev, "due": due,
                                                        "check": ("run", repo, rid, run["attempt"])}
                            self.ci_fast_due[repo] = min(self.ci_fast_due.get(repo, due + 1), due + 1)
                elif st == "action_required" or concl == "action_required":
                    item = make_item("workflow_approval", f"run:{rid}", can_approve=True, **common)
                    recs[item["key"]] = _rec(item, attempt=run["attempt"], wfb=wfb)
                    events.append(Event("workflow_approval", dict(item), [f"approval:{rid}:{run['attempt']}"],
                                        source="ci", baseline=repo_baseline or not self.visible(item)))
                elif st == "waiting":
                    ok = self.deploy_cache.get(rid)
                    if ok is None and deploy_checks < 5:
                        deploy_checks += 1
                        ok = actions.can_approve_deployment(self.client, repo, rid)
                        self.deploy_cache[rid] = ok
                    if ok:
                        item = make_item("deployment_approval", f"run:{rid}", **common)
                        recs[item["key"]] = _rec(item, attempt=run["attempt"], wfb=wfb)
                        events.append(Event("deployment_approval", dict(item), [f"deploy:{rid}:{run['attempt']}"],
                                            source="ci", baseline=repo_baseline or not self.visible(item)))
                elif st == "completed" and concl == "success" and self._recovers(wfb, run["updated"]):
                    del self.ci_emitted[wfb]
                    self.store.kv_set("ci_emitted", self.ci_emitted)
                    item = make_item("ci_recovered", f"recovered:{rid}", **common)
                    self._ci_recent_add(item)
                    events.append(Event("ci_recovered", dict(item), [f"recovered:{rid}:{run['attempt']}"],
                                        source="ci", baseline=repo_baseline or not self.visible(item)))
            has_pending = False
            for k, p in list(self.pending.items()):
                chk = p["check"]
                if chk[0] != "run" or chk[1] != repo:
                    continue
                cur = recs.get(f"run:{chk[2]}")
                if cur is None or cur["meta"]["attempt"] != chk[3] or cur["item"]["kind"] not in CI_FAILED_KINDS:
                    del self.pending[k]  # re-run or recovered within the flap window
                elif now >= p["due"]:
                    del self.pending[k]
                    events.append(p["event"])
                else:
                    has_pending = True
            with self.lock:
                self.ci_recs[repo] = recs
                self.ci_status[repo] = info["status"]
            if info["running"]:
                self.ci_fast_due[repo] = now + FAST_INTERVAL
            elif has_pending:
                self.ci_fast_due[repo] = min(p["due"] + 1 for p in self.pending.values()
                                             if p["check"][0] == "run" and p["check"][1] == repo)
            else:
                self.ci_fast_due.pop(repo, None)
            known.add(repo.lower())
        with self.lock:
            for gone in [r for r in self.ci_recs if r not in allowed]:
                self.ci_recs.pop(gone, None)
            if to_poll:
                self._persist_ci()
        if len(self.deploy_cache) > 200:
            self.deploy_cache.clear()
        self.store.kv_set("ci_known_repos", sorted(known))
        if baseline_src and not fast_only:
            self.store.baseline_mark("ci", now_ms)
        return events

    def _drop_run_pending(self, pred) -> None:
        for k, p in list(self.pending.items()):
            if p["check"][0] == "run" and pred(p["check"][1]):
                del self.pending[k]

    def _ci_recent_add(self, item: dict) -> None:
        cutoff = int(self.clock() * 1000) - DAY_MS
        lst = [r for r in self.ci_recent if r["item"]["key"] != item["key"] and r["item"]["updatedAt"] >= cutoff]
        lst.append(_rec(item))
        self.ci_recent = sorted(lst, key=lambda r: -r["item"]["updatedAt"])[:20]
        self.store.kv_set("ci_recent", self.ci_recent)

    # ---------------------------------------------------------------- H

    def _run_release(self, now: float) -> list:
        """Remember the newest release when it is newer than this copy."""
        try:
            res = self.client.get(RELEASE_URL)
        except (NotFound, Forbidden):
            data = None  # no release published yet
        else:
            data = res.data if isinstance(res.data, dict) else None
        update = None
        if data and not data.get("draft") and not data.get("prerelease"):
            update = self._valid_update({"version": str(data.get("tag_name", "")).lstrip("v"),
                                         "url": data.get("html_url", "")})
        if update != self.update:
            self.update = update
            self.store.kv_set("update", update)
        return []

    @staticmethod
    def _valid_update(rec):
        if not isinstance(rec, dict):
            return None
        ver = parse_version(rec.get("version"))
        url = rec.get("url")
        if not ver or ver <= parse_version(VERSION) or not is_github_url(url):
            return None
        return {"version": "%d.%d.%d" % ver, "url": url}

    def _run_sponsors(self, now: float) -> list:
        data = graphql.fetch_sponsors(self.client)
        now_ms = int(now * 1000)
        if not data["available"]:
            self.sponsors_available = False
            self.auth.set_missing("sponsors", "read:user")
            return []
        self.sponsors_available = True
        self.auth.set_missing("sponsors", None)
        self.sponsors_count = data["count"]
        self.store.kv_set("sponsors_count", self.sponsors_count)
        self._history_put("sponsors", self.sponsors_count, self._day(now))
        baseline = not self.store.baseline_done("sponsors")
        events = []
        for a in data["activities"]:
            key = f"sponsor:{a['action']}:{a['login'].lower()}:{a['timestamp']}"
            item = make_item(a["kind"], key, title=a["login"], actor=a["login"], detail=a["detail"],
                             url=user_url(a["login"]), updated=a["ts"])
            events.append(Event(a["kind"], item, [key], source="sponsors",
                                baseline=baseline or not self.visible(item)))
            self._activity_add(item)
        if baseline:
            self.store.baseline_mark("sponsors", now_ms)
        return events

    # ---------------------------------------------------------------- I

    def _run_followers(self, now: float) -> list:
        logins, complete = followers.fetch(
            self.client, self.followers_count if isinstance(self.followers_count, int) else None,
            store=self.store)
        now_ms = int(now * 1000)
        if not complete:
            # above the cap: no full set, so no diff and no follower events;
            # the next complete set is a silent baseline
            self.store.kv_set("followers_full", False)
            return []
        known = {x.lower() for x in self.store.followers_all()}
        # older versions stored only the first/last pages: re-baseline silently
        baseline = not self.store.baseline_done("followers") or not self.store.kv_get("followers_full", False)
        new = [x for x in logins if x.lower() not in known]
        self.store.followers_replace(logins, now_ms)
        self.store.kv_set("followers_full", True)
        events = []
        if not baseline:
            for login in new:
                key = f"follower:{login.lower()}"
                item = make_item("follower", key, title=login, actor=login, url=user_url(login), updated=now_ms)
                events.append(Event("follower", item, [key], source="followers", baseline=not self.visible(item)))
                self._activity_add(item)
        if not isinstance(self.followers_count, int):
            self._history_put("followers", len(logins), self._day(now))
        if baseline:
            self.store.baseline_mark("followers", now_ms)
        return events

    # ---------------------------------------------------------------- shared

    def _activity_add(self, item: dict) -> None:
        with self.lock:
            lst = [r for r in self.activity_log if r["item"]["key"] != item["key"]]
            lst.append(_rec(item))
            self.activity_log = sorted(lst, key=lambda r: -r["item"]["updatedAt"])[:100]
            self.store.kv_set("activity_log", self.activity_log)

    def _history_put(self, metric: str, value: int, day: str) -> None:
        hist = self.store.kv_get("history", {}) or {}
        series = hist.get(metric) if isinstance(hist.get(metric), dict) else {}
        series[day] = int(value)
        for d in sorted(series)[:-60]:
            series.pop(d, None)
        hist[metric] = series
        self.store.kv_set("history", hist)

    def _week_delta(self, hist: dict, metric: str, current: int, now: float) -> int:
        series = hist.get(metric) if isinstance(hist.get(metric), dict) else {}
        if not series:
            return 0
        target = self._day(now - 7 * 86400)
        older = [d for d in sorted(series) if d <= target]
        ref_day = older[-1] if older else min(series)
        return max(0, int(current) - int(series[ref_day]))

    # ================================================================ snapshot

    def _find(self, key: str):
        with self.lock:
            for coll in (self.notif_recs, self.pr_recs):
                if key in coll:
                    return coll[key]["item"]
            for recs in self.ci_recs.values():
                if key in recs:
                    return recs[key]["item"]
            for r in self.activity_log + self.ci_recent:
                if r["item"]["key"] == key:
                    return r["item"]
        return None

    def sync_public(self, now: float) -> dict:
        nsrc = self.src["notifications"]
        nxt = self.due("notifications") if self.started and not self.locked else 0
        out = {"state": "idle", "lastSyncAt": self.last_sync_at, "nextSyncAt": int(nxt * 1000) if nxt else 0,
               "error": "", "retryAt": 0}
        blocked = self.client.blocked()
        if self.lockout:
            out.update(state="error", error=self.lockout, nextSyncAt=0)
        elif blocked:
            reset = time.strftime("%H:%M", time.localtime(blocked))
            out.update(state="rate_limited", error=f"GitHub API rate limit reached; resets at {reset}",
                       retryAt=int(blocked * 1000))
        elif self.offline:
            out.update(state="offline", error=clean_text(self.offline_error, 200) or "offline",
                       retryAt=int(self.offline_retry_at * 1000))
        elif self.syncing:
            out["state"] = "syncing"
        elif nsrc.failures:
            out.update(state="error", error=nsrc.error, retryAt=int(nsrc.backoff_until * 1000))
        return out

    def snapshot(self) -> dict:
        with self.lock:
            now = self.clock()
            now_ms = int(now * 1000)
            hidden = self.store.hidden_all()

            def ok(rec):
                it = rec["item"]
                until = (rec.get("meta") or {}).get("until")
                return (
                    is_github_url(it["url"])
                    and not (until and now_ms >= until)
                    and self.visible(it, rec.get("meta"))
                    and not self._hidden(it, hidden, now_ms)
                )

            notif = [r for r in self.notif_recs.values()]
            seen_subjects = {(r["item"]["kind"], r["item"]["repo"].lower(), r["item"]["number"]) for r in notif}
            prs = [r for r in self.pr_recs.values()
                   if (r["item"]["kind"], r["item"]["repo"].lower(), r["item"]["number"]) not in seen_subjects]
            ci_all = [r for recs in self.ci_recs.values() for r in recs.values()]
            recent = [r for r in self.ci_recent if r["item"]["updatedAt"] >= now_ms - DAY_MS]

            inbox = [r["item"] for r in notif + prs if r["item"]["group"] in INBOX_GROUPS and ok(r)]
            inbox.sort(key=lambda it: -it["updatedAt"])
            ci = [r["item"] for r in notif + prs + ci_all + recent if r["item"]["group"] == "ci" and ok(r)]
            ci.sort(key=lambda it: (0 if it["severity"] == "error" or it["kind"] in APPROVAL_KINDS else 1,
                                    -it["updatedAt"]))
            activity = [r["item"] for r in notif + self.activity_log if r["item"]["group"] == "activity" and ok(r)]
            activity.sort(key=lambda it: -it["updatedAt"])
            inbox, ci, activity = (inbox[: LIST_CAPS["inbox"]], ci[: LIST_CAPS["ci"]],
                                   activity[: LIST_CAPS["activity"]])

            repos_sorted = sorted(self.repos.values(), key=lambda r: -r.get("pushedAt", 0))[: LIST_CAPS["repos"]]
            repos = [{
                "name": r["name"], "private": bool(r.get("private")), "archived": bool(r.get("archived")),
                "fork": bool(r.get("fork")), "stars": int(r.get("stars", 0)), "forks": int(r.get("forks", 0)),
                "openIssues": int(r.get("openIssues", 0)), "openPrs": int(r.get("openPrs", 0)),
                "pushedAt": int(r.get("pushedAt", 0)), "url": repo_url(r["name"]),
                "ci": self.ci_status.get(r["name"], "none"),
            } for r in repos_sorted]

            hist = self.store.kv_get("history", {}) or {}
            stars = sum(int(r.get("stars", 0)) for r in self.repos.values())
            forks = sum(int(r.get("forks", 0)) for r in self.repos.values())
            fol = self.followers_count if isinstance(self.followers_count, int) else 0
            stats = {
                "stars": stars, "starsWeek": self._week_delta(hist, "stars", stars, now),
                "forks": forks, "forksWeek": self._week_delta(hist, "forks", forks, now),
                "followers": fol, "followersWeek": self._week_delta(hist, "followers", fol, now),
                "sponsors": self.sponsors_count,
                "sponsorsWeek": self._week_delta(hist, "sponsors", self.sponsors_count, now),
                "sponsorsAvailable": bool(self.sponsors_available),
            }
            return {
                "protocol": PROTOCOL,
                "version": VERSION,
                "update": self.update,
                "auth": self.auth.public(),
                "sync": self.sync_public(now),
                "rate": self.client.rate_public(),
                "quiet": {
                    "snoozedUntil": int(self.snoozed_until * 1000) if self.snoozed_until > now else 0,
                    "quietHours": self.policy.in_quiet(self.cfg, now),
                    "locked": self.locked,
                },
                "counts": {
                    "needsYou": sum(1 for it in inbox if it["unread"]),
                    "ci": sum(1 for it in ci if it["severity"] == "error" or it["kind"] in APPROVAL_KINDS),
                    "ciDefaultFailing": any(it["kind"] == "ci_failed_default" for it in ci),
                    "activityNew": sum(1 for it in activity if it["updatedAt"] > self.activity_seen_at),
                },
                "inbox": inbox,
                "ci": ci,
                "activity": activity,
                "repos": repos,
                "stats": stats,
                "sparks": self._sparks(now),
                "activitySeenAt": self.activity_seen_at,
            }

    def _sparks(self, now: float) -> dict:
        top = sorted((r for r in self.repos.values() if r.get("stars", 0) >= 1),
                     key=lambda r: -r["stars"])[: LIST_CAPS["sparks"]]
        if not top:
            return {}
        days = [self._day(now - (29 - i) * 86400) for i in range(30)]
        names = {r["name"] for r in top}
        series: dict = {n: {} for n in names}
        for repo, day, stars, _forks in self.store.snapshot_since(days[0]):
            if repo in series:
                series[repo][day] = stars
        out = {}
        for r in top:
            s = series[r["name"]]
            known = [s[d] for d in days if d in s]
            last = known[0] if known else r["stars"]
            vals = []
            for d in days:
                if d in s:
                    last = s[d]
                vals.append(int(last))
            out[r["name"]] = vals
        return out

    # ================================================================ commands

    def cmd_set_config(self, raw: dict) -> None:
        with self.lock:
            had_details = self.cfg["notificationDetails"]
            self.cfg = normalize(raw)
            self._derive_cfg()
            self.started = True
            if had_details and not self.cfg["notificationDetails"]:
                # cards already on screen show what the user just turned off
                self.on_details_off()
        self.wake.set()
        self.on_change()

    def cmd_refresh(self, force: bool) -> dict:
        if self.lockout:
            return {"queued": False}
        blocked = self.client.blocked()
        if blocked:
            reset = time.strftime("%H:%M", time.localtime(blocked))
            raise CommandError("rate_limited", f"GitHub API rate limit reached; resets at {reset}")
        now = self.clock()
        queued = False
        # force (the refresh button): every source. Otherwise (sent whenever
        # the panel opens): only notifications + PRs, and only when their last
        # run is old enough. Neither ever skips an active error backoff; a
        # rate-limit block was refused above.
        names = SOURCE_ORDER if force else ("notifications", "prs")
        for name in names:
            st = self.src[name]
            if st.failures and st.backoff_until > now:
                continue
            if force:
                floor = 0.0
            elif name == "notifications":
                floor = float(max(REFRESH_MIN, self.client.poll_interval))  # X-Poll-Interval
            else:
                floor = float(REFRESH_MIN)
            if not st.last_run or st.last_run > now or now - st.last_run >= floor:
                st.forced = True
                queued = True
        if force:
            ci = self.src["ci"]
            if not (ci.failures and ci.backoff_until > now) and self.repos:
                with self.lock:
                    for repo in self._ci_repo_list(now)[:CI_CAP]:
                        self.ci_last_poll[repo] = 0.0
            self.last_auth_try = 0.0
            if self.offline:
                self.offline_retry_at = now
        if not self.auth.has_token():
            self.last_auth_try = 0.0
        self.wake.set()
        return {"queued": queued}

    def cmd_set_panel_open(self, is_open: bool) -> None:
        self.panel_open = is_open
        self.wake.set()

    def cmd_set_locked(self, locked: bool) -> None:
        was = self.locked
        self.locked = locked
        if was and not locked:
            for st in self.src.values():
                st.forced = True
            if self.offline:
                self.offline_retry_at = self.clock()
        self.wake.set()
        self.on_change()

    def _hide(self, key: str, until_ms: int) -> dict | None:
        item = self._find(key)
        now_ms = int(self.clock() * 1000)
        self.store.hide(key, until_ms, item["updatedAt"] if item else now_ms, now_ms)
        return item

    def cmd_snooze(self, key: str, minutes: int) -> None:
        self._hide(key, int((self.clock() + minutes * 60) * 1000))
        self.on_change()

    def cmd_snooze_all(self, minutes: int) -> dict:
        with self.lock:  # desktop_refusal reads it under the lock
            self.snoozed_until = self.clock() + minutes * 60 if minutes else 0.0
            self.store.kv_set("snoozed_until", self.snoozed_until)
        self.wake.set()
        self.on_change()
        return {"snoozedUntil": int(self.snoozed_until * 1000)}

    def cmd_dismiss(self, key: str) -> None:
        self._hide(key, 0)
        self.on_change()

    def cmd_mark_activity_seen(self, at: int | None = None) -> dict:
        now_ms = int(self.clock() * 1000)
        self.activity_seen_at = min(at, now_ms) if at else now_ms
        self.store.kv_set("activity_seen_at", self.activity_seen_at)
        self.on_change()
        return {"activitySeenAt": self.activity_seen_at}

    @staticmethod
    def thread_id_of(key: str) -> int:
        m = _NOTIF_KEY_RE.match(key)
        return valid_id(m.group(1)) if m else 0

    def local_mark_read(self, key: str) -> int:
        self._hide(key, 0)
        self.on_change()
        return self.thread_id_of(key)

    def hidden_before(self, keys) -> HiddenBefore:
        """The hidden rows of `keys` now, to undo a hide (local_unhide).
        Called under the lock, with the account checked."""
        with self.lock:
            rows = self.store.hidden_all()
            return HiddenBefore({k: rows[k] for k in keys if k in rows}, self.account_epoch)

    def local_unhide(self, keys, before: HiddenBefore) -> None:
        """Undo a local hide for threads a failed GitHub call left unread,
        back to how they were (a snoozed thread stays snoozed). Only into
        the account `before` was saved from: once an account change has
        emptied the store (account_epoch moved on), the rollback is dropped,
        so an old action failing late never writes the previous account's
        thread keys or snooze times into the new account's state. Checked
        and applied under the lock the account change resets under."""
        keys = list(keys)
        if not keys:
            return
        with self.lock:
            if getattr(before, "epoch", None) != self.account_epoch:
                self.log.info("rollback dropped: the GitHub account changed since the action")
                return
            self.store.restore_hidden(keys, before)
        self.on_change()

    # Write actions. Each is bound to the account verified when it was
    # requested (verified_account); the client refuses to send it with any
    # other token, so a queued action never reaches a switched account.

    def verified_account(self) -> str:
        """Fingerprint of the current token if it is the one whose account
        was verified with GET /user, else "" (no token, or a new token whose
        account has not been checked yet)."""
        fp = self.auth.fingerprint()
        return fp if fp and fp == self.verified_fp else ""

    def desktop_refusal(self, urgent: bool, details: bool, key: str = "") -> tuple[str, str] | None:
        """Why a card worded now must not be shown, as (code, message), or
        None. Call under self.lock. The shell words a notify event and sends
        it back later; this applies the settings as they are at display time,
        the same rules policy applied when the event was made: desktop
        notifications off, snoozed, quiet hours (unless urgent and urgent is
        let through), and details on a card after they were turned off. For
        a single card, `key` is its item: one since muted, filtered out, set
        to a level without pop-ups, snoozed or dismissed is not shown either.
        An item no longer listed is judged by the rest."""
        c = self.cfg
        if details and not c["notificationDetails"]:
            return "details_off", DETAILS_MSG
        if not c["desktopNotifications"]:
            return "suppressed", "Desktop notifications are off"
        now = self.clock()
        if self.snoozed_until > now:
            return "suppressed", "Notifications are snoozed"
        if self.policy.in_quiet(c, now) and not (urgent and c["quietHoursAllowUrgent"]):
            return "suppressed", "Quiet hours"
        item = self._find(key) if key else None
        if item is not None:
            if self.policy._wants_desktop(c, item["kind"]) != "notify" or not self._relevant(item):
                return "suppressed", "The item is muted, filtered, hidden or no longer notifies"
        return None

    def account_matches(self, login: str) -> str:
        """The verified token fingerprint if `login` is the verified account,
        else "". One check for "is this action for the account we are signed
        in as, and has that account been confirmed for the current token"."""
        fp = self.verified_account()
        current = self.auth.login
        if not fp or not current or current.lower() != str(login or "").lower():
            return ""
        return fp

    def thread_updated(self, thread_id: int) -> int | None:
        """When a thread the inbox can show last changed (ms), as last
        fetched; None unless it is one of the current account's inbox items
        that passes the filters (muted repos, bots, orgs...). A thread the
        user cannot see in Pingarchy can't be marked or muted from it."""
        with self.lock:
            rec = self.notif_recs.get(f"notif:{thread_id}")
            if rec is None or not rec.get("item"):
                return None
            it = rec["item"]
            until = (rec.get("meta") or {}).get("until")
            if (not is_github_url(it.get("url", "")) or (until and self.clock() * 1000 >= until)
                    or not self.visible(it, rec.get("meta"))):
                return None
            return int(it.get("updatedAt") or rec.get("updated") or 0)

    def known_thread(self, thread_id: int) -> bool:
        """thread_id is one of the current account's notification threads."""
        return self.thread_updated(thread_id) is not None

    def known_run(self, repo: str, run_id: int, approve: bool) -> str:
        """The repo name as stored if run_id is a current CI item there that
        the CI tab shows and that offers this action, else ""."""
        return self.run_shown(repo, run_id, approve)[0]

    def run_shown(self, repo: str, run_id: int, approve: bool) -> tuple[str, int]:
        """(repo name as stored, the item's updatedAt) for a CI item the CI
        tab can show (not filtered out) that offers this action; ("", 0)
        otherwise."""
        flag = "canApprove" if approve else "canRerun"
        now_ms = self.clock() * 1000
        with self.lock:
            for name, recs in self.ci_recs.items():
                if name.lower() != repo.lower():
                    continue
                for r in recs.values():
                    it = r["item"]
                    until = (r.get("meta") or {}).get("until")
                    if (it.get("runId") == run_id and it.get(flag) and not (until and now_ms >= until)
                            and self.visible(it, r.get("meta"))):
                        return name, int(it.get("updatedAt") or 0)
        return "", 0

    # Each write checks GitHub's current copy right before it is sent, not
    # only the last fetch: if the thread or run changed after the version the
    # user saw (`seen`, its updatedAt then), nothing is sent. GitHub has no
    # conditional write for these, so the check and the write are two calls
    # made back to back.

    def _unchanged(self, url: str, seen: int, account: str, deadline: float) -> bool:
        res = self.client.request("GET", url, account=account, guard=self._send_guard(deadline, account))
        d = res.data if isinstance(res.data, dict) else {}
        updated = parse_iso_ms(d.get("updated_at"))
        return 0 < updated <= seen

    def _check_unchanged(self, url: str, seen: int, account: str, deadline: float) -> None:
        if not self._unchanged(url, seen, account, deadline):
            raise Changed("That has new activity since you saw it, so nothing was changed")

    # Each queued write has a deadline (the daemon's window). Nothing of the
    # job, read or write, is sent after it, nor once the backend is stopping,
    # nor unless the account it was made for is still the verified one: the
    # client calls this guard at the last moment of every send (after the
    # token read, and again once connected), re-sends after a 401 included.
    # So the job answers within the window plus one request, well inside how
    # long the UI waits, and nothing reaches GitHub after the UI could have
    # stopped waiting.

    def _send_guard(self, deadline: float, account: str):
        def guard() -> None:
            if self.verified_account() != account:
                raise AccountChanged("the GitHub account changed; the action was not sent")
            if self.halt.is_set() or self.clock() >= deadline:
                raise Expired(EXPIRED_MSG)
        return guard

    def _write(self, method: str, url: str, account: str, deadline: float, body=None):
        return self.client.request(method, url, body, account=account, guard=self._send_guard(deadline, account))

    def remote_mark_read(self, thread_id: int, account: str, seen: int, deadline: float) -> None:
        url = f"{API}/notifications/threads/{thread_id}"
        self._check_unchanged(url, seen, account, deadline)
        self._write("PATCH", url, account, deadline)

    def remote_mark_threads(self, threads, account: str, before: dict, result: dict, deadline: float) -> None:
        """Mark exactly these (thread id, seen) threads read, one PATCH each,
        each only if GitHub's copy has not changed since `seen` (checked just
        before). There is no account-wide PUT /notifications: that would
        also mark threads the user never saw (filtered, hidden, or newer than
        the confirmation). A thread that changed is left unread and shown
        again (`result["skippedKeys"]`); on a failure, so are the threads
        not yet marked. Threads not reached by `deadline` are left unread
        and shown again too (`result["expired"]`)."""
        done = 0
        try:
            for tid, seen in threads:
                url = f"{API}/notifications/threads/{tid}"
                key = f"notif:{tid}"
                try:
                    unchanged = self._unchanged(url, seen, account, deadline)
                    if unchanged:
                        self._write("PATCH", url, account, deadline)
                except Expired:
                    break
                if unchanged:
                    result["marked"] += 1
                else:
                    self.local_unhide([key], before)
                    result["skipped"] += 1
                    result["skippedKeys"].append(key)
                done += 1
            rest = [f"notif:{t}" for t, _ in threads[done:]]
            if rest:
                self.local_unhide(rest, before)
                result["expired"] = len(rest)
                result["skippedKeys"].extend(rest)
            done = len(threads)
        except Exception:
            self.local_unhide([f"notif:{t}" for t, _ in threads[done:]], before)
            raise
        finally:
            self.src["notifications"].forced = True
            self.wake.set()

    def remote_mute(self, thread_id: int, account: str, seen: int, before: dict, deadline: float) -> bool:
        """Mute the thread on GitHub, then mark it read. Both writes check
        GitHub's copy right before they are sent: if the thread changed
        before the mute, nothing is sent (Changed); if it changes while the
        mute is sent (or time runs out), it stays muted but is left unread
        and shown again. Returns whether it was marked read."""
        url = f"{API}/notifications/threads/{thread_id}"
        self._check_unchanged(url, seen, account, deadline)
        self._write("PUT", f"{url}/subscription", account, deadline, {"ignored": True})
        try:
            if self._unchanged(url, seen, account, deadline):
                self._write("PATCH", url, account, deadline)
                return True
        except ApiError as e:
            # muted already; only the mark read failed: leave it unread
            self.log.warning("mute: mark read skipped: %s", e)
        self.local_unhide([f"notif:{thread_id}"], before)
        self.src["notifications"].forced = True
        self.wake.set()
        return False

    def remote_rerun(self, repo: str, run_id: int, account: str, seen: int, deadline: float) -> None:
        self._check_unchanged(f"{API}/repos/{repo}/actions/runs/{run_id}", seen, account, deadline)
        self._write("POST", f"{API}/repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs", account, deadline)
        self._poll_repo_soon(repo)

    def remote_approve(self, repo: str, run_id: int, account: str, seen: int, deadline: float) -> None:
        self._check_unchanged(f"{API}/repos/{repo}/actions/runs/{run_id}", seen, account, deadline)
        self._write("POST", f"{API}/repos/{repo}/actions/runs/{run_id}/approve", account, deadline)
        self._poll_repo_soon(repo)

    def _poll_repo_soon(self, repo: str) -> None:
        match = next((r for r in self.repos if r.lower() == repo.lower()), None)
        if match:
            with self.lock:
                self.ci_fast_due[match] = self.clock() + 10
            self.wake.set()

    def diagnostics(self) -> dict:
        now = self.clock()
        a = self.auth.public()
        return {
            "version": VERSION,
            "protocol": PROTOCOL,
            "pluginId": PLUGIN_ID,
            "python": sys.version.split()[0],
            "auth": {"state": a["state"], "source": a["source"], "login": a["login"], "scopes": a["scopes"],
                     "scopesKnown": self.auth.scopes_known, "missing": a["missing"]},
            "rate": self.client.rate_all(),
            "rateLimitedUntil": int(self.client.blocked() * 1000),
            "pollIntervalSec": int(self.interval("notifications")),
            "lowBudget": self.client.low_budget(),
            "sources": {n: s.public() for n, s in self.src.items()},
            "sync": self.sync_public(now),
            "ciRepos": len(self._ci_repo_list(now)) if self.repos else 0,
            "ciFastRepos": len(self.ci_fast_due),
            "pendingCiFailures": len(self.pending),
            "repos": len(self.repos),
            "started": self.started,
            "locked": self.locked,
            "panelOpen": self.panel_open,
            "offline": self.offline,
            "lockout": bool(self.lockout),
            "stateDir": self.paths.get("state_dir", ""),
            "dbPath": self.paths.get("db", ""),
            "logPath": self.paths.get("log", ""),
            "dbNote": self.db_note,
        }
