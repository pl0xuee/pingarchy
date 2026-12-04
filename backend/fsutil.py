"""Owner-only state files that never follow a symlink.

Everything Pingarchy keeps on disk lives in one directory (the state dir).
It must be a real directory owned by this user with no group or other
access, and every file in it is opened with O_NOFOLLOW and checked the same
way, so a planted symlink or a loosened permission can't redirect or expose
the cache, the log or the lock.
"""

from __future__ import annotations

import os
import stat


class UnsafeState(Exception):
    """The state directory or a file in it is not safe to use."""


def _check(st: os.stat_result, path: str, want_dir: bool) -> None:
    kind_ok = stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISREG(st.st_mode)
    if not kind_ok:
        raise UnsafeState(f"{path} is not a {'directory' if want_dir else 'regular file'}")
    if st.st_uid != os.getuid():
        raise UnsafeState(f"{path} is not owned by this user")


def secure_dir(path: str) -> str:
    """Create path (mode 0700) if needed; refuse a symlink, a non-directory
    or another user's directory, and tighten it to 0700."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise UnsafeState(f"{path} is not a directory Pingarchy can use ({e.strerror})") from None
    try:
        _check(os.fstat(fd), path, want_dir=True)
        if os.fstat(fd).st_mode & 0o077:
            os.fchmod(fd, 0o700)
        if os.fstat(fd).st_mode & 0o077:
            raise UnsafeState(f"{path} could not be made private")
    finally:
        os.close(fd)
    return path


def secure_file(path: str, flags: int = os.O_RDWR) -> int:
    """Open (creating, mode 0600) a regular file this user owns, never
    through a symlink, and tighten it to 0600. Returns the fd."""
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise UnsafeState(f"{path} cannot be opened safely ({e.strerror})") from None
    try:
        st = os.fstat(fd)
        _check(st, path, want_dir=False)
        if st.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def touch_secure(path: str) -> None:
    os.close(secure_file(path))
