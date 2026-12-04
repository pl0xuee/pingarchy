"""Shared test helpers: fixtures, fake clock, in-process engine harness."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import time
import zlib
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import logsetup  # noqa: E402
from backend.auth import Auth  # noqa: E402
from backend.engine import Engine  # noqa: E402
from backend.httpclient import GitHubClient  # noqa: E402
from backend.store import open_store  # noqa: E402
from fake import FakeTransport  # noqa: E402

import logging  # noqa: E402

_log = logging.getLogger("pingarchy")
_log.addHandler(logging.NullHandler())
_log.propagate = False

FIXTURES = os.path.join(ROOT, "tests", "fixtures")
TOKEN = "ghp_TESTTOKENabcdefghijklmnopqrstuvwxyz0123"
NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc).timestamp()

API_HEADERS = {
    "X-RateLimit-Limit": "5000",
    "X-RateLimit-Remaining": "4900",
    "X-RateLimit-Reset": str(int(NOW) + 3600),
    "X-RateLimit-Resource": "core",
    "X-OAuth-Scopes": "gist, read:org, repo, workflow",
}


def load(name: str):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def ok(json_body, extra=None, status=200):
    h = dict(API_HEADERS)
    if extra:
        h.update(extra)
    return {"status": status, "headers": h, "json": json_body}


def default_data() -> dict:
    return {
        "notifications": load("notifications.json"),
        "prs": load("graphql_prs.json"),
        "repos": load("graphql_repos.json"),
        "sponsors": load("graphql_sponsors.json"),
        "followers": load("followers.json"),
        "runs": {"pl0xuee/kvistcode": load("runs_success.json")},
        "people": {"data": {}},
    }


# GET /user: the account check before the first sync with a token.
USER_ROUTE = {"method": "GET", "path": "/user", "responses": [ok({"login": "pl0xuee", "avatar_url": ""})]}


def with_user_route(routes: list) -> list:
    if any(r.get("path") == "/user" for r in routes):
        return routes
    return list(routes) + [USER_ROUTE]


def routes_from(data: dict, notif_headers=None) -> list:
    nh = {"Last-Modified": "Mon, 30 Nov 2026 10:00:00 GMT", "X-Poll-Interval": "60"}
    if notif_headers:
        nh.update(notif_headers)
    routes = [
        {"method": "GET", "path": "/notifications", "responses": [ok(data["notifications"], nh)]},
        {"method": "POST", "path": "/graphql", "contains": "query Pingarchy(", "responses": [ok(data["prs"])]},
        {"method": "POST", "path": "/graphql", "contains": "PingarchyRepos", "responses": [ok(data["repos"])]},
        {"method": "POST", "path": "/graphql", "contains": "PingarchySponsors", "responses": [ok(data["sponsors"])]},
        {"method": "POST", "path": "/graphql", "contains": "PingarchyPeople", "responses": [ok(data["people"])]},
        {"method": "GET", "path": "/user/followers", "responses": [ok(data["followers"])]},
        USER_ROUTE,
    ]
    for repo, runs in data["runs"].items():
        routes.append({"method": "GET", "path": f"/repos/{repo}/actions/runs?",
                       "responses": [ok(runs, {"ETag": f'W/"{zlib.crc32(json.dumps(runs, sort_keys=True).encode()):x}"'})]})
    for extra in data.get("extra_routes", []):
        routes.insert(0, extra)
    return routes


def token_provider():
    logsetup.register_secret(TOKEN)
    return TOKEN


class Harness:
    """Engine + store + fake transport, all in-process, with a fake clock."""

    def __init__(self, data=None, state_dir=None, clock=None, localtime=time.gmtime, config=None, mono=None):
        self.tmp = None
        if state_dir is None:
            self.tmp = tempfile.TemporaryDirectory()
            state_dir = self.tmp.name
        self.state_dir = state_dir
        self.clock = clock or Clock()
        self.mono = mono or self.clock  # same fake time unless a test steps the wall clock
        self.localtime = localtime
        self.data = data if data is not None else default_data()
        self.transport = FakeTransport(routes_from(self.data))
        self.notifies: list = []
        self.config = config or {}
        self._open()

    def _open(self):
        self.store, self.note = open_store(self.state_dir)
        self.auth = Auth(providers=[("env", token_provider)], clock=self.clock)
        self.auth.load()
        self.client = GitHubClient(self.transport, self.auth, self.store, clock=self.clock)
        self.engine = Engine(self.store, self.client, self.auth, clock=self.clock, localtime=self.localtime,
                             on_notify=self.notifies.append, mono=self.mono)
        self.engine.cmd_set_config(self.config)

    def restart(self):
        self.store.close()
        self._open()

    def set_data(self, mutate=None):
        if mutate:
            mutate(self.data)
        self.transport.set_routes(routes_from(self.data))

    def set_routes(self, routes):
        self.transport.set_routes(with_user_route(routes))

    def sync(self, force=True):
        """Run one tick with every source due."""
        if force:
            for st in self.engine.src.values():
                st.forced = True
                st.failures = 0
            for r in list(self.engine.ci_last_poll):
                self.engine.ci_last_poll[r] = 0.0
        self.engine.tick()

    def snapshot(self):
        return self.engine.snapshot()

    def take(self):
        out, self.notifies[:] = list(self.notifies), []
        return out

    def close(self):
        self.store.close()
        if self.tmp:
            self.tmp.cleanup()


def thread(tid, reason="mention", title="Hello", repo="acme/widgets", stype="Issue", number=1,
           updated="2026-11-30T11:00:00Z", opened=False):
    kind = "pulls" if stype == "PullRequest" else "issues"
    url = f"https://api.github.com/repos/{repo}/{kind}/{number}"
    return {
        "id": str(tid), "unread": True, "reason": reason, "updated_at": updated,
        "subject": {"title": title, "url": url,
                    "latest_comment_url": url if opened else url.replace(f"/{number}", f"/comments/{tid}"),
                    "type": stype},
        "repository": {"full_name": repo, "owner": {"login": repo.split("/")[0]}},
    }


def run(rid, conclusion="failure", status="completed", branch="main", attempt=1, number=None, updated=None,
        workflow_id=11, name="CI", actor="pl0xuee", head_repo="pl0xuee/kvistcode", title="Fix things"):
    updated = updated or iso(NOW - 600)
    return {
        "id": rid, "name": name, "workflow_id": workflow_id, "head_branch": branch, "event": "push",
        "status": status, "conclusion": conclusion if status == "completed" else None,
        "run_attempt": attempt, "run_number": number or rid % 100000, "display_title": title,
        "created_at": updated, "updated_at": updated,
        "actor": {"login": actor}, "triggering_actor": {"login": actor},
        "head_repository": {"full_name": head_repo},
    }


def deep(obj):
    return copy.deepcopy(obj)
