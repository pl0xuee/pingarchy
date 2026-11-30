"""Source A: GET /notifications (the backbone).

fetch() returns trimmed thread dicts; classify() maps one thread to a
record {"item": Item, "meta": {...}} following the kind table.
"""

from __future__ import annotations

import re

from ..httpclient import API, next_link
from ..kinds import group_of, severity_of
from ..sanitize import (
    DETAIL_MAX,
    actions_url,
    clean_login,
    clean_repo,
    clean_text,
    commit_url,
    discussions_url,
    invitations_url,
    issue_url,
    parse_iso_ms,
    pull_url,
    releases_url,
    repo_url,
    security_url,
    trailing_number,
    valid_id,
)

LIST_URL = API + "/notifications?all=false&participating=false&per_page=50"
MAX_PAGES = 4
KV_THREADS = "notif_threads"

SECURITY_TYPES = frozenset({
    "RepositoryVulnerabilityAlert", "RepositoryDependabotAlertsThread",
    "SecretScanningAlert", "CodeScanningAlert", "RepositoryAdvisory",
})
CI_TYPES = frozenset({"CheckSuite", "WorkflowRun"})
COMMENT_REASONS = frozenset({"comment", "author", "subscribed", "state_change", "manual"})

_CI_TITLE_RE = re.compile(r"^(?P<wf>.*?)\s*workflow run (?P<verb>.+?) for (?P<branch>.+?) branch\s*$", re.I)


def _trim(t) -> dict | None:
    if not isinstance(t, dict):
        return None
    subj = t.get("subject") if isinstance(t.get("subject"), dict) else {}
    repo = t.get("repository") if isinstance(t.get("repository"), dict) else {}
    owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
    return {
        "id": str(t.get("id", ""))[:20],
        "reason": str(t.get("reason", ""))[:40],
        "unread": bool(t.get("unread", True)),
        "updated_at": str(t.get("updated_at", ""))[:40],
        "subject": {
            "title": subj.get("title") if isinstance(subj.get("title"), str) else "",
            "url": subj.get("url") if isinstance(subj.get("url"), str) else None,
            "latest_comment_url": subj.get("latest_comment_url")
            if isinstance(subj.get("latest_comment_url"), str) else None,
            "type": str(subj.get("type", ""))[:60],
        },
        "repository": {
            "full_name": str(repo.get("full_name", ""))[:141],
            "owner": {"login": str(owner.get("login", ""))[:39]},
        },
    }


def fetch(client, store) -> list:
    """All unread threads (≤ 200). A 304 reuses the stored thread list.

    Page 1's validator is committed to http_cache only after every page
    arrived and the thread list is stored: if page 2+ fails, the next poll
    must not get a 304 for page 1 and silently reuse the old list."""
    res = client.get(LIST_URL, conditional=True, defer_cache=True)
    if res.not_modified:
        threads = store.kv_get(KV_THREADS)
        if isinstance(threads, list):
            return threads
        client.drop_cache(LIST_URL)
        res = client.get(LIST_URL, conditional=True, defer_cache=True)
    first = res
    threads = []
    page, data = res, res.data
    for _ in range(MAX_PAGES):
        if isinstance(data, list):
            threads.extend(x for x in (_trim(t) for t in data) if x)
        nxt = next_link(page.headers)
        if not nxt or len(threads) >= 200:
            break
        page = client.get(nxt, conditional=False)
        data = page.data
    threads = threads[:200]
    store.kv_set(KV_THREADS, threads)
    client.commit_cache(first)
    return threads


def parse_ci_title(title: str):
    """("failed"|"success"|"cancelled"|"other", workflow, branch)."""
    m = _CI_TITLE_RE.match(title or "")
    if not m:
        low = (title or "").lower()
        state = "failed" if "fail" in low else "success" if "succeed" in low else "other"
        return state, "", ""
    verb = m.group("verb").lower()
    if "fail" in verb or "timed out" in verb:
        state = "failed"
    elif "succeed" in verb or "success" in verb:
        state = "success"
    elif "cancel" in verb:
        state = "cancelled"
    else:
        state = "other"
    return state, m.group("wf").strip(), m.group("branch").strip()


