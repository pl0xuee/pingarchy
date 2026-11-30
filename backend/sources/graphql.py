"""GraphQL sources: PR health + review queue (D/E), repo stats (F),
stargazers/forks (G) and sponsors (H). Parsing is defensive: anything
malformed is skipped, never raised."""

from __future__ import annotations

import json

from ..sanitize import (
    bot_login,
    clean_login,
    clean_repo,
    clean_text,
    parse_iso_ms,
    safe_avatar,
    valid_id,
)

SEARCH_FIRST = 50

PRS_QUERY = """
query Pingarchy($n: Int!) {
  viewer { login avatarUrl }
  mine: search(type: ISSUE, query: "is:open is:pr author:@me archived:false", first: $n) {
    nodes { __typename ... on PullRequest {
      number title url updatedAt isDraft reviewDecision mergeable
      headRefName headRepository { nameWithOwner }
      author { __typename login }
      repository { nameWithOwner }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
    } }
  }
  review: search(type: ISSUE, query: "is:open is:pr review-requested:@me archived:false", first: $n) {
    nodes { __typename ... on PullRequest {
      number title url updatedAt isDraft
      author { __typename login }
      repository { nameWithOwner }
    } }
  }
  assigned: search(type: ISSUE, query: "is:open assignee:@me archived:false", first: $n) {
    nodes { __typename
      ... on Issue { number title updatedAt author { __typename login } repository { nameWithOwner } }
      ... on PullRequest { number title updatedAt isDraft author { __typename login } repository { nameWithOwner } }
    }
  }
}
"""

REPOS_QUERY = """
query PingarchyRepos($after: String) {
  viewer {
    login avatarUrl
    followers { totalCount }
    repositories(ownerAffiliations: OWNER, first: 100, after: $after,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner stargazerCount forkCount isPrivate isArchived isFork pushedAt
        defaultBranchRef { name }
        issues(states: OPEN) { totalCount }
        pullRequests(states: OPEN) { totalCount }
      }
    }
  }
}
"""

SPONSORS_QUERY = """
query PingarchySponsors {
  viewer {
    sponsorshipsAsMaintainer(first: 1) { totalCount }
    sponsorsActivities(first: 20, period: MONTH, orderBy: {field: TIMESTAMP, direction: DESC}) {
      nodes {
        action timestamp
        sponsor { __typename ... on User { login } ... on Organization { login } }
        sponsorsTier { name monthlyPriceInDollars }
      }
    }
  }
}
"""

MAX_REPO_PAGES = 5


def _nodes(conn) -> list:
    if isinstance(conn, dict) and isinstance(conn.get("nodes"), list):
        return [n for n in conn["nodes"] if isinstance(n, dict)]
    return []


def _author(node) -> str:
    a = node.get("author") if isinstance(node.get("author"), dict) else {}
    return bot_login(clean_login(a.get("login")), a.get("__typename"))


def _repo_of(node) -> str:
    r = node.get("repository") if isinstance(node.get("repository"), dict) else {}
    return clean_repo(r.get("nameWithOwner"))


def scope_errors(errors) -> list:
    """Paths of INSUFFICIENT_SCOPES / FORBIDDEN errors."""
    out = []
    for e in errors or []:
        if isinstance(e, dict) and e.get("type") in ("INSUFFICIENT_SCOPES", "FORBIDDEN"):
            path = e.get("path") if isinstance(e.get("path"), list) else []
            out.append([str(p) for p in path])
    return out


def _pr_basic(node, kind_hint: str) -> dict | None:
    repo, number = _repo_of(node), valid_id(node.get("number"))
    if not repo or not number:
        return None
    return {
        "repo": repo,
        "number": number,
        "title": clean_text(node.get("title")),
        "updatedAt": parse_iso_ms(node.get("updatedAt")),
        "draft": bool(node.get("isDraft")),
        "author": _author(node),
        "type": node.get("__typename", kind_hint),
    }


