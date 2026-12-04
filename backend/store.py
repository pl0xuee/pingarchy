"""SQLite state (WAL, 0600) with forward-only migrations.

Adding schema v2 = append a function to MIGRATIONS. A corrupt database is
moved aside to state.db.corrupt-<ts> and a fresh one is created (the next
sync rebaselines silently). A database from a newer Pingarchy is moved
aside to state.db.newer-<ts> rather than being misread.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

from . import fsutil, logsetup

DB_NAME = "state.db"


def _run_statements(cur: sqlite3.Cursor, script: str) -> None:
    # executescript() would COMMIT implicitly; run statements one by one so a
    # migration is atomic inside migrate()'s transaction.
    for stmt in script.split(";"):
        if stmt.strip():
            cur.execute(stmt)


def _v1(cur: sqlite3.Cursor) -> None:
    _run_statements(
        cur,
        """
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS http_cache (
            url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT,
            body BLOB, fetched_at INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS seen_events (key TEXT PRIMARY KEY, first_seen INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS hidden (
            key TEXT PRIMARY KEY, until INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0, hidden_at INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS snapshots (
            repo TEXT NOT NULL, day TEXT NOT NULL, stars INTEGER NOT NULL, forks INTEGER NOT NULL,
            PRIMARY KEY (repo, day));
        CREATE TABLE IF NOT EXISTS followers (login TEXT PRIMARY KEY, first_seen INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS baseline (source TEXT PRIMARY KEY, at INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS held (
            key TEXT PRIMARY KEY, bucket TEXT NOT NULL, payload TEXT NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS kv_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )


# Forward-only. MIGRATIONS[i] upgrades schema version i -> i+1.
MIGRATIONS = [_v1]
SCHEMA_VERSION = len(MIGRATIONS)


class StoreTooNew(Exception):
    pass


class Store:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        if path != ":memory:":
            fsutil.touch_secure(path)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        try:
            self.conn.execute("PRAGMA busy_timeout=5000")
            if path != ":memory:":
                mode = self.conn.execute("PRAGMA journal_mode=WAL").fetchone()
                if not mode:
                    raise sqlite3.DatabaseError("cannot enable WAL")
                self.conn.execute("PRAGMA synchronous=NORMAL")
                row = self.conn.execute("PRAGMA quick_check").fetchone()
                if not row or row[0] != "ok":
                    raise sqlite3.DatabaseError("quick_check failed")
        except BaseException:
            self.conn.close()
            raise

    # ------------------------------------------------------------ schema

    def schema_version(self) -> int:
        with self.lock:
            cur = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
            )
            if not cur.fetchone():
                return 0
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            try:
                return int(row[0]) if row else 0
            except (TypeError, ValueError):
                raise sqlite3.DatabaseError("bad schema_version") from None

    def migrate(self, migrations=None) -> int:
        migrations = MIGRATIONS if migrations is None else migrations
        with self.lock:
            current = self.schema_version()
            if current > len(migrations):
                raise StoreTooNew(f"schema {current} > supported {len(migrations)}")
            for version in range(current, len(migrations)):
                cur = self.conn.cursor()
                cur.execute("BEGIN IMMEDIATE")
                try:
                    migrations[version](cur)
                    cur.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                        (str(version + 1),),
                    )
                    cur.execute("COMMIT")
                except BaseException:
                    cur.execute("ROLLBACK")
                    raise
            return len(migrations)

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------ helpers

    def _exec(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def _all(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def transaction(self):
        return _Tx(self)

    # ------------------------------------------------------------ meta / kv

    def meta_get(self, key: str, default=None):
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return row[0] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self._exec("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))

    def kv_get(self, key: str, default=None):
        row = self._one("SELECT value FROM kv_state WHERE key=?", (key,))
        if not row:
            return default
        try:
            return json.loads(row[0])
        except (ValueError, TypeError):
            return default

    def kv_set(self, key: str, value) -> None:
        self._exec(
            "INSERT OR REPLACE INTO kv_state(key, value) VALUES(?, ?)",
            (key, json.dumps(value, separators=(",", ":"))),
        )

    def kv_delete(self, key: str) -> None:
        self._exec("DELETE FROM kv_state WHERE key=?", (key,))

    # ------------------------------------------------------------ http cache

    # Account-scoped state: everything learned from one GitHub account. The
    # only kv_state kept across an account change is not about the account.
    _KEEP_KV = ("update", "snoozed_until")

    def reset_account(self) -> None:
        """Forget everything learned from the previous GitHub account: cached
        responses, items, hidden and held state, baselines, history."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for table in ("http_cache", "seen_events", "hidden", "snapshots", "followers", "baseline", "held"):
                    self.conn.execute(f"DELETE FROM {table}")
                marks = ",".join("?" * len(self._KEEP_KV))
                self.conn.execute(f"DELETE FROM kv_state WHERE key NOT IN ({marks})", self._KEEP_KV)
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def clear_http_cache(self) -> None:
        self._exec("DELETE FROM http_cache")

    def cache_get(self, url: str):
        row = self._one("SELECT etag, last_modified, body FROM http_cache WHERE url=?", (url,))
        if not row:
            return None
        return {"etag": row[0], "last_modified": row[1], "body": row[2]}

    def cache_put(self, url: str, etag, last_modified, body: bytes, now_ms: int) -> None:
        self._exec(
            "INSERT OR REPLACE INTO http_cache(url, etag, last_modified, body, fetched_at) VALUES(?,?,?,?,?)",
            (url, etag, last_modified, body, now_ms),
        )

    def cache_delete(self, url: str) -> None:
        self._exec("DELETE FROM http_cache WHERE url=?", (url,))

    def cache_prune(self, older_than_ms: int) -> None:
        self._exec("DELETE FROM http_cache WHERE fetched_at < ?", (older_than_ms,))

    # ------------------------------------------------------------ seen events

    def seen_get(self, keys) -> dict:
        keys = list(keys)
        out = {}
        for i in range(0, len(keys), 400):
            chunk = keys[i : i + 400]
            q = ",".join("?" * len(chunk))
            for k, t in self._all(f"SELECT key, first_seen FROM seen_events WHERE key IN ({q})", chunk):
                out[k] = t
        return out

    def seen_add(self, keys, now_ms: int, replace: bool = False) -> None:
        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
        with self.lock:
            self.conn.executemany(
                f"{verb} INTO seen_events(key, first_seen) VALUES(?, ?)", [(k, now_ms) for k in keys]
            )

    # ------------------------------------------------------------ hidden

    def hidden_all(self) -> dict:
        return {
            k: {"until": u, "updated_at": ua, "hidden_at": ha}
            for k, u, ua, ha in self._all("SELECT key, until, updated_at, hidden_at FROM hidden")
        }

    def hide(self, key: str, until_ms: int, updated_at_ms: int, now_ms: int) -> None:
        self._exec(
            "INSERT OR REPLACE INTO hidden(key, until, updated_at, hidden_at) VALUES(?,?,?,?)",
            (key, until_ms, updated_at_ms, now_ms),
        )

    def hide_many(self, rows, now_ms: int) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO hidden(key, until, updated_at, hidden_at) VALUES(?,?,?,?)",
                [(k, u, ua, now_ms) for k, u, ua in rows],
            )

    def restore_hidden(self, keys, before: dict) -> None:
        """Put `keys` back as they were in `before` (from hidden_all): a
        snooze stays a snooze, a key that was not hidden is shown again."""
        with self.lock:
            self.conn.executemany("DELETE FROM hidden WHERE key=?", [(k,) for k in keys])
            self.conn.executemany(
                "INSERT OR REPLACE INTO hidden(key, until, updated_at, hidden_at) VALUES(?,?,?,?)",
                [(k, b["until"], b["updated_at"], b["hidden_at"]) for k in keys if (b := before.get(k))],
            )

    def unhide(self, keys) -> None:
        with self.lock:
            self.conn.executemany("DELETE FROM hidden WHERE key=?", [(k,) for k in keys])

    def hidden_prune(self, now_ms: int, max_age_ms: int = 60 * 86400 * 1000) -> None:
        self._exec("DELETE FROM hidden WHERE hidden_at < ?", (now_ms - max_age_ms,))

    # ------------------------------------------------------------ snapshots

    def snapshot_put(self, rows, day: str) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO snapshots(repo, day, stars, forks) VALUES(?,?,?,?)",
                [(r, day, s, f) for r, s, f in rows],
            )

    def snapshot_since(self, first_day: str):
        return self._all(
            "SELECT repo, day, stars, forks FROM snapshots WHERE day >= ? ORDER BY day", (first_day,)
        )

    def snapshot_prune(self, before_day: str) -> None:
        self._exec("DELETE FROM snapshots WHERE day < ?", (before_day,))

    # ------------------------------------------------------------ followers

    def followers_all(self) -> set:
        return {r[0] for r in self._all("SELECT login FROM followers")}

    def followers_add(self, logins, now_ms: int) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO followers(login, first_seen) VALUES(?, ?)",
                [(x, now_ms) for x in logins],
            )

    def followers_replace(self, logins, now_ms: int) -> None:
        """Make the table exactly `logins`, keeping first_seen of known ones."""
        keep = set(logins)
        with self.transaction():
            gone = [(x,) for x in self.followers_all() if x not in keep]
            self.conn.executemany("DELETE FROM followers WHERE login=?", gone)
            self.conn.executemany(
                "INSERT OR IGNORE INTO followers(login, first_seen) VALUES(?, ?)",
                [(x, now_ms) for x in keep],
            )

    # ------------------------------------------------------------ baseline

    def baseline_done(self, source: str) -> bool:
        return self._one("SELECT 1 FROM baseline WHERE source=?", (source,)) is not None

    def baseline_mark(self, source: str, now_ms: int) -> None:
        self._exec("INSERT OR IGNORE INTO baseline(source, at) VALUES(?, ?)", (source, now_ms))

    # ------------------------------------------------------------ held

    def held_add(self, bucket: str, key: str, payload: dict, now_ms: int) -> None:
        self._exec(
            "INSERT OR IGNORE INTO held(key, bucket, payload, created_at) VALUES(?,?,?,?)",
            (key, bucket, json.dumps(payload, separators=(",", ":")), now_ms),
        )

    def held_list(self, bucket: str):
        out = []
        for k, p, c in self._all(
            "SELECT key, payload, created_at FROM held WHERE bucket=? ORDER BY created_at", (bucket,)
        ):
            try:
                out.append((k, json.loads(p), c))
            except ValueError:
                out.append((k, None, c))
        return out

    def held_delete(self, keys) -> None:
        with self.lock:
            self.conn.executemany("DELETE FROM held WHERE key=?", [(k,) for k in keys])

    def held_shift(self, delta_ms: int) -> None:
        """Move held created_at stamps after the wall clock stepped back."""
        self._exec("UPDATE held SET created_at = created_at + ?", (int(delta_ms),))

    def held_clear(self, bucket: str) -> None:
        self._exec("DELETE FROM held WHERE bucket=?", (bucket,))


class _Tx:
    def __init__(self, store: Store):
        self.store = store

    def __enter__(self):
        self.store.lock.acquire()
        self.store.conn.execute("BEGIN")
        return self.store

    def __exit__(self, exc_type, exc, tb):
        try:
            self.store.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.store.lock.release()
        return False


def _move_aside(path: str, tag: str) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = f"{path}.{tag}-{stamp}"
    for suffix in ("", "-wal", "-shm"):
        src = path + suffix
        if os.path.exists(src):
            try:
                os.replace(src, target + suffix)
            except OSError:
                try:
                    os.unlink(src)
                except OSError:
                    pass
    return target


def open_store(state_dir: str, migrations=None):
    """Open (and migrate) the state DB. Returns (store, note) where note
    describes a recovery, or "" when the DB opened cleanly."""
    log = logsetup.get()
    path = os.path.join(state_dir, DB_NAME)
    note = ""
    for attempt in range(2):
        store = None
        try:
            store = Store(path)
            store.migrate(migrations)
            return store, note
        except StoreTooNew as e:
            if store:
                store.close()
            moved = _move_aside(path, "newer")
            note = f"state database is from a newer version; moved to {os.path.basename(moved)}"
            log.warning("%s (%s)", note, e)
        except sqlite3.DatabaseError as e:
            if store:
                store.close()
            if attempt:
                raise
            moved = _move_aside(path, "corrupt")
            note = f"state database was corrupt; moved to {os.path.basename(moved)}"
            log.warning("%s (%s)", note, e)
    store = Store(path)
    store.migrate(migrations)
    return store, note
