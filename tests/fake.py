"""Fake transport for tests. It lives under tests/ and the backend never
imports it: tests/fake_daemon.py hands it to the Daemon directly.

routes.json:
  {"token": "ghp_x...",            # optional fake token (served as GH_TOKEN-like "env" source)
   "routes": [
     {"method": "GET", "path": "/notifications",   # prefix of path+query
      "contains": "...",                           # optional substring of the request body (GraphQL)
      "responses": [{"status": 200, "headers": {...}, "json": ..., "file": "x.json",
                     "error": "offline"}]}         # consumed in order, last one repeats
   ]}

A response whose headers carry an ETag answers 304 when the request sends a
matching If-None-Match, like GitHub. The file is re-read when it changes.
Header names in drop_on_304 (top-level "dropOn304" in routes.json, e.g.
["link"]) are left out of 304 answers, to simulate a 304 without pagination
links.
"""

from __future__ import annotations

import json
import os
import threading

from backend.httpclient import API, HttpResult, TransportError


class FakeTransport:
    def __init__(self, routes=None, base_dir: str | None = None, log_path: str | None = None):
        self.lock = threading.Lock()
        self.base_dir = base_dir
        self.log_path = log_path
        self.calls: list[dict] = []
        self._mtime = None
        self._token = None
        self.routes: list[dict] = []
        self.counters: dict[int, int] = {}
        self.drop_on_304: set[str] = set()
        if routes is not None:
            self.set_routes(routes)

    @classmethod
    def from_dir(cls, path: str, log_path: str | None = None) -> "FakeTransport":
        t = cls(base_dir=path, log_path=log_path)
        t._reload(force=True)
        return t

    def token(self) -> str | None:
        self._reload()
        return self._token

    def set_routes(self, routes) -> None:
        with self.lock:
            if isinstance(routes, dict):
                self._token = routes.get("token")
                drop = routes.get("dropOn304")
                if isinstance(drop, list):
                    self.drop_on_304 = {str(x).lower() for x in drop}
                routes = routes.get("routes", [])
            else:
                self._token = None
            self.routes = list(routes)
            self.counters = {}

    def _reload(self, force: bool = False) -> None:
        if not self.base_dir:
            return
        p = os.path.join(self.base_dir, "routes.json")
        try:
            m = os.stat(p).st_mtime_ns
        except OSError:
            return
        if force or m != self._mtime:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            self._mtime = m
            self.set_routes(data)

    def _match(self, method: str, url: str, body: bytes | None):
        rel = url[len(API):] if url.startswith(API) else url
        text = body.decode("utf-8", "replace") if body else ""
        for i, r in enumerate(self.routes):
            if r.get("method", "GET") != method:
                continue
            if not rel.startswith(r.get("path", "")):
                continue
            if r.get("exact") and rel != r.get("path"):
                continue
            c = r.get("contains")
            if c and c not in text:
                continue
            return i, r
        return None, None

    def request(self, method, url, headers, body, timeout) -> HttpResult:
        self._reload()
        with self.lock:
            entry = {"method": method, "url": url, "headers": dict(headers),
                     "body": body.decode("utf-8", "replace") if body else ""}
            self.calls.append(entry)
            if self.log_path:
                safe = dict(entry)
                safe["headers"] = {k: v for k, v in headers.items() if k.lower() != "authorization"}
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(safe) + "\n")
            idx, route = self._match(method, url, body)
            if route is None:
                return HttpResult(404, {}, b'{"message":"Not Found (fake)"}')
            responses = route.get("responses") or [{"status": 200, "json": None}]
            n = self.counters.get(idx, 0)
            self.counters[idx] = n + 1
            resp = responses[min(n, len(responses) - 1)]
        if resp.get("error"):
            raise TransportError(resp["error"], resp.get("message", resp["error"]))
        hdrs = {str(k).lower(): str(v) for k, v in (resp.get("headers") or {}).items()}
        etag = hdrs.get("etag")
        req_h = {k.lower(): v for k, v in headers.items()}
        if etag and req_h.get("if-none-match") == etag:
            return HttpResult(304, {k: v for k, v in hdrs.items() if k not in self.drop_on_304}, b"")
        if "file" in resp and self.base_dir:
            with open(os.path.join(self.base_dir, resp["file"]), "rb") as f:
                data = f.read()
        elif "text" in resp:
            data = resp["text"].encode("utf-8")
        elif "json" in resp:
            data = json.dumps(resp["json"]).encode("utf-8") if resp["json"] is not None else b""
        else:
            data = b""
        return HttpResult(int(resp.get("status", 200)), hdrs, data)