def fetch_prs(client) -> dict:
    data, errors = client.graphql(PRS_QUERY, {"n": SEARCH_FIRST})
    data = data or {}
    viewer = data.get("viewer") if isinstance(data.get("viewer"), dict) else {}
    out = {
        "login": clean_login(viewer.get("login")),
        "avatarUrl": safe_avatar(viewer.get("avatarUrl")),
        "mine": [], "review": [], "assigned": [],
        "scope_errors": scope_errors(errors),
    }
    for node in _nodes(data.get("mine")):
        if node.get("__typename") != "PullRequest":
            continue
        pr = _pr_basic(node, "PullRequest")
        if not pr:
            continue
        rollup = None
        for c in _nodes(node.get("commits")):
            commit = c.get("commit") if isinstance(c.get("commit"), dict) else {}
            r = commit.get("statusCheckRollup")
            if isinstance(r, dict) and isinstance(r.get("state"), str):
                rollup = r["state"]
        head = node.get("headRefName")
        head_repo = node.get("headRepository") if isinstance(node.get("headRepository"), dict) else {}
        pr.update(
            head=head if isinstance(head, str) and 0 < len(head) <= 255 else "",
            headRepo=clean_repo(head_repo.get("nameWithOwner")) or pr["repo"],
            reviewDecision=node.get("reviewDecision") if isinstance(node.get("reviewDecision"), str) else "",
            mergeable=node.get("mergeable") if isinstance(node.get("mergeable"), str) else "",
            rollup=rollup or "",
        )
        out["mine"].append(pr)
    for node in _nodes(data.get("review")):
        if node.get("__typename") == "PullRequest":
            pr = _pr_basic(node, "PullRequest")
            if pr:
                out["review"].append(pr)
    for node in _nodes(data.get("assigned")):
        if node.get("__typename") in ("Issue", "PullRequest"):
            pr = _pr_basic(node, node["__typename"])
            if pr:
                out["assigned"].append(pr)
    return out


def fetch_repos(client) -> dict:
    repos, after = [], None
    login, avatar, followers = "", "", None
    for _ in range(MAX_REPO_PAGES):
        data, _errors = client.graphql(REPOS_QUERY, {"after": after})
        viewer = (data or {}).get("viewer")
        if not isinstance(viewer, dict):
            break
        login = clean_login(viewer.get("login")) or login
        avatar = safe_avatar(viewer.get("avatarUrl")) or avatar
        f = viewer.get("followers")
        if isinstance(f, dict) and isinstance(f.get("totalCount"), int):
            followers = f["totalCount"]
        conn = viewer.get("repositories") if isinstance(viewer.get("repositories"), dict) else {}
        for n in _nodes(conn):
            name = clean_repo(n.get("nameWithOwner"))
            if not name:
                continue
            dbr = n.get("defaultBranchRef") if isinstance(n.get("defaultBranchRef"), dict) else {}

            def cnt(field):
                v = n.get(field)
                return v["totalCount"] if isinstance(v, dict) and isinstance(v.get("totalCount"), int) else 0

            repos.append({
                "name": name,
                "private": bool(n.get("isPrivate")),
                "archived": bool(n.get("isArchived")),
                "fork": bool(n.get("isFork")),
                "stars": max(0, int(n.get("stargazerCount") or 0)),
                "forks": max(0, int(n.get("forkCount") or 0)),
                "openIssues": cnt("issues"),
                "openPrs": cnt("pullRequests"),
                "pushedAt": parse_iso_ms(n.get("pushedAt")),
                "defaultBranch": clean_text(dbr.get("name"), 255),
            })
        info = conn.get("pageInfo") if isinstance(conn.get("pageInfo"), dict) else {}
        after = info.get("endCursor") if isinstance(info.get("endCursor"), str) else None
        if not info.get("hasNextPage") or not after or len(after) > 200:
            break
    return {"login": login, "avatarUrl": avatar, "followers": followers, "repos": repos[:500]}


