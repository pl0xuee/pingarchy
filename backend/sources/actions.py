"""Source B/C: GitHub Actions runs on owned repos."""

from __future__ import annotations

from ..httpclient import API, ApiError
from ..sanitize import DETAIL_MAX, clean_login, clean_repo, clean_text, parse_iso_ms, valid_id

FAILED = frozenset({"failure", "timed_out", "startup_failure"})
RUNNING = frozenset({"in_progress", "queued", "requested", "pending", "waiting"})
# runs parked in these states for longer than STALE_PARKED_MS (an environment
# approval nobody gives, a runner that never comes) are not "running"
PARKED = frozenset({"queued", "requested", "pending", "waiting"})
STALE_PARKED_MS = 24 * 3600 * 1000


def _run(r) -> dict | None:
    if not isinstance(r, dict):
        return None
    rid = valid_id(r.get("id"))
    if not rid:
        return None
    actor = r.get("triggering_actor") if isinstance(r.get("triggering_actor"), dict) else None
    if not actor:
        actor = r.get("actor") if isinstance(r.get("actor"), dict) else {}
    head_repo = r.get("head_repository") if isinstance(r.get("head_repository"), dict) else {}
    # associated open PRs (GitHub fills this for same-repo head branches only)
    prs = r.get("pull_requests") if isinstance(r.get("pull_requests"), list) else []
    pr_numbers = [n for n in (valid_id(p.get("number")) for p in prs[:10] if isinstance(p, dict)) if n]
    return {
        "id": rid,
        "name": clean_text(r.get("name"), 100),
        "workflow_id": valid_id(r.get("workflow_id")),
        "branch": r.get("head_branch") if isinstance(r.get("head_branch"), str) else "",
        "event": str(r.get("event", ""))[:40],
        "status": str(r.get("status", ""))[:40],
        "conclusion": r.get("conclusion") if isinstance(r.get("conclusion"), str) else "",
        "attempt": valid_id(r.get("run_attempt")) or 1,
        "number": valid_id(r.get("run_number")),
        "title": clean_text(r.get("display_title")),
        "created": parse_iso_ms(r.get("created_at")),
        "updated": parse_iso_ms(r.get("updated_at")),
        "actor": clean_login(actor.get("login")),
        "head_repo": clean_repo(head_repo.get("full_name")),
        "prs": pr_numbers,
    }


def fetch_runs(client, repo: str) -> list:
    res = client.get(f"{API}/repos/{repo}/actions/runs?per_page=20", conditional=True)
    d = res.data if isinstance(res.data, dict) else {}
    runs = d.get("workflow_runs") if isinstance(d.get("workflow_runs"), list) else []
    return [x for x in (_run(r) for r in runs[:20]) if x]


def can_approve_deployment(client, repo: str, run_id: int) -> bool:
    try:
        res = client.get(f"{API}/repos/{repo}/actions/runs/{run_id}/pending_deployments", conditional=False)
    except ApiError:
        return False
    data = res.data if isinstance(res.data, list) else []
    return any(isinstance(p, dict) and p.get("current_user_can_approve") is True for p in data)


def wfb_key(repo: str, run: dict) -> str:
    return f"{repo}|{run['workflow_id']}|{run['branch']}|{run['head_repo'] or repo}"


def failure_relevance(repo: str, run: dict, is_pr_head, login: str, now_ms: int,
                      recent_ms: int = 48 * 3600 * 1000) -> tuple[bool, int]:
    """Should a failed run on a non-default branch (any branch, tag or
    release ref that is not the default branch) show as ci_failed_pr?

    Yes while (a) the branch heads an open PR: one of the user's PRs
    (is_pr_head(repo, head_repo, branch)) or a PR GitHub lists on the run;
    or (b) the signed-in user triggered it and it finished < 48 h ago.
    Returns (relevant, until_ms); until_ms > 0 when only (b) holds."""
    if run.get("is_default"):
        return True, 0
    if run.get("prs") or is_pr_head(repo, run.get("head_repo") or repo, run.get("branch") or ""):
        return True, 0
    actor = (run.get("actor") or "").lower()
    until = int(run.get("updated") or 0) + recent_ms
    if login and actor == login.lower() and now_ms < until:
        return True, until
    return False, 0


def is_running(run: dict, now_ms: int | None = None) -> bool:
    if run["status"] not in RUNNING:
        return False
    if now_ms and run["status"] in PARKED:
        ts = run.get("updated") or run.get("created") or 0
        if ts and ts < now_ms - STALE_PARKED_MS:
            return False
    return True


def analyse(repo: str, runs: list, default_branch: str, relevant=None, now_ms: int | None = None) -> dict:
    """Newest run per workflow+branch, and the repo's CI status.

    relevant(run) -> (bool, until_ms), applied to non-default newest runs
    (see failure_relevance); sets run["relevant"] and run["until"]. Stale
    branches then neither list items nor turn a repo "failing".

    "running" only looks at the newest run per workflow+branch (an old run
    superseded by a newer one does not count) and ignores runs parked in
    queued/waiting for more than a day (needs now_ms)."""
    newest: dict[str, dict] = {}
    for r in runs:
        k = wfb_key(repo, r)
        cur = newest.get(k)
        if cur is None or (r["number"], r["created"]) > (cur["number"], cur["created"]):
            newest[k] = r
    for r in newest.values():
        r["is_default"] = bool(default_branch) and r["branch"] == default_branch and (
            not r["head_repo"] or r["head_repo"].lower() == repo.lower()
        )
        if r["is_default"] or relevant is None:
            r["relevant"], r["until"] = True, 0
        else:
            r["relevant"], r["until"] = relevant(r)
    running = any(is_running(r, now_ms) for r in newest.values())
    default_runs = [r for r in newest.values() if r["is_default"]] or [
        r for r in newest.values() if r["relevant"]]
    if not runs:
        status = "none"
    elif any(r["status"] == "completed" and r["conclusion"] in FAILED for r in default_runs):
        status = "failing"
    elif running:
        status = "running"
    else:
        status = "passing"
    return {"newest": newest, "running": running, "status": status}


def detail_for(run: dict) -> str:
    return clean_text(" · ".join(x for x in (run["name"], run["branch"]) if x), DETAIL_MAX)