def _url_for(stype: str, repo: str, number: int, subject_url) -> str:
    if stype == "Issue":
        return issue_url(repo, number) or repo_url(repo)
    if stype == "PullRequest":
        return pull_url(repo, number) or repo_url(repo)
    if stype == "Discussion":
        return discussions_url(repo, number)
    if stype == "Release":
        return releases_url(repo)
    if stype in CI_TYPES:
        return actions_url(repo)
    if stype in SECURITY_TYPES:
        return security_url(repo)
    if stype == "Commit":
        sha = subject_url.rstrip("/").rsplit("/", 1)[-1] if isinstance(subject_url, str) else ""
        return commit_url(repo, sha)
    return repo_url(repo)


def classify(t: dict, is_owned, default_branch) -> dict | None:
    """Map a trimmed thread to a record. CI threads that are not failures
    return a record with item=None and meta.ci_state set."""
    tid = valid_id(t.get("id"))
    repo = clean_repo(t["repository"]["full_name"])
    if not tid or not repo:
        return None
    subj = t["subject"]
    stype, reason = subj["type"], t["reason"]
    title = clean_text(subj["title"])
    updated = parse_iso_ms(t["updated_at"])
    number = trailing_number(subj["url"]) if stype in ("Issue", "PullRequest", "Discussion") else 0
    owner = repo.split("/", 1)[0]
    owned = is_owned(repo)
    meta = {"owner": owner, "thread_updated": t["updated_at"], "reason": reason, "stype": stype,
            "draft": None, "ci_state": "", "wfb": ""}
    url = _url_for(stype, repo, number, subj["url"])
    detail = ""

    if reason == "security_alert" or stype in SECURITY_TYPES:
        kind, url = "security_alert", security_url(repo)
    elif reason == "ci_activity" or stype in CI_TYPES:
        state, wf, branch = parse_ci_title(subj["title"])
        # Each run is its own thread, so a recovery must be matched on
        # repo + workflow + branch (from the title), not on the thread id.
        wfb = f"notif|{repo.lower()}|{wf.lower()}|{branch}" if wf and branch else f"notif:{tid}"
        meta.update(ci_state=state, wfb=wfb, workflow=wf, branch=branch)
        detail = clean_text(" · ".join(x for x in (wf, branch) if x), DETAIL_MAX)
        url = actions_url(repo)
        if state != "failed":
            return {"item": None, "meta": meta, "repo": repo, "thread_id": tid, "updated": updated,
                    "title": title}
        dflt = default_branch(repo)
        is_default = (branch == dflt) if dflt else branch in ("main", "master")
        kind = "ci_failed_default" if is_default else "ci_failed_pr"
    elif reason == "approval_requested":
        kind, url = "deployment_approval", actions_url(repo)
    elif reason == "review_requested":
        kind = "review_requested"
    elif reason in ("mention", "team_mention"):
        kind = "mention"
    elif reason == "assign":
        kind = "assign"
    elif reason == "invitation":
        kind, url = "comment", invitations_url(repo)
    elif stype == "Release":
        kind = "release"
    elif stype == "Discussion":
        kind = "discussion"
    elif (
        stype in ("Issue", "PullRequest")
        and owned
        and subj["url"]
        and subj["latest_comment_url"] == subj["url"]
    ):
        kind = "issue_opened" if stype == "Issue" else "pr_opened"
    else:
        kind = "comment"

    if not url:
        return None
    item = {
        "key": f"notif:{tid}",
        "kind": kind,
        "group": group_of(kind),
        "repo": repo,
        "number": number,
        "title": title,
        "actor": "",
        "detail": detail,
        "url": url,
        "updatedAt": updated,
        "severity": severity_of(kind),
        "unread": bool(t.get("unread", True)),
        "threadId": tid,
        "runId": 0,
        "canRerun": False,
        "canApprove": False,
    }
    return {"item": item, "meta": meta, "repo": repo, "thread_id": tid, "updated": updated}


def enrich(client, repo: str, stype: str, number: int):
    """Author login (+ draft for PRs) of a newly opened issue/PR, for the bot
    and draft filters. Returns (actor, draft|None) or ("", None)."""
    if stype == "PullRequest":
        path = f"/repos/{repo}/pulls/{number}"
    else:
        path = f"/repos/{repo}/issues/{number}"
    res = client.get(API + path, conditional=True)
    d = res.data if isinstance(res.data, dict) else {}
    user = d.get("user") if isinstance(d.get("user"), dict) else {}
    actor = clean_login(user.get("login"))
    draft = d.get("draft") if isinstance(d.get("draft"), bool) else None
    return actor, draft
