"""
Shared progress reporting, graceful stop handling (SIGTERM/SIGINT), and atomic copy
helpers for sort-media.py, compare-media.py, and find-duplicates.py.

Stdlib-only.
"""

import json
import os
import shutil
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Callable, Optional


class StopRequested(Exception):
    """Raised when SIGTERM/SIGINT requests a graceful stop."""


class StopToken:
    """Cooperative cancellation flag wired to POSIX signals."""

    def __init__(self) -> None:
        self.requested = False

    def request(self) -> None:
        self.requested = True

    def check(self) -> None:
        if self.requested:
            raise StopRequested("Abbruch durch Benutzer angefordert.")


def install_signal_handlers(token: StopToken) -> None:
    """
    Install SIGTERM/SIGINT handlers that trigger graceful stop on the first signal
    (allowing SQLite caches to flush and temp files to clean up) and raise
    KeyboardInterrupt on a second signal.
    """

    def _handler(_signum, _frame):
        if token.requested:
            raise KeyboardInterrupt
        token.request()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except (OSError, ValueError):
            # Ignore when invoked from non-main thread (e.g. unit tests)
            pass


class ProgressReporter:
    """Throttled structured progress emitter (`@@PROGRESS <json>`) for the macOS app."""

    PREFIX = "@@PROGRESS "

    def __init__(self, enabled: bool = False, min_interval: float = 0.15) -> None:
        self.enabled = enabled
        self.min_interval = min_interval
        self._last_emit = 0.0
        self._last_phase: Optional[str] = None

    def emit(
        self,
        phase: str,
        current: int = 0,
        total: int = 0,
        detail: str = "",
        bytes_done: Optional[int] = None,
        bytes_total: Optional[int] = None,
        cache_hits: Optional[int] = None,
        force: bool = False,
    ) -> None:
        if not self.enabled:
            return

        now = time.monotonic()
        phase_changed = phase != self._last_phase
        is_complete = total > 0 and current >= total

        if not (force or phase_changed or is_complete):
            if (now - self._last_emit) < self.min_interval:
                return

        self._last_emit = now
        self._last_phase = phase

        payload = {
            "phase": phase,
            "current": current,
            "total": total,
            "detail": detail,
        }
        if bytes_done is not None:
            payload["bytes_done"] = bytes_done
        if bytes_total is not None:
            payload["bytes_total"] = bytes_total
        if cache_hits is not None:
            payload["cache_hits"] = cache_hits

        sys.stdout.write(self.PREFIX + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        sys.stdout.flush()


def atomic_copy2(
    src_path: Path,
    dst_path: Path,
    stop_token: Optional[StopToken] = None,
    chunk_size: int = 1024 * 1024,
    on_bytes: Optional[Callable[[int], None]] = None,
) -> None:
    """
    Copy src_path to dst_path atomically via a hidden sibling temp file.
    - Preserves metadata via shutil.copystat.
    - Checks stop_token between chunks for responsive cancellation.
    - Deletes the temp file on any error or cancellation so no partial file remains.
    """
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.parent / f"._fotobackup_part_{uuid.uuid4().hex}.tmp"
    try:
        with open(src_path, "rb") as src_f, open(tmp_path, "wb") as dst_f:
            while True:
                if stop_token is not None:
                    stop_token.check()
                chunk = src_f.read(chunk_size)
                if not chunk:
                    break
                dst_f.write(chunk)
                if on_bytes is not None:
                    on_bytes(len(chunk))
            dst_f.flush()
        shutil.copystat(src_path, tmp_path)
        os.replace(tmp_path, dst_path)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
