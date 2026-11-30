"""Notification decision rules (docs/PROTOCOL.md, "notify").

The engine hands in candidate events whose items already passed the item
filters (muted repo / CI repo, org filters, bots, drafts). This module
applies dedupe, baseline, levels, snooze, quiet hours (+ away release),
the 24 h gap summary, >3 coalescing and star modes, and returns `notify`
payloads ready to emit.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .config import in_quiet_hours
from .kinds import URGENT_KINDS

SOFT_WINDOW_MS = 24 * 3600 * 1000
SUMMARY_EXAMPLES = 5


@dataclass
class Event:
    kind: str
    item: dict                      # public Item shape
    keys: list                      # hard dedupe keys (forever)
    soft_keys: list = field(default_factory=list)  # cross-source aliases (24 h window)
    source: str = ""
    baseline: bool = False          # record silently
    ci_wfb: str = ""                # workflow+branch id for ci_recovered bookkeeping

    @property
    def urgent(self) -> bool:
        return self.kind in URGENT_KINDS


def _sort_examples(items):
    return sorted(items, key=lambda it: (0 if it["kind"] in URGENT_KINDS else 1, -int(it.get("updatedAt", 0))))


def make_payload(mode: str, items: list) -> dict:
    counts: dict[str, int] = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    examples = items if mode == "single" else _sort_examples(items)[:SUMMARY_EXAMPLES]
    return {
        "mode": mode,
        "items": examples[:1] if mode == "single" else examples,
        "counts": counts,
        "total": len(items),
        "urgent": any(it["kind"] in URGENT_KINDS for it in items),
    }


class Policy:
    def __init__(self, store, clock=time.time, localtime=time.localtime):
        self.store = store
        self.clock = clock
        self.localtime = localtime

    # ---------------------------------------------------------- helpers

    def in_quiet(self, cfg: dict, now: float) -> bool:
        lt = self.localtime(now)
        return in_quiet_hours(cfg, lt.tm_hour * 60 + lt.tm_min)

    @staticmethod
    def _wants_desktop(cfg: dict, kind: str) -> str:
        """'notify' | 'digest' | 'drop' for an event of this kind."""
        level = cfg["levels"].get(kind, "off")
        if kind == "star":
            if level == "off":
                return "drop"
            mode = cfg["starMode"]
            if mode == "each":
                return "notify"
            if mode == "digest":
                return "digest"
            return "drop"
        if kind == "milestone":
            return "notify" if level == "notify" and cfg["starMode"] != "off" else "drop"
        return "notify" if level == "notify" else "drop"

    # ---------------------------------------------------------- main entry

    def process(self, events: list, cfg: dict, snoozed_until: float = 0.0, gap: bool = False):
        """Returns (payloads, outcomes) where outcomes maps id(event) ->
        'duplicate' | 'baseline' | 'dropped' | 'held' | 'emitted'."""
        now = self.clock()
        now_ms = int(now * 1000)
        outcomes: dict[int, str] = {}
        immediate: list[Event] = []
        all_hard = [k for e in events for k in e.keys]
        all_soft = [k for e in events for k in e.soft_keys]
        seen = self.store.seen_get(all_hard + all_soft) if events else {}
        batch_seen: set[str] = set()

        quiet = self.in_quiet(cfg, now)
        snoozed = snoozed_until > now
        for ev in events:
            if any(k in seen or k in batch_seen for k in ev.keys):
                outcomes[id(ev)] = "duplicate"
                continue
            soft_hit = any(
                (k in batch_seen) or (k in seen and now_ms - seen[k] < SOFT_WINDOW_MS) for k in ev.soft_keys
            )
            self.store.seen_add(ev.keys, now_ms)
            if ev.soft_keys:
                self.store.seen_add(ev.soft_keys, now_ms, replace=True)
            batch_seen.update(ev.keys)
            batch_seen.update(ev.soft_keys)
            if soft_hit:
                outcomes[id(ev)] = "duplicate"
                continue
            if ev.baseline:
                outcomes[id(ev)] = "baseline"
                continue
            want = self._wants_desktop(cfg, ev.kind)
            if want == "drop" or not cfg["desktopNotifications"]:
                outcomes[id(ev)] = "dropped"
                continue
            if want == "digest":
                self.store.held_add("star", "star|" + ev.keys[0], {"item": ev.item}, now_ms)
                outcomes[id(ev)] = "held"
                continue
            if snoozed:
                outcomes[id(ev)] = "dropped"
                continue
            if quiet and not (ev.urgent and cfg["quietHoursAllowUrgent"]):
                self.store.held_add("away", "away|" + ev.keys[0], {"item": ev.item}, now_ms)
                outcomes[id(ev)] = "held"
                continue
            immediate.append(ev)
            outcomes[id(ev)] = "emitted"

        payloads = []
        if immediate:
            items = [e.item for e in immediate]
            if (gap and len(items) >= 2) or len(items) > 3:
                payloads.append(make_payload("summary", items))
            else:
                payloads.extend(make_payload("single", [it]) for it in items)
        return payloads, outcomes

    # ---------------------------------------------------------- timers

    def housekeeping(self, cfg: dict, snoozed_until: float = 0.0, relevant=None) -> list:
        """Away release when quiet hours end; star digest. `relevant(item)`
        may veto held items that were since hidden or muted."""
        now = self.clock()
        now_ms = int(now * 1000)
        out = []
        quiet = self.in_quiet(cfg, now)
        snoozed = snoozed_until > now

        away = self.store.held_list("away")
        if away and not cfg["desktopNotifications"]:
            self.store.held_clear("away")
        elif away and not quiet and not snoozed:
            items = [p["item"] for _k, p, _c in away if p and isinstance(p.get("item"), dict)]
            if relevant:
                items = [it for it in items if relevant(it)]
            self.store.held_delete([k for k, _p, _c in away])
            if items:
                out.append(make_payload("away", items))

        stars = self.store.held_list("star")
        if stars:
            mode = cfg["starMode"]
            if mode in ("off", "milestones") or cfg["levels"].get("star") == "off" or not cfg["desktopNotifications"]:
                self.store.held_clear("star")
            elif not quiet and not snoozed:
                period_ms = cfg["starDigestHours"] * 3600 * 1000
                last = int(self.store.kv_get("star_digest_at", 0) or 0)
                oldest = min(c for _k, _p, c in stars)
                if mode == "each" or (now_ms - oldest >= period_ms and now_ms - last >= period_ms):
                    items = [p["item"] for _k, p, _c in stars if p and isinstance(p.get("item"), dict)]
                    if relevant:
                        items = [it for it in items if relevant(it)]
                    self.store.held_delete([k for k, _p, _c in stars])
                    if items:
                        self.store.kv_set("star_digest_at", now_ms)
                        out.append(make_payload("summary", items))
        return out

    def next_timer(self, cfg: dict) -> float | None:
        """Seconds until the star digest could fire (None if nothing held)."""
        stars = self.store.held_list("star")
        if not stars:
            return None
        period = cfg["starDigestHours"] * 3600
        last = int(self.store.kv_get("star_digest_at", 0) or 0) / 1000
        oldest = min(c for _k, _p, c in stars) / 1000
        due = max(oldest + period, last + period)
        return max(0.0, due - self.clock())
