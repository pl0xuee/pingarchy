"""Bounding and validation for every value that leaves the backend.

GitHub data is attacker controlled (anyone can open an issue with a
markup-shaped title). The backend never HTML-escapes: it emits plain text,
stripped of control characters, with newlines turned into spaces and
lengths capped. Escaping for a markup sink is the shell's job.

URLs are never passed through from the API. They are rebuilt from
validated pieces (repo, number, run id, login) on https://github.com/.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

MAX_ID = 2**53 - 1

TITLE_MAX = 300
DETAIL_MAX = 200
LOGIN_MAX = 39
KEY_MAX = 200
ERROR_MAX = 300

# Stripped generically by Unicode category: Cc (C0/C1 controls), Cf (format:
# zero-width and bidi controls, soft hyphen, BOM, U+061C, U+180E, tags
# U+E0000-E007F, ...) and Cs (lone surrogates). ZWJ (U+200D) is Cf too and is
# stripped like the rest; emoji ZWJ sequences then render as their parts.
_STRIP_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})


def _strip_controls(value: str) -> str:
    if value.isprintable():  # fast path: no Cc/Cf/Cs (nor Zs/Zl/Zp besides " ")
        return value
    cat = unicodedata.category
    return "".join(c for c in value if cat(c) not in _STRIP_CATEGORIES)


def has_controls(value: str) -> bool:
    if value.isprintable():
        return False
    cat = unicodedata.category
    return any(cat(c) in _STRIP_CATEGORIES for c in value)


_NEWLINE_RE = re.compile("[\t\n\r\u0085  ]")

# letters, digits, hyphens; underscores for Enterprise Managed Users (jdoe_acme)
_LOGIN_RE = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,38})(?:\[bot\])?\Z")
_OWNER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,39}\Z")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,39}/[A-Za-z0-9_.-]{1,100}\Z")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}\Z")
_TRAILING_INT_RE = re.compile(r"/(\d{1,15})/?$")

GITHUB = "https://github.com"
AVATAR_PREFIX = "https://avatars.githubusercontent.com/"


def clean_text(value, limit: int = TITLE_MAX) -> str:
    """Plain text: newlines -> spaces, control characters removed, capped."""
    if value is None:
        return ""
    if not isinstance(value, str):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        else:
            return ""
    value = _NEWLINE_RE.sub(" ", value)
    value = _strip_controls(value)
    value = value.strip()
    if len(value) > limit:
        value = value[: max(0, limit - 1)].rstrip() + "…"
    return value


def clean_login(value) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > LOGIN_MAX or not _LOGIN_RE.match(value):
        return ""
    return value


def bot_login(login: str, typename: str | None) -> str:
    """GraphQL returns bot logins without the "[bot]" suffix; REST includes it."""
    if login and typename == "Bot" and not login.endswith("[bot]"):
        candidate = login + "[bot]"
        if len(candidate) <= LOGIN_MAX:
            return candidate
    return login


def clean_owner(value) -> str:
    if not isinstance(value, str) or not _OWNER_RE.match(value):
        return ""
    if value in (".", ".."):
        return ""
    return value


def clean_repo(value) -> str:
    """Return "owner/name" if valid, else ""."""
    if not isinstance(value, str) or not REPO_RE.match(value):
        return ""
    owner, name = value.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        return ""
    return value


def valid_id(value) -> int:
    """Positive integer below 2^53, from an int or a digit string; 0 if invalid."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if 0 < value <= MAX_ID else 0
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 16:
        n = int(value)
        return n if 0 < n <= MAX_ID else 0
    return 0


def trailing_number(api_url) -> int:
    """Issue/PR number from the trailing integer of an API subject URL."""
    if not isinstance(api_url, str):
        return 0
    m = _TRAILING_INT_RE.search(api_url)
    return valid_id(m.group(1)) if m else 0


def parse_iso_ms(value) -> int:
    """ISO 8601 timestamp -> ms epoch; 0 if invalid."""
    if not isinstance(value, str) or not (10 <= len(value) <= 40):
        return 0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ms = int(dt.timestamp() * 1000)
    return ms if ms > 0 else 0


def iso_from_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- URLs


def _repo_path(repo: str) -> str:
    repo = clean_repo(repo)
    if not repo:
        return ""
    return GITHUB + "/" + quote(repo, safe="/-_.")


def repo_url(repo) -> str:
    return _repo_path(repo)


def issue_url(repo, number) -> str:
    base, n = _repo_path(repo), valid_id(number)
    return f"{base}/issues/{n}" if base and n else ""


def pull_url(repo, number) -> str:
    base, n = _repo_path(repo), valid_id(number)
    return f"{base}/pull/{n}" if base and n else ""


def actions_url(repo) -> str:
    base = _repo_path(repo)
    return f"{base}/actions" if base else ""


def run_url(repo, run_id) -> str:
    base, n = _repo_path(repo), valid_id(run_id)
    return f"{base}/actions/runs/{n}" if base and n else ""


def releases_url(repo) -> str:
    base = _repo_path(repo)
    return f"{base}/releases" if base else ""


def discussions_url(repo, number=0) -> str:
    base = _repo_path(repo)
    if not base:
        return ""
    n = valid_id(number)
    return f"{base}/discussions/{n}" if n else f"{base}/discussions"


def security_url(repo) -> str:
    base = _repo_path(repo)
    return f"{base}/security" if base else ""


def invitations_url(repo) -> str:
    base = _repo_path(repo)
    return f"{base}/invitations" if base else ""


def commit_url(repo, sha) -> str:
    base = _repo_path(repo)
    if not base:
        return ""
    if isinstance(sha, str) and _SHA_RE.match(sha):
        return f"{base}/commit/{sha.lower()}"
    return base


def stargazers_url(repo) -> str:
    base = _repo_path(repo)
    return f"{base}/stargazers" if base else ""


def user_url(login) -> str:
    login = clean_login(login)
    if not login:
        return ""
    if login.endswith("[bot]"):
        return f"{GITHUB}/apps/{login[:-5]}"
    return f"{GITHUB}/{login}"


def sponsors_dashboard_url(login) -> str:
    login = clean_login(login)
    return f"{GITHUB}/sponsors/{login}/dashboard" if login else ""


def is_github_url(url) -> bool:
    """True only for https://github.com/... with no credentials, port or odd chars."""
    if not isinstance(url, str) or len(url) > 500 or not url.startswith(GITHUB + "/"):
        return False
    if any(c in url for c in ' "\'<>\\`{}|^') or has_controls(url) or _NEWLINE_RE.search(url):
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == "github.com" and not parts.username


def safe_avatar(url) -> str:
    if not isinstance(url, str) or len(url) > 500 or not url.startswith(AVATAR_PREFIX):
        return ""
    if any(c in url for c in ' "\'<>\\`{}|^') or has_controls(url) or _NEWLINE_RE.search(url):
        return ""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "avatars.githubusercontent.com" or parts.username:
        return ""
    return url
