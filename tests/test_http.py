import io
import socket
import time
import unittest

import support
from backend import httpclient
from backend.auth import Auth
from backend.httpclient import (
    API,
    ApiError,
    AuthFailed,
    Forbidden,
    GitHubClient,
    Offline,
    RateLimited,
    ServerError,
    TokenChanged,
    TransportError,
)
from backend.store import Store
from fake import FakeTransport

URL = API + "/user/followers?per_page=100"
_STORES = []


def tearDownModule():
    for s in _STORES:
        s.close()


def make(routes, providers=None, store=None, clock=None):
    if store is None:
        store = Store(":memory:")
        _STORES.append(store)
    if store.schema_version() == 0:
        store.migrate()
    auth = Auth(providers=providers or [("env", support.token_provider)])
    auth.load()
    clock = clock or support.Clock()
    t = FakeTransport(routes)
    return GitHubClient(t, auth, store, clock=clock), t, auth, store, clock


def route(responses, path="/user/followers", method="GET"):
    return {"method": method, "path": path, "responses": responses}


class ConditionalTests(unittest.TestCase):
    def test_etag_304_returns_cached_body_and_persists(self):
        body = [{"login": "alice"}]
        routes = [route([support.ok(body, {"ETag": 'W/"abc"'})])]
        c, t, _a, store, _ = make(routes)
        r1 = c.get(URL)
        self.assertEqual(r1.data, body)
        self.assertFalse(r1.not_modified)
        r2 = c.get(URL)
        self.assertTrue(r2.not_modified)
        self.assertEqual(r2.status, 304)
        self.assertEqual(r2.data, body)
        self.assertEqual(t.calls[1]["headers"].get("If-None-Match"), 'W/"abc"')
        # a new client on the same store (daemon restart) still sends the validator
        c2, t2, *_ = make(routes, store=store)
        r3 = c2.get(URL)
        self.assertTrue(r3.not_modified)
        self.assertEqual(r3.data, body)
        self.assertEqual(t2.calls[0]["headers"].get("If-None-Match"), 'W/"abc"')
        self.assertIsNotNone(store.cache_get(URL))

    def test_last_modified_sent_as_if_modified_since(self):
        routes = [route([support.ok([], {"Last-Modified": "Mon, 30 Nov 2026 10:00:00 GMT"}),
                         {"status": 304, "headers": {}}])]
        c, t, *_ = make(routes)
        c.get(URL)
        r = c.get(URL)
        self.assertTrue(r.not_modified)
        self.assertEqual(t.calls[1]["headers"].get("If-Modified-Since"), "Mon, 30 Nov 2026 10:00:00 GMT")

    def test_headers_and_scopes_and_poll_interval(self):
        routes = [route([support.ok([], {"X-Poll-Interval": "120"})], path="/notifications")]
        c, t, auth, *_ = make(routes)
        c.get(API + "/notifications?all=false")
        h = t.calls[0]["headers"]
        self.assertEqual(h["User-Agent"], "pingarchy/0.1.19")
        self.assertEqual(h["Accept"], "application/vnd.github+json")
        self.assertEqual(h["X-GitHub-Api-Version"], "2022-11-28")
        self.assertEqual(h["Authorization"], "Bearer " + support.TOKEN)
        self.assertEqual(c.poll_interval, 120)
        self.assertEqual(auth.scopes, ["gist", "read:org", "repo", "workflow"])
        self.assertEqual(auth.state, "ok")
        self.assertEqual(c.rate_public()["remaining"], 4900)


