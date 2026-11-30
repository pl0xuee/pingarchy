"""NDJSON protocol: request parsing/validation and a thread-safe emitter."""

from __future__ import annotations

import io
import json
import threading

from . import logsetup
from .sanitize import ERROR_MAX, KEY_MAX, MAX_ID, REPO_RE, clean_repo, clean_text
from .version import PROTOCOL

MAX_LINE = 4 * 1024 * 1024


class CommandError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def bad(message: str) -> CommandError:
    return CommandError("bad_params", message)


def parse_line(line: str):
    """Return (id, cmd, params) or None for a malformed line.
    params may be a non-dict (validated later -> bad_params)."""
    if len(line) > MAX_LINE:
        return None
    line = line.strip()
    if not line:
        return None
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    if not isinstance(msg, dict) or not isinstance(msg.get("cmd"), str):
        return None
    rid = msg.get("id")
    if not (rid is None or isinstance(rid, str) or (isinstance(rid, int) and not isinstance(rid, bool))):
        rid = None
    if isinstance(rid, str) and len(rid) > 200:
        rid = rid[:200]
    params = msg.get("params", {})
    if params is None:
        params = {}
    return rid, msg["cmd"][:64], params


def _bool(p: dict, name: str, required: bool = True, default=False) -> bool:
    if name not in p:
        if required:
            raise bad(f"missing '{name}'")
        return default
    v = p[name]
    if not isinstance(v, bool):
        raise bad(f"'{name}' must be a boolean")
    return v


def _int(p: dict, name: str, lo: int, hi: int) -> int:
    v = p.get(name)
    if isinstance(v, bool) or not isinstance(v, int):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        else:
            raise bad(f"'{name}' must be an integer")
    if not lo <= v <= hi:
        raise bad(f"'{name}' must be between {lo} and {hi}")
    return v


def _key(p: dict) -> str:
    v = p.get("key")
    if not isinstance(v, str) or not (1 <= len(v) <= KEY_MAX):
        raise bad("'key' must be a string of 1-200 characters")
    return v


def _repo(p: dict) -> str:
    v = p.get("repo")
    if not isinstance(v, str) or not REPO_RE.match(v) or not clean_repo(v):
        raise bad("'repo' must look like owner/name")
    return v


COMMANDS = (
    "hello", "set_config", "refresh", "set_panel_open", "set_locked", "mark_read",
    "mark_all_read", "mute_thread", "snooze", "snooze_all", "dismiss", "rerun_failed",
    "approve_run", "diagnostics", "mark_activity_seen",
)


def validate(cmd: str, params) -> dict:
    if cmd not in COMMANDS:
        raise CommandError("unknown_command", f"unknown command '{cmd[:64]}'")
    if not isinstance(params, dict):
        raise bad("params must be an object")
    p = params
    if cmd == "hello":
        v = p.get("protocol")
        if isinstance(v, bool) or not isinstance(v, int):
            raise bad("'protocol' must be an integer")
        if v != PROTOCOL:
            raise CommandError("protocol_mismatch", f"backend speaks protocol {PROTOCOL}, shell asked for {v}")
        return {"protocol": v}
    if cmd == "set_config":
        if not isinstance(p.get("config"), dict):
            raise bad("'config' must be an object")
        return {"config": p["config"]}
    if cmd == "refresh":
        return {"force": _bool(p, "force", required=False)}
    if cmd == "set_panel_open":
        return {"open": _bool(p, "open")}
    if cmd == "set_locked":
        return {"locked": _bool(p, "locked")}
    if cmd in ("mark_read", "mute_thread", "dismiss"):
        return {"key": _key(p)}
    if cmd == "snooze":
        return {"key": _key(p), "minutes": _int(p, "minutes", 1, 10080)}
    if cmd == "snooze_all":
        return {"minutes": _int(p, "minutes", 0, 10080)}
    if cmd in ("rerun_failed", "approve_run"):
        return {"repo": _repo(p), "runId": _int(p, "runId", 1, MAX_ID)}
    if cmd == "mark_activity_seen":
        if "at" in p:
            return {"at": _int(p, "at", 0, MAX_ID)}
        return {}
    return {}


def reply_ok(rid, data=None) -> dict:
    return {"type": "reply", "id": rid, "ok": True, "data": data if data is not None else {}}


def reply_err(rid, code: str, message: str) -> dict:
    return {"type": "reply", "id": rid, "ok": False,
            "error": {"code": clean_text(code, 64) or "internal",
                      "message": clean_text(logsetup.scrub(message), ERROR_MAX)}}


class Emitter:
    """One writer lock for stdout. Every line is scrubbed as defence in depth.

    Lines are written as UTF-8 bytes to the stream's binary buffer when it has
    one (sys.stdout.buffer), so a non-UTF-8 locale cannot break the output.
    A plain text stream without a buffer (tests: io.StringIO) gets str."""

    def __init__(self, stream, on_broken=None):
        self.stream = getattr(stream, "buffer", stream)
        self.binary = not isinstance(self.stream, io.TextIOBase)
        self.lock = threading.Lock()
        self.on_broken = on_broken
        self.broken = False

    def send(self, obj: dict) -> bool:
        try:
            line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as e:
            logsetup.get().error("unserialisable message dropped: %s", e)
            return False
        line = logsetup.scrub_secrets(line)
        # ensure_ascii=False lets lone surrogates through: never let them raise
        data = (line + "\n").encode("utf-8", "replace")
        if len(data) - 1 > MAX_LINE:
            logsetup.get().error("message over 4 MiB dropped (type %s)", obj.get("type"))
            return False
        with self.lock:
            if self.broken:
                return False
            try:
                if self.binary:
                    self.stream.write(data)
                else:
                    self.stream.write(data.decode("utf-8"))
                self.stream.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                self.broken = True
        if self.on_broken:
            self.on_broken()
        return False

