"""Token source chain: `gh auth token`, then GH_TOKEN / GITHUB_TOKEN.

The token lives only in memory. It is never logged, emitted, written to
disk or passed in argv. scrub() knows about it from the moment it is read.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
import time

from . import logsetup
from .sanitize import clean_text

REJECT_RETRY_S = 600.0  # a token GitHub refused is tried again after this long
GH_FALLBACKS = ("~/.local/share/mise/shims/gh", "/usr/bin/gh", "/usr/local/bin/gh")


def _valid_token(tok) -> bool:
    return (
        isinstance(tok, str)
        and 8 <= len(tok) <= 512
        and tok.isascii()
        and tok.isprintable()
        and not any(c.isspace() for c in tok)
    )


def fingerprint_of(tok: str | None) -> str:
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()[:16] if tok else ""


def find_gh() -> str | None:
    found = shutil.which("gh")
    if found:
        return found
    for cand in GH_FALLBACKS:
        p = os.path.expanduser(cand)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def token_from_gh() -> str | None:
    gh = find_gh()
    if not gh:
        return None
    env = dict(os.environ)
    env.update({"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"})
    try:
        proc = subprocess.run(
            [gh, "auth", "token", "--hostname", "github.com"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logsetup.get().info("gh auth token failed: %s", type(e).__name__)
        return None
    if proc.returncode != 0:
        return None
    try:
        tok = proc.stdout.decode("ascii", "strict").strip()
    except UnicodeDecodeError:
        return None
    if _valid_token(tok):
        logsetup.register_secret(tok)
        return tok
    return None


def token_from_env() -> str | None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        tok = os.environ.get(name, "").strip()
        if _valid_token(tok):
            logsetup.register_secret(tok)
            return tok
    return None


class Auth:
    """Holds the token and the public auth state shown in snapshots."""

    def __init__(self, providers=None, clock=time.monotonic):
        # providers: list of (source_name, callable) tried in order.
        self.providers = providers or [("gh", token_from_gh), ("env", token_from_env)]
        self.clock = clock
        self.lock = threading.RLock()
        # one reload at a time; the providers run under this, not under
        # `lock`, so reading the token never waits on `gh auth token`
        self._load_lock = threading.Lock()
        self._token: str | None = None
        # tokens GitHub refused -> when (memory only); one per provider at most
        self._rejected: dict[str, float] = {}
        self.state = "checking"
        self.source = ""
        self.login = ""
        self.avatar_url = ""
        self.scopes: list[str] = []
        self.scopes_known = False
        self.missing: dict[str, str] = {}  # feature -> scope

    def load(self) -> bool:
        """(Re-)read a token. Returns True if a usable token is available.

        The providers (`gh auth token` is a subprocess, up to 10 s) run
        outside `lock`: requests keep reading the current token meanwhile
        instead of waiting, and the new one is swapped in under the lock."""
        with self._load_lock:
            refused_source = ""
            for source, fn in self.providers:
                try:
                    tok = fn()
                except Exception as e:  # provider bugs must never kill the daemon
                    logsetup.get().warning("token provider %s failed: %s", source, logsetup.scrub(e))
                    tok = None
                if not tok:
                    continue
                logsetup.register_secret(tok)
                with self.lock:
                    if tok in self._rejected:
                        if self.clock() - self._rejected[tok] < REJECT_RETRY_S:
                            # same token GitHub refused moments ago: a later
                            # provider may hold a different, working one
                            refused_source = refused_source or source
                            continue
                        # a 401 can be transient (GitHub hiccup, SSO session
                        # refresh): give the same token another chance
                        del self._rejected[tok]
                    if tok != self._token:
                        self.scopes_known = False
                    self._token = tok
                    self.source = source
                    if self.state in ("checking", "no_token", "signed_out"):
                        self.state = "checking"
                    return True
            with self.lock:
                self._token = None
                if refused_source:
                    self.state = "signed_out"
                    self.source = refused_source
                else:
                    self.source = ""
                    self.state = "no_token"
                return False

    def token(self) -> str | None:
        with self.lock:
            return self._token

    def has_token(self) -> bool:
        with self.lock:
            return self._token is not None

    def fingerprint(self) -> str:
        """Short hash of the current token (never the token itself), used to
        notice that the account behind it may have changed."""
        with self.lock:
            return fingerprint_of(self._token)

    def mark_ok(self) -> None:
        with self.lock:
            if self._token:
                self.state = "ok"
                self._rejected.pop(self._token, None)

    def mark_rejected(self) -> None:
        with self.lock:
            if self._token:
                self._rejected[self._token] = self.clock()
                if len(self._rejected) > 8:
                    oldest = min(self._rejected, key=self._rejected.get)
                    del self._rejected[oldest]
            self._token = None
            self.state = "signed_out"

    def set_scopes(self, header) -> None:
        if header is None:
            return
        scopes = sorted({c for c in (clean_text(s, 40) for s in str(header)[:2000].split(",")) if c})
        with self.lock:
            self.scopes = scopes[:30]
            self.scopes_known = True

    def has_scope(self, *names) -> bool:
        with self.lock:
            if not self.scopes_known:
                # Fine-grained / app tokens send no X-OAuth-Scopes; let GitHub decide.
                return True
            return any(n in self.scopes for n in names)

    def set_missing(self, feature: str, scope: str | None) -> None:
        with self.lock:
            if scope:
                self.missing[feature] = scope
            else:
                self.missing.pop(feature, None)

    def public(self) -> dict:
        with self.lock:
            return {
                "state": self.state,
                "source": self.source if self.source in ("gh", "env") else "",
                "login": self.login,
                "avatarUrl": self.avatar_url,
                "scopes": list(self.scopes),
                "missing": [{"feature": f, "scope": s} for f, s in sorted(self.missing.items())],
            }