class RateLimitTests(unittest.TestCase):
    def test_retry_after_blocks_without_network(self):
        routes = [route([{"status": 403, "headers": {"Retry-After": "120"}, "json": {"message": "secondary"}},
                         support.ok([])])]
        c, t, _a, _s, clock = make(routes)
        with self.assertRaises(RateLimited) as cm:
            c.get(URL)
        self.assertAlmostEqual(cm.exception.until, clock() + 120)
        with self.assertRaises(RateLimited):
            c.get(URL)
        self.assertEqual(len(t.calls), 1)  # the second attempt never hit the network
        clock.advance(121)
        self.assertEqual(c.get(URL).data, [])

    def test_primary_limit_uses_reset(self):
        reset = int(support.NOW) + 900
        routes = [route([{"status": 403, "headers": {"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "5000",
                                                      "X-RateLimit-Reset": str(reset)}, "json": {"message": "API rate limit exceeded"}}])]
        c, *_ = make(routes)
        with self.assertRaises(RateLimited) as cm:
            c.get(URL)
        self.assertEqual(cm.exception.until, reset)

    def test_secondary_429_without_headers_waits_a_minute(self):
        c, _t, _a, _s, clock = make([route([{"status": 429, "headers": {}, "json": {}}])])
        with self.assertRaises(RateLimited) as cm:
            c.get(URL)
        self.assertAlmostEqual(cm.exception.until, clock() + 60)

    def test_plain_403_is_forbidden(self):
        c, *_ = make([route([{"status": 403, "headers": {}, "json": {"message": "Resource not accessible"}}])])
        with self.assertRaises(Forbidden):
            c.get(URL)

    def test_low_budget(self):
        c, *_ = make([route([support.ok([], {"X-RateLimit-Remaining": "500"})])])
        c.get(URL)
        self.assertTrue(c.low_budget())

    def test_5xx(self):
        c, *_ = make([route([{"status": 502, "headers": {}, "text": "bad gateway"}])])
        with self.assertRaises(ServerError):
            c.get(URL)


