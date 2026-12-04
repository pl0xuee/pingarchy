"""HTTPS client for api.github.com only.

- Transport is injectable (tests use a fake; nothing else touches sockets).
- Conditional requests (ETag / If-Modified-Since) persisted in http_cache;
  a 304 returns the cached body.
- Rate limit, Retry-After, secondary limits, 401 re-read, offline detection.
- Redirects to any host other than api.github.com are refused; writes
  follow no redirect at all.
- 30 s timeouts, 5 MiB body cap.
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from . import logsetup
from .auth import fingerprint_of
from .version import USER_AGENT

API = "https://api.github.com"
API_HOST = "api.github.com"
MAX_BODY = 5 * 1024 * 1024
TIMEOUT = 30
# Wall-clock limit for one request, connect to last body byte. TIMEOUT only
# bounds each socket operation, so a server trickling bytes could otherwise
# hold a request (and the worker) open indefinitely.
DEADLINE = 60


# ----------------------------------------------------------------- errors


class TransportError(Exception):
    def __init__(self, kind: str, message: str = ""):
        super().__init__(message or kind)
        self.kind = kind  # offline | tls | too_large | redirect | other


class ApiError(Exception):
    code = "github_error"

    def __init__(self, message: str, status: int = 0):
        super().__init__(logsetup.scrub(message)[:300])
        self.status = status


class Offline(ApiError):
    code = "offline"


class RateLimited(ApiError):
    code = "rate_limited"

    def __init__(self, message: str, until: float, status: int = 0):
        super().__init__(message, status)
        self.until = until


class AuthFailed(ApiError):
    code = "signed_out"


class TokenChanged(AuthFailed):
    """A 401 led to a different token (gh auth switch, re-login). The request
    is not retried with it: the engine first checks which account it is."""


class AccountChanged(AuthFailed):
    """A request was bound to one verified GitHub account, but the token now
    in use is a different (or not yet verified) one. Nothing was sent. Like
    any auth problem it stops the current sync; the next tick checks the
    account again before fetching anything."""
    code = "account_changed"


class NoToken(ApiError):
    code = "no_token"


class Forbidden(ApiError):
    code = "forbidden"


class NotFound(ApiError):
    code = "not_found"


class ServerError(ApiError):
    code = "server_error"


class BadResponse(ApiError):
    code = "bad_response"


# ----------------------------------------------------------------- transport


class HttpResult:
    __slots__ = ("status", "headers", "body")

    def __init__(self, status: int, headers: dict, body: bytes):
        self.status = status
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.body = body or b""


def is_api_url(url) -> bool:
    if not isinstance(url, str) or not url.startswith(API + "/"):
        return False
    p = urlsplit(url)
    return p.scheme == "https" and p.hostname == API_HOST and p.port is None and not p.username


class _RefuseForeignRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_api_url(newurl):
            raise TransportError("redirect", "refused redirect to a non-GitHub-API host")
        if req.get_method() not in ("GET", "HEAD"):
            # A write is sent once, to the URL it was made for: a redirect
            # is not followed (urllib would replay a POST as a GET), it is
            # returned as the 3xx response and fails the action.
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_capped(fp, deadline: float) -> bytes:
    chunks, size = [], 0
    read = getattr(fp, "read1", fp.read)
    while True:
        if time.monotonic() > deadline:
            raise TransportError("offline", "request took too long")
        chunk = read(64 * 1024)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_BODY:
            raise TransportError("too_large", "response body exceeds 5 MiB")
        chunks.append(chunk)


_conn_local = threading.local()


class _Watchdog:
    """Shuts down the request's socket once DEADLINE passes. That unblocks a
    read stuck anywhere: TLS handshake, headers or body."""

    def __init__(self, seconds: float):
        self.expired = False
        self.sock = None
        self.lock = threading.Lock()
        self.timer = threading.Timer(seconds, self._fire)
        self.timer.daemon = True

    def _shutdown(self):
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _fire(self):
        with self.lock:
            self.expired = True
            self._shutdown()

    def attach(self, sock):
        with self.lock:
            self.sock = sock
            if self.expired:
                self._shutdown()

    def __enter__(self):
        _conn_local.dog = self
        self.timer.start()
        return self

    def __exit__(self, *exc):
        self.timer.cancel()
        _conn_local.dog = None
        return False


def _create_tracked_connection(*args, **kwargs):
    sock = socket.create_connection(*args, **kwargs)
    dog = getattr(_conn_local, "dog", None)
    if dog is not None:
        dog.attach(sock)  # before the TLS handshake, which can stall too
    return sock


class _TrackedHTTPSConnection(http.client.HTTPSConnection):
    """Hands its raw socket to the current request's watchdog, and asks the
    request's guard once more after connecting (DNS, TCP, TLS can take a
    while), right before the first byte of the request is written."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _create_tracked_connection
        self._guarded = False

    def send(self, data):
        if not self._guarded:
            if self.sock is None and self.auto_open:
                self.connect()
            guard = getattr(_conn_local, "guard", None)
            if guard is not None:
                guard()  # may refuse (raise): nothing has been written yet
            self._guarded = True
        super().send(data)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_TrackedHTTPSConnection, req, context=self._context)


