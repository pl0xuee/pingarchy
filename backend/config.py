"""Config normalisation: unknown keys ignored, missing keys defaulted,
invalid values clamped or defaulted. Never raises on bad input."""

from __future__ import annotations

import re

from .kinds import KINDS, LEVELS
from .sanitize import clean_owner, clean_repo

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)\Z")
_BOT_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?\Z")

STAR_MODES = ("each", "digest", "milestones", "off")

DEFAULTS = {
    "desktopNotifications": True,
    "notificationDetails": False,
    "levels": {},
    "quietHoursEnabled": False,
    "quietHoursStart": "22:00",
    "quietHoursEnd": "08:00",
    "quietHoursAllowUrgent": False,
    "pollIntervalSec": 60,
    "ciRepoActivityDays": 30,
    "ignoreBots": True,
    "botLogins": ["dependabot[bot]", "renovate[bot]", "github-actions[bot]"],
    "ignoreDrafts": False,
    "starMode": "digest",
    "starDigestHours": 24,
    "mutedRepos": [],
    "mutedCiRepos": [],
    "excludeOrgs": [],
    "onlyOrgs": [],
    "githubStatusCheck": False,
}


def _bool(value, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _int(value, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return default
        value = int(value)
    if not isinstance(value, int):
        return default
    return max(lo, min(hi, value))


def _hhmm(value, default: str) -> str:
    return value if isinstance(value, str) and _HHMM_RE.match(value) else default


def _list(value, validator, cap: int, default: list, fold_case: bool = True) -> list:
    if not isinstance(value, list):
        return list(default)
    out, seen = [], set()
    for entry in value:
        if not isinstance(entry, str):
            continue
        entry = validator(entry.strip())
        if not entry:
            continue
        k = entry.lower() if fold_case else entry
        if k in seen:
            continue
        seen.add(k)
        out.append(entry)
        if len(out) >= cap:
            break
    return out


def _bot(value: str) -> str:
    return value if len(value) <= 39 and _BOT_RE.match(value) else ""


def normalize(raw) -> dict:
    """Return a complete, valid config from whatever the shell sent."""
    if not isinstance(raw, dict):
        raw = {}
    d = DEFAULTS
    levels_raw = raw.get("levels")
    levels = {}
    for kind, (_g, default, _s) in KINDS.items():
        v = levels_raw.get(kind) if isinstance(levels_raw, dict) else None
        levels[kind] = v if v in LEVELS else default
    star_mode = raw.get("starMode")
    return {
        "desktopNotifications": _bool(raw.get("desktopNotifications"), d["desktopNotifications"]),
        "notificationDetails": _bool(raw.get("notificationDetails"), d["notificationDetails"]),
        "levels": levels,
        "quietHoursEnabled": _bool(raw.get("quietHoursEnabled"), d["quietHoursEnabled"]),
        "quietHoursStart": _hhmm(raw.get("quietHoursStart"), d["quietHoursStart"]),
        "quietHoursEnd": _hhmm(raw.get("quietHoursEnd"), d["quietHoursEnd"]),
        "quietHoursAllowUrgent": _bool(raw.get("quietHoursAllowUrgent"), d["quietHoursAllowUrgent"]),
        "pollIntervalSec": _int(raw.get("pollIntervalSec"), d["pollIntervalSec"], 60, 3600),
        "ciRepoActivityDays": _int(raw.get("ciRepoActivityDays"), d["ciRepoActivityDays"], 1, 365),
        "ignoreBots": _bool(raw.get("ignoreBots"), d["ignoreBots"]),
        "botLogins": _list(raw.get("botLogins"), _bot, 50, d["botLogins"]),
        "ignoreDrafts": _bool(raw.get("ignoreDrafts"), d["ignoreDrafts"]),
        "starMode": star_mode if star_mode in STAR_MODES else d["starMode"],
        "starDigestHours": _int(raw.get("starDigestHours"), d["starDigestHours"], 1, 168),
        "mutedRepos": _list(raw.get("mutedRepos"), clean_repo, 500, []),
        "mutedCiRepos": _list(raw.get("mutedCiRepos"), clean_repo, 500, []),
        "excludeOrgs": _list(raw.get("excludeOrgs"), clean_owner, 100, []),
        "onlyOrgs": _list(raw.get("onlyOrgs"), clean_owner, 100, []),
        "githubStatusCheck": _bool(raw.get("githubStatusCheck"), d["githubStatusCheck"]),
    }


def minutes_of(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_quiet_hours(cfg: dict, local_minutes: int) -> bool:
    """local_minutes = minutes since local midnight. Start == end means never."""
    if not cfg.get("quietHoursEnabled"):
        return False
    start, end = minutes_of(cfg["quietHoursStart"]), minutes_of(cfg["quietHoursEnd"])
    if start == end:
        return False
    if start < end:
        return start <= local_minutes < end
    return local_minutes >= start or local_minutes < end