class AuthTests(unittest.TestCase):
    def test_401_with_a_new_token_stops_for_the_account_check(self):
        # A different token may be another account (gh auth switch): the
        # request is not replayed with it. The engine checks GET /user first.
        tokens = iter(["ghp_firstTOKENaaaaaaaaaaaaaaaaaaaa", "ghp_secondTOKENbbbbbbbbbbbbbbbbbb"])
        routes = [route([{"status": 401, "headers": {}, "json": {"message": "Bad credentials"}}, support.ok([])])]
        c, t, auth, *_ = make(routes, providers=[("gh", lambda: next(tokens, "ghp_secondTOKENbbbbbbbbbbbbbbbbbb"))])
        with self.assertRaises(TokenChanged):
            c.get(URL)
        self.assertEqual(len(t.calls), 1)
        self.assertTrue(auth.has_token())
        self.assertEqual(c.get(URL).data, [])
        self.assertEqual(auth.state, "ok")
        self.assertEqual(t.calls[1]["headers"]["Authorization"], "Bearer ghp_secondTOKENbbbbbbbbbbbbbbbbbb")

    def test_401_twice_signs_out(self):
        routes = [route([{"status": 401, "headers": {}, "json": {"message": "Bad credentials"}}])]
        c, t, auth, *_ = make(routes)
        with self.assertRaises(AuthFailed):
            c.get(URL)
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(auth.state, "signed_out")
        self.assertFalse(auth.has_token())
        # the same rejected token is not picked up again
        auth.load()
        self.assertEqual(auth.state, "signed_out")

    def guard_once(self):
        """Lets the first send through and refuses every later one."""
        sends = []

        class Refused(Exception):
            pass

        def guard():
            sends.append(1)
            if len(sends) > 1:
                raise Refused()
        return guard, Refused

    def test_a_write_is_not_resent_after_a_401_once_its_guard_refuses(self):
        approve = API + "/repos/o/r/actions/runs/1/approve"
        routes = [route([{"status": 401, "headers": {}, "json": {"message": "Bad credentials"}},
                         {"status": 201, "headers": {}, "json": None}], path="/repos/o/r/actions/runs/1/approve",
                        method="POST")]
        c, t, *_ = make(routes)
        guard, refused = self.guard_once()
        with self.assertRaises(refused):
            c.request("POST", approve, guard=guard)
        self.assertEqual([x["method"] for x in t.calls], ["POST"], "sent once, not again after the 401")

    def test_the_guard_runs_before_a_304_resend_too(self):
        routes = [route([{"status": 304, "headers": {}}, support.ok([])])]
        c, t, *_ = make(routes)
        guard, refused = self.guard_once()
        with self.assertRaises(refused):
            c.request("GET", URL, conditional=True, guard=guard)
        self.assertEqual(len(t.calls), 1)

    def test_the_guard_runs_last_after_the_token_read(self):
        routes = [route([{"status": 204, "headers": {}, "json": None}], path="/repos/o/r/actions/runs/1/approve",
                        method="POST")]
        c, t, auth, *_ = make(routes)
        order = []
        real_token, real_request = auth.token, t.request
        auth.token = lambda: (order.append("token"), real_token())[1]
        t.request = lambda *a, **k: (order.append("send"), real_request(*a, **k))[1]
        c.request("POST", API + "/repos/o/r/actions/runs/1/approve", guard=lambda: order.append("guard"))
        self.assertEqual(order, ["token", "guard", "send"])

    def test_a_token_reload_does_not_hold_up_token_reads(self):
        import threading
        read = []

        def provider():
            # gh auth token is still running: another thread reads the token
            th = threading.Thread(target=lambda: read.append(auth.token()))
            th.start()
            th.join(2.0)
            return "ghp_secondTOKENbbbbbbbbbbbbbbbbbb"
        c, t, auth, *_ = make([])
        auth.providers = [("gh", provider)]
        auth.load()
        self.assertEqual(len(read), 1, "the read did not wait for the reload")
        self.assertEqual(auth.token(), "ghp_secondTOKENbbbbbbbbbbbbbbbbbb")

    def test_the_guard_is_asked_again_once_connected_before_any_byte(self):
        class Sock:
            def __init__(self):
                self.sent = []

            def sendall(self, data):
                self.sent.append(data)

        class Late(httpclient.ApiError):
            pass

        def refuse():
            raise Late("out of time")
        for guard, expect_bytes in ((None, True), (lambda: None, True), (refuse, False)):
            conn = httpclient._TrackedHTTPSConnection("api.github.com")
            conn.sock = sock = Sock()  # connected (and TLS done) by now
            httpclient._conn_local.guard = guard
            try:
                if expect_bytes:
                    conn.send(b"POST /x HTTP/1.1\r\n\r\n")
                    conn.send(b"{}")
                else:
                    with self.assertRaises(Late):
                        conn.send(b"POST /x HTTP/1.1\r\n\r\n")
            finally:
                httpclient._conn_local.guard = None
            self.assertEqual(bool(sock.sent), expect_bytes)

    def connecting(self, t, during):
        """Runs `during` while the transport is connecting, then asks the
        connection-level check exactly as the real connection would before
        its first byte. A refused check means nothing is sent."""
        real = t.request

        def request(*a, **k):
            during()
            httpclient._conn_local.guard()
            return real(*a, **k)
        t.request = request

    def test_a_bound_write_is_not_sent_if_the_token_changes_while_connecting(self):
        from backend.auth import fingerprint_of
        path = "/repos/o/r/actions/runs/1/approve"
        c, t, auth, *_ = make([route([{"status": 201, "headers": {}, "json": None}], path=path, method="POST")])
        account = fingerprint_of(auth.token())
        self.connecting(t, lambda: setattr(auth, "_token", "ghp_secondTOKENbbbbbbbbbbbbbbbbbb"))
        with self.assertRaises(httpclient.AccountChanged):
            c.request("POST", API + path, account=account)
        self.assertEqual(t.calls, [])

    def test_a_write_is_not_sent_if_the_rate_limit_hits_while_connecting(self):
        path = "/repos/o/r/actions/runs/1/approve"
        c, t, _a, _s, clock = make([route([{"status": 201, "headers": {}, "json": None}], path=path, method="POST")])
        self.connecting(t, lambda: c._block(clock() + 60))
        with self.assertRaises(RateLimited):
            c.request("POST", API + path)
        self.assertEqual(t.calls, [])

    def test_a_write_follows_no_redirect(self):
        import urllib.request
        h = httpclient._RefuseForeignRedirects()
        new = API + "/repos/o/renamed/actions/runs/1/approve"
        for method in ("POST", "PATCH", "PUT", "DELETE"):
            req = urllib.request.Request(API + "/repos/o/r/actions/runs/1/approve", data=b"{}", method=method)
            self.assertIsNone(h.redirect_request(req, None, 301, "Moved", {}, new), method)
        get = urllib.request.Request(URL)
        self.assertIsNotNone(h.redirect_request(get, None, 301, "Moved", {}, API + "/user/followers"))

    def test_no_token(self):
        auth = Auth(providers=[("gh", lambda: None), ("env", lambda: None)])
        auth.load()
        self.assertEqual(auth.state, "no_token")


