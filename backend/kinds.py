"""Kind table from docs/PROTOCOL.md: group, default level, severity."""

KINDS = {
    # kind: (group, default level, severity)
    "review_requested": ("review", "notify", "warn"),
    "mention": ("mention", "notify", "warn"),
    "assign": ("assigned", "notify", "warn"),
    "issue_opened": ("your_repos", "notify", "info"),
    "pr_opened": ("your_repos", "notify", "info"),
    "comment": ("your_repos", "badge", "info"),
    "changes_requested": ("your_prs", "notify", "warn"),
    "merge_conflict": ("your_prs", "notify", "warn"),
    "pr_approved": ("your_prs", "notify", "good"),
    "ci_failed_default": ("ci", "notify", "error"),
    "ci_failed_pr": ("ci", "notify", "error"),
    "ci_recovered": ("ci", "notify", "good"),
    "workflow_approval": ("ci", "notify", "warn"),
    "deployment_approval": ("ci", "notify", "warn"),
    "security_alert": ("security", "notify", "error"),
    "release": ("activity", "off", "info"),
    "discussion": ("activity", "badge", "info"),
    "star": ("activity", "badge", "good"),
    "fork": ("activity", "badge", "info"),
    "follower": ("activity", "badge", "good"),
    "sponsor_new": ("activity", "notify", "good"),
    "sponsor_cancel": ("activity", "badge", "warn"),
    "sponsor_tier": ("activity", "notify", "info"),
    "milestone": ("activity", "notify", "good"),
    "system": ("system", "notify", "warn"),
}

LEVELS = ("notify", "badge", "off")

INBOX_GROUPS = frozenset({"review", "assigned", "mention", "your_repos", "your_prs", "security"})
CI_KINDS = frozenset(k for k, v in KINDS.items() if v[0] == "ci")
APPROVAL_KINDS = frozenset({"workflow_approval", "deployment_approval"})
CI_FAILED_KINDS = frozenset({"ci_failed_default", "ci_failed_pr"})
URGENT_KINDS = frozenset({"ci_failed_default", "security_alert"})

MILESTONES = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)


def group_of(kind: str) -> str:
    return KINDS[kind][0]


def default_level(kind: str) -> str:
    return KINDS[kind][1]


def severity_of(kind: str) -> str:
    return KINDS[kind][2]