_OFFLINE_ERRNOS = {
    errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ECONNREFUSED, errno.ECONNRESET,
    errno.ECONNABORTED, errno.ETIMEDOUT, errno.ENETDOWN, errno.EPIPE,
}


def _classify(exc: BaseException) -> TransportError:
    if isinstance(exc, TransportError):
        return exc
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, TransportError):
        return reason
    if isinstance(reason, ssl.SSLCertVerificationError):
        return TransportError("tls", "TLS certificate verification failed")
    if isinstance(reason, (socket.gaierror, socket.herror)):
        return TransportError("offline", "DNS lookup failed")
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return TransportError("offline", "connection timed out")
    if isinstance(reason, (ConnectionError, http.client.RemoteDisconnected)):
        return TransportError("offline", "connection failed")
    if isinstance(reason, ssl.SSLError):
        return TransportError("tls", "TLS error")
    if isinstance(reason, OSError) and reason.errno in _OFFLINE_ERRNOS:
        return TransportError("offline", "network unreachable")
    if isinstance(reason, http.client.HTTPException):
        return TransportError("offline", "connection interrupted")
    return TransportError("other", type(reason).__name__)


class UrllibTransport:
    """The only code path that opens network connections."""

    def __init__(self):
        ctx = ssl.create_default_context()
        self.opener = urllib.request.build_opener(
            _HTTPSHandler(context=ctx), _RefuseForeignRedirects()
        )

    def request(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> HttpResult:
        if not is_api_url(url):
            raise TransportError("redirect", "refused non-GitHub-API URL")
        req = urllib.request.Request(url, data=body, method=method)
        for k, v in headers.items():
            req.add_header(k, v)
        deadline = time.monotonic() + DEADLINE
        with _Watchdog(DEADLINE) as dog:
            try:
                return self._send(req, timeout, deadline)
            except TransportError:
                raise
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
                if dog.expired:
                    raise TransportError("offline", "request took too long") from None
                raise _classify(e) from None

    def _send(self, req, timeout: float, deadline: float) -> HttpResult:
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                if not is_api_url(resp.geturl()):
                    raise TransportError("redirect", "refused redirect")
                return HttpResult(resp.status, dict(resp.headers.items()), _read_capped(resp, deadline))
        except urllib.error.HTTPError as e:
            try:
                data = _read_capped(e, deadline) if e.fp else b""
            except TransportError:
                raise
            except Exception:
                data = b""
            hdrs = dict(e.headers.items()) if e.headers else {}
            return HttpResult(e.code, hdrs, data)


# ----------------------------------------------------------------- client


class Response:
    __slots__ = ("status", "data", "headers", "not_modified", "body", "cache_entry")

    def __init__(self, status, data, headers, not_modified=False, body=b"", cache_entry=None):
        self.status = status
        self.data = data
        self.headers = headers
        self.not_modified = not_modified
        self.body = body
        # (url, etag, last_modified, body, fetched_at_ms) not yet written to
        # http_cache because the caller asked to commit it itself.
        self.cache_entry = cache_entry


def _int_header(headers: dict, name: str):
    try:
        return int(headers.get(name, ""))
    except ValueError:
        return None


def _retry_after(headers: dict, now: float):
    v = headers.get("retry-after")
    if not v:
        return None
    v = v.strip()
    if v.isdigit():
        return now + min(int(v), 6 * 3600)
    try:
        return min(parsedate_to_datetime(v).timestamp(), now + 6 * 3600)
    except (TypeError, ValueError, IndexError):
        return None


MIN_BLOCK_S = 60.0


def _floor_block(until: float, now: float) -> float:
    """A rate-limit block lasts at least MIN_BLOCK_S: Retry-After: 0, a tiny
    value or a stale/skewed reset would otherwise let forced sources hammer
    GitHub again straight away (GitHub asks for >= 1 minute on secondary limits)."""
    return max(float(until), now + MIN_BLOCK_S)


def _api_message(body: bytes) -> str:
    try:
        d = json.loads(body.decode("utf-8", "replace"))
        if isinstance(d, dict) and isinstance(d.get("message"), str):
            return d["message"][:200]
    except ValueError:
        pass
    return ""


class GitHubClient:
    def __init__(self, transport, auth, store, clock=time.time):
        self.transport = transport
        self.auth = auth
        self.store = store
        self.clock = clock
        self.lock = threading.Lock()
        self.rate: dict[str, dict] = {}
        self.blocked_until = 0.0
        self.poll_interval = 60
        self.log = logsetup.get()
        # per-thread default account binding (see bound())
        self._binding = threading.local()

    @contextlib.contextmanager
    def bound(self, account: str):
        """Bind every request made by this thread inside the block to the
        account `account` (a verified token fingerprint), as if each passed
        account=. The engine fetches a whole sync this way, so a token that
        changes mid-sync (gh auth switch, a re-read after a 401 on another
        thread) can never mix another account's data into this one."""
        prev = getattr(self._binding, "account", None)
        self._binding.account = account
        try:
            yield
        finally:
            self._binding.account = prev

    # ---------------------------------------------------------- state

    def rate_public(self) -> dict:
        with self.lock:
            core = self.rate.get("core") or {}
        return {
            "remaining": int(core.get("remaining", 0)),
            "limit": int(core.get("limit", 0)),
            "resetAt": int(core.get("reset", 0)) * 1000,
        }

    def rate_all(self) -> dict:
        with self.lock:
            return {k: dict(v) for k, v in self.rate.items()}

    def low_budget(self) -> bool:
        with self.lock:
            for r in self.rate.values():
                lim = r.get("limit", 0)
                if lim and r.get("remaining", lim) < 0.15 * lim:
                    return True
        return False

    def blocked(self) -> float:
        with self.lock:
            return self.blocked_until if self.blocked_until > self.clock() else 0.0

    def _note_rate(self, headers: dict) -> None:
        remaining = _int_header(headers, "x-ratelimit-remaining")
        limit = _int_header(headers, "x-ratelimit-limit")
        reset = _int_header(headers, "x-ratelimit-reset")
        if remaining is None or limit is None:
            return
        resource = headers.get("x-ratelimit-resource", "core")[:20] or "core"
        with self.lock:
            self.rate[resource] = {"remaining": remaining, "limit": limit, "reset": reset or 0}

    def clamp_block(self, latest: float) -> None:
        """Cap a block after the wall clock stepped back (see Engine._check_clock)."""
        with self.lock:
            if self.blocked_until > latest:
                self.blocked_until = latest

    def _block(self, until: float) -> None:
        with self.lock:
            self.blocked_until = max(self.blocked_until, until)

    # ---------------------------------------------------------- core

    def _send(self, method, url, body, extra_headers, account=None, guard=None):
        token = self.auth.token()
        if not token:
            raise NoToken("no GitHub token")
        if account is not None and fingerprint_of(token) != account:
            # checked against the very token that goes into the header below
            raise AccountChanged("the GitHub account changed; the action was not sent")
        headers = {
            "Authorization": "Bearer " + token,
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        headers.update(extra_headers)

        def last_check() -> None:
            # Everything that decides whether this request may go out, asked
            # again at the last moment: here, after everything that can wait
            # (the token read above), and once connected, right before the
            # first byte is written (_TrackedHTTPSConnection). Each raises to
            # stop it, on every send and re-send.
            if account is not None and self.auth.token() != token:
                # the token was swapped meanwhile (another account, maybe
                # verified already): not sent with the old one
                raise AccountChanged("the GitHub account changed; the action was not sent")
            blocked = self.blocked()
            if blocked:
                raise RateLimited("GitHub API rate limit reached", blocked)
            if guard is not None:
                guard()  # the caller's: deadline, shutdown, verified account

        last_check()
        _conn_local.guard = last_check
        try:
            return self.transport.request(method, url, headers, body, TIMEOUT)
        except ApiError:
            raise  # the guard refused
        except TransportError as e:
            if e.kind == "offline":
                raise Offline(str(e)) from None
            raise ApiError(f"network error: {e}") from None
        except Exception as e:  # defensive: never leak exception text with secrets
            raise ApiError(f"network error: {type(e).__name__}") from None
        finally:
            _conn_local.guard = None

    def request(self, method: str, url: str, json_body=None, conditional: bool = False,
                defer_cache: bool = False, account: str | None = None, guard=None) -> Response:
        """defer_cache: do not store a fresh 200 in http_cache; the caller
        commits it with commit_cache() once the whole multi-request fetch
        succeeded, so a later failure cannot leave a validator behind that
        answers 304 for data that was never stored.
        account: token fingerprint the request is bound to. If the token in
        use is not that one, nothing is sent (AccountChanged).
        guard: called right before each time the request is sent, the first
        time and any re-send (after a 401, or a 304 without validators); it
        raises to stop the request there, so nothing more goes out."""
        if account is None:
            account = getattr(self._binding, "account", None)
        if not url.startswith("https://"):
            url = API + url
        if not is_api_url(url):
            raise ApiError("refused non-GitHub-API URL")
        now = self.clock()
        blocked = self.blocked()
        if blocked:
            raise RateLimited("GitHub API rate limit reached", blocked)
        body = None
        if json_body is not None:
            body = json.dumps(json_body, separators=(",", ":")).encode("utf-8")

        cached = None
        extra = {}
        if conditional and method == "GET":
            cached = self.store.cache_get(url)
            if cached and cached.get("body") is not None:
                if cached.get("etag"):
                    extra["If-None-Match"] = cached["etag"]
                if cached.get("last_modified"):
                    extra["If-Modified-Since"] = cached["last_modified"]
            else:
                cached = None

        res = self._send(method, url, body, extra, account, guard)
        if res.status == 401:
            self.log.info("401 from GitHub; re-reading token")
            before = self.auth.fingerprint()
            self.auth.load()
            if not self.auth.has_token():
                self.auth.mark_rejected()
                raise AuthFailed("GitHub rejected the token", 401)
            if self.auth.fingerprint() != before:
                raise TokenChanged("the GitHub token changed", 401)
            res = self._send(method, url, body, extra, account, guard)
            if res.status == 401:
                self.auth.mark_rejected()
                raise AuthFailed("GitHub rejected the token", 401)

        h = res.headers
        self._note_rate(h)
        if "x-oauth-scopes" in h:
            self.auth.set_scopes(h["x-oauth-scopes"])
        if url.startswith(API + "/notifications") and method == "GET":
            pi = _int_header(h, "x-poll-interval")
            if pi:
                self.poll_interval = max(1, min(pi, 3600))

        st = res.status
        if 200 <= st < 300 or st == 304:
            self.auth.mark_ok()
        if st == 304:
            if cached is None:
                # 304 without our validators: retry unconditionally once
                return self.request(method, url, json_body, conditional=False, defer_cache=defer_cache,
                                    account=account, guard=guard)
            raw = cached["body"]
            return Response(304, self._parse(raw), h, not_modified=True, body=raw)
        if 200 <= st < 300:
            entry = None
            if conditional and method == "GET" and (h.get("etag") or h.get("last-modified")):
                entry = (url, h.get("etag"), h.get("last-modified"), res.body, int(now * 1000))
            data = self._parse(res.body)
            if entry and not defer_cache:
                self.store.cache_put(*entry)
                entry = None
            return Response(st, data, h, body=res.body, cache_entry=entry)
        if st in (403, 429):
            until = None
            remaining = _int_header(h, "x-ratelimit-remaining")
            ra = _retry_after(h, now)
            msg = _api_message(res.body)
            if ra is not None:
                until = ra
            elif remaining == 0:
                reset = _int_header(h, "x-ratelimit-reset") or int(now + 60)
                until = min(float(reset), now + 2 * 3600)
            elif st == 429 or "rate limit" in msg.lower():
                until = now + 60  # secondary limit without headers: wait a minute
            if until is not None:
                until = _floor_block(until, now)
                self._block(until)
                raise RateLimited("GitHub API rate limit reached", until, st)
            raise Forbidden(msg or "forbidden", st)
        if st == 404:
            raise NotFound(_api_message(res.body) or "not found", st)
        if st >= 500:
            raise ServerError(f"GitHub returned HTTP {st}", st)
        raise ApiError(_api_message(res.body) or f"GitHub returned HTTP {st}", st)

    @staticmethod
    def _parse(raw: bytes):
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise BadResponse("GitHub returned invalid JSON") from None

    def get(self, url: str, conditional: bool = True, defer_cache: bool = False) -> Response:
        return self.request("GET", url, conditional=conditional, defer_cache=defer_cache)

    def commit_cache(self, res: Response) -> None:
        if res is not None and res.cache_entry:
            self.store.cache_put(*res.cache_entry)
            res.cache_entry = None

    def drop_cache(self, url: str) -> None:
        self.store.cache_delete(url)

    def graphql(self, query: str, variables: dict | None = None):
        """Returns (data, errors). Raises on transport/HTTP problems and on a
        GraphQL-level rate limit."""
        res = self.request("POST", API + "/graphql", {"query": query, "variables": variables or {}})
        d = res.data if isinstance(res.data, dict) else {}
        errors = d.get("errors") if isinstance(d.get("errors"), list) else []
        for e in errors:
            if isinstance(e, dict) and e.get("type") == "RATE_LIMITED":
                reset = _int_header(res.headers, "x-ratelimit-reset")
                now = self.clock()
                until = _floor_block(float(reset) if reset else now + 60, now)
                self._block(until)
                raise RateLimited("GitHub GraphQL rate limit reached", until)
        data = d.get("data") if isinstance(d.get("data"), dict) else None
        if data is None and errors:
            msg = errors[0].get("message", "") if isinstance(errors[0], dict) else ""
            if any(isinstance(e, dict) and e.get("type") in ("INSUFFICIENT_SCOPES", "FORBIDDEN") for e in errors):
                return None, errors
            raise ApiError(f"GraphQL error: {str(msg)[:150]}")
        return data, errors


def next_link(headers: dict) -> str | None:
    """rel="next" from a Link header, only if it points at the API."""
    link = headers.get("link", "")
    for part in link.split(","):
        seg = part.split(";")
        if len(seg) < 2:
            continue
        url = seg[0].strip().strip("<>")
        if any(s.strip() == 'rel="next"' for s in seg[1:]) and is_api_url(url):
            return url
    return None


def last_page(headers: dict) -> int:
    link = headers.get("link", "")
    for part in link.split(","):
        seg = part.split(";")
        if len(seg) >= 2 and any(s.strip() == 'rel="last"' for s in seg[1:]):
            url = seg[0].strip().strip("<>")
            from urllib.parse import parse_qs

            q = parse_qs(urlsplit(url).query)
            try:
                return max(1, min(int(q.get("page", ["1"])[0]), 1000))
            except ValueError:
                return 1
    return 1


def http_date(ts: float) -> str:
    return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(ts))
