"""Logging with token scrubbing. Every handler gets the scrub filter, and
scrub() is also applied to exception text and to every emitted line."""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import threading

_lock = threading.Lock()
_secrets: set[str] = set()

_PATTERNS = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|(?i:authorization)\s*[:=]\s*\S+(?:\s+\S+)?|(?i:bearer)\s+[A-Za-z0-9_.\-]{8,}"
    r"|(?i:token)\s+[A-Za-z0-9_]{20,})"
)

REDACTED = "[redacted]"


def register_secret(value: str | None) -> None:
    if value and len(value) >= 4:
        with _lock:
            _secrets.add(value)


def scrub_secrets(text: str) -> str:
    """Replace only registered secrets (exact match). Used on emitted lines,
    where pattern-based redaction could alter legitimate titles."""
    with _lock:
        secrets = list(_secrets)
    for s in secrets:
        if s in text:
            text = text.replace(s, REDACTED)
    return text


def scrub(text) -> str:
    if not isinstance(text, str):
        try:
            text = str(text)
        except Exception:
            return REDACTED
    with _lock:
        secrets = list(_secrets)
    for s in secrets:
        if s in text:
            text = text.replace(s, REDACTED)
    return _PATTERNS.sub(REDACTED, text)


class ScrubFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = scrub(msg)
        record.args = None
        if record.exc_info:
            import traceback

            record.exc_text = scrub("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return True


def setup(log_path: str | None, stderr_level: int = logging.WARNING) -> logging.Logger:
    logger = logging.getLogger("pingarchy")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s")
    flt = ScrubFilter()
    if log_path:
        try:
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.close(fd)
            os.chmod(log_path, 0o600)
            fh = logging.handlers.RotatingFileHandler(
                log_path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
            )
            fh.setFormatter(fmt)
            fh.addFilter(flt)
            logger.addHandler(fh)
        except OSError:
            pass
    sh = logging.StreamHandler()  # stderr: diagnostics only
    sh.setLevel(stderr_level)
    sh.setFormatter(fmt)
    sh.addFilter(flt)
    logger.addHandler(sh)
    return logger


def get() -> logging.Logger:
    return logging.getLogger("pingarchy")