class TransportTests(unittest.TestCase):
    def test_offline(self):
        c, *_ = make([route([{"error": "offline"}])])
        with self.assertRaises(Offline):
            c.get(URL)

    def test_exception_text_never_contains_token(self):
        class Leaky:
            def request(self, *a, **k):
                raise TransportError("other", "failure while sending Bearer " + support.TOKEN)

        c, *_ = make([])
        c.transport = Leaky()
        with self.assertRaises(ApiError) as cm:
            c.get(URL)
        self.assertNotIn(support.TOKEN, str(cm.exception))

    def test_only_api_urls(self):
        self.assertTrue(httpclient.is_api_url("https://api.github.com/notifications"))
        for bad in ("http://api.github.com/x", "https://api.github.com.evil.invalid/x", "https://evil.invalid/",
                    "https://api.github.com:444/x", "https://user@api.github.com/x"):
            self.assertFalse(httpclient.is_api_url(bad), bad)
        c, t, *_ = make([])
        with self.assertRaises(ApiError):
            c.request("GET", "https://evil.invalid/steal")
        self.assertEqual(t.calls, [])

    def test_foreign_redirect_refused(self):
        h = httpclient._RefuseForeignRedirects()
        with self.assertRaises(TransportError) as cm:
            h.redirect_request(None, None, 302, "Found", {}, "https://evil.invalid/x")
        self.assertEqual(cm.exception.kind, "redirect")

    def test_body_cap(self):
        far = time.monotonic() + 60
        with self.assertRaises(TransportError) as cm:
            httpclient._read_capped(io.BytesIO(b"x" * (httpclient.MAX_BODY + 1)), far)
        self.assertEqual(cm.exception.kind, "too_large")
        self.assertEqual(len(httpclient._read_capped(io.BytesIO(b"abc"), far)), 3)

    def test_body_read_stops_at_deadline(self):
        with self.assertRaises(TransportError) as cm:
            httpclient._read_capped(io.BytesIO(b"abc"), time.monotonic() - 1)
        self.assertEqual(cm.exception.kind, "offline")

    def test_watchdog_unblocks_a_stalled_read(self):
        # A server that sends nothing: the read would sit for the socket
        # timeout over and over. The watchdog cuts it off at the deadline.
        a, b = socket.socketpair()
        try:
            a.settimeout(10)
            start = time.monotonic()
            with httpclient._Watchdog(0.2) as dog:
                dog.attach(a)
                self.assertEqual(a.recv(10), b"")
            self.assertTrue(dog.expired)
            self.assertLess(time.monotonic() - start, 5)
        finally:
            a.close()
            b.close()

    def test_watchdog_cancelled_in_time(self):
        with httpclient._Watchdog(0.2) as dog:
            pass
        time.sleep(0.3)
        self.assertFalse(dog.expired)

    def test_connections_report_their_socket(self):
        conn = httpclient._TrackedHTTPSConnection("api.github.com")
        self.assertIs(conn._create_connection, httpclient._create_tracked_connection)

    def test_next_link_must_be_api(self):
        self.assertEqual(httpclient.next_link({"link": '<https://api.github.com/x?page=2>; rel="next"'}),
                         "https://api.github.com/x?page=2")
        self.assertIsNone(httpclient.next_link({"link": '<https://evil.invalid/x?page=2>; rel="next"'}))


if __name__ == "__main__":
    unittest.main()