def fetch_new_people(client, star_repos: list, fork_repos: list) -> dict:
    """Latest 10 stargazers / forks for repos whose counts rose.
    Returns {repo: {"stars": [(login, ms)], "forks": [(fork_name, owner, ms)]}}."""
    wanted = {}
    for r in star_repos:
        wanted.setdefault(r, set()).add("stars")
    for r in fork_repos:
        wanted.setdefault(r, set()).add("forks")
    names = [r for r in wanted if clean_repo(r)]
    out: dict = {}
    for i in range(0, len(names), 20):
        chunk = names[i : i + 20]
        parts = []
        for j, repo in enumerate(chunk):
            owner, name = repo.split("/", 1)
            fields = []
            if "stars" in wanted[repo]:
                fields.append(
                    "stargazers(first: 10, orderBy: {field: STARRED_AT, direction: DESC})"
                    " { edges { starredAt node { login } } }"
                )
            if "forks" in wanted[repo]:
                fields.append(
                    "forks(first: 10, orderBy: {field: CREATED_AT, direction: DESC})"
                    " { nodes { nameWithOwner createdAt owner { login } } }"
                )
            # owner/name are validated against ^[A-Za-z0-9_.-]+$; json.dumps quotes them.
            parts.append(f"r{j}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {' '.join(fields)} }}")
        data, _errors = client.graphql("query PingarchyPeople { " + " ".join(parts) + " }")
        data = data or {}
        for j, repo in enumerate(chunk):
            node = data.get(f"r{j}")
            if not isinstance(node, dict):
                continue
            entry = {"stars": [], "forks": []}
            sg = node.get("stargazers")
            for e in (sg.get("edges") if isinstance(sg, dict) and isinstance(sg.get("edges"), list) else []):
                if not isinstance(e, dict) or not isinstance(e.get("node"), dict):
                    continue
                login = clean_login(e["node"].get("login"))
                if login:
                    entry["stars"].append((login, parse_iso_ms(e.get("starredAt"))))
            for f in _nodes(node.get("forks")):
                fname = clean_repo(f.get("nameWithOwner"))
                ow = f.get("owner") if isinstance(f.get("owner"), dict) else {}
                if fname:
                    entry["forks"].append((fname, clean_login(ow.get("login")), parse_iso_ms(f.get("createdAt"))))
            out[repo] = entry
    return out


SPONSOR_ACTIONS = {
    "NEW_SPONSORSHIP": "sponsor_new",
    "CANCELLED_SPONSORSHIP": "sponsor_cancel",
    "TIER_CHANGE": "sponsor_tier",
}


def fetch_sponsors(client) -> dict:
    """{"available": bool, "count": int, "activities": [...]}."""
    data, errors = client.graphql(SPONSORS_QUERY)
    viewer = (data or {}).get("viewer") if isinstance((data or {}).get("viewer"), dict) else None
    if viewer is None or scope_errors(errors):
        return {"available": False, "count": 0, "activities": []}
    sam = viewer.get("sponsorshipsAsMaintainer")
    count = sam.get("totalCount") if isinstance(sam, dict) and isinstance(sam.get("totalCount"), int) else 0
    acts = []
    for n in _nodes(viewer.get("sponsorsActivities")):
        kind = SPONSOR_ACTIONS.get(n.get("action"))
        if not kind:
            continue
        sp = n.get("sponsor") if isinstance(n.get("sponsor"), dict) else {}
        login = clean_login(sp.get("login"))
        ts = parse_iso_ms(n.get("timestamp"))
        if not login or not ts:
            continue
        tier = n.get("sponsorsTier") if isinstance(n.get("sponsorsTier"), dict) else {}
        price = tier.get("monthlyPriceInDollars")
        tier_name = clean_text(tier.get("name"), 80)
        detail = f"${price} / month" if isinstance(price, int) and not isinstance(price, bool) else ""
        if tier_name and tier_name not in detail:
            detail = f"{detail} · {tier_name}" if detail else tier_name
        acts.append({"kind": kind, "action": n["action"], "login": login, "ts": ts,
                     "timestamp": str(n.get("timestamp"))[:40], "detail": clean_text(detail, 200)})
    return {"available": True, "count": max(0, count), "activities": acts}
