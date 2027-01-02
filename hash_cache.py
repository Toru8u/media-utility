"""
Persistent SQLite Hash Cache (hash_cache.py)

Caches partial (head+tail 64 KB) and full SHA-256 hashes keyed by:
  (resolved_path, size_bytes, mtime_ns)

Speeds up repeated comparisons and duplicate scans across large SSD/NAS archives
by avoiding redundant reads over SMB/external disks. Fails gracefully to a no-op
in-memory cache if the cache directory or database cannot be opened.
"""

import logging
import sqlite3
import time
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_CACHE_PATH = Path.home() / ".cache" / "foto-backup" / "hash_cache.sqlite"


class HashCache:
    """SQLite-backed hash cache indexed by (path, size_bytes, mtime_ns)."""

    def __init__(self, cache_path: Optional[Path] = DEFAULT_CACHE_PATH, enabled: bool = True):
        self.enabled = enabled and cache_path is not None
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self.hits = 0
        self.misses = 0
        self._conn: Optional[sqlite3.Connection] = None
        self._dirty = 0

        if not self.enabled or self.cache_path is None:
            return

        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.cache_path), timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_hashes (
                    path TEXT PRIMARY KEY,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    partial_sha256 TEXT,
                    full_sha256 TEXT,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()
            self._conn = conn
        except Exception as exc:
            logger.warning("Hash cache unavailable (%s); continuing without cache.", exc)
            self.enabled = False
            self._conn = None

    def _lookup(self, path: Path, size_bytes: int, mtime_ns: int) -> Tuple[Optional[str], Optional[str]]:
        if self._conn is None:
            return None, None
        key = str(path)
        try:
            row = self._conn.execute(
                "SELECT size_bytes, mtime_ns, partial_sha256, full_sha256 FROM file_hashes WHERE path = ?",
                (key,),
            ).fetchone()
        except sqlite3.Error as exc:
            logger.debug("Hash cache read failed for %s: %s", key, exc)
            return None, None

        if row is None:
            return None, None
        cached_size, cached_mtime, partial_sha, full_sha = row
        if cached_size != size_bytes or cached_mtime != mtime_ns:
            return None, None
        return partial_sha, full_sha

    def get_partial(self, path: Path, size_bytes: int, mtime_ns: int) -> Optional[str]:
        if not self.enabled:
            return None
        partial_sha, _ = self._lookup(path, size_bytes, mtime_ns)
        if partial_sha is not None:
            self.hits += 1
            return partial_sha
        self.misses += 1
        return None

    def get_full(self, path: Path, size_bytes: int, mtime_ns: int) -> Optional[str]:
        if not self.enabled:
            return None
        _, full_sha = self._lookup(path, size_bytes, mtime_ns)
        if full_sha is not None:
            self.hits += 1
            return full_sha
        self.misses += 1
        return None

    def set_partial(self, path: Path, size_bytes: int, mtime_ns: int, partial_sha256: str) -> None:
        if self._conn is None:
            return
        now = int(time.time())
        key = str(path)
        try:
            existing_partial, existing_full = self._lookup(path, size_bytes, mtime_ns)
            full_to_keep = existing_full if existing_partial == partial_sha256 else existing_full
            self._conn.execute(
                """
                INSERT INTO file_hashes (path, size_bytes, mtime_ns, partial_sha256, full_sha256, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    partial_sha256 = excluded.partial_sha256,
                    full_sha256 = excluded.full_sha256,
                    updated_at = excluded.updated_at
                """,
                (key, size_bytes, mtime_ns, partial_sha256, full_to_keep, now),
            )
            self._maybe_commit()
        except sqlite3.Error as exc:
            logger.debug("Hash cache write failed for %s: %s", key, exc)

    def set_full(self, path: Path, size_bytes: int, mtime_ns: int, full_sha256: str) -> None:
        if self._conn is None:
            return
        now = int(time.time())
        key = str(path)
        try:
            existing_partial, _ = self._lookup(path, size_bytes, mtime_ns)
            self._conn.execute(
                """
                INSERT INTO file_hashes (path, size_bytes, mtime_ns, partial_sha256, full_sha256, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    partial_sha256 = excluded.partial_sha256,
                    full_sha256 = excluded.full_sha256,
                    updated_at = excluded.updated_at
                """,
                (key, size_bytes, mtime_ns, existing_partial, full_sha256, now),
            )
            self._maybe_commit()
        except sqlite3.Error as exc:
            logger.debug("Hash cache write failed for %s: %s", key, exc)

    def record_move(self, old_path: Path, new_path: Path, size_bytes: int, mtime_ns: int) -> None:
        """Preserve cached hashes when a file is moved/renamed on the same volume."""
        if self._conn is None:
            return
        old_key = str(old_path)
        new_key = str(new_path)
        if old_key == new_key:
            return
        try:
            row = self._conn.execute(
                "SELECT partial_sha256, full_sha256 FROM file_hashes WHERE path = ? AND size_bytes = ?",
                (old_key, size_bytes),
            ).fetchone()
            self._conn.execute("DELETE FROM file_hashes WHERE path = ?", (old_key,))
            if row is not None:
                self._conn.execute(
                    """
                    INSERT INTO file_hashes (path, size_bytes, mtime_ns, partial_sha256, full_sha256, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        size_bytes = excluded.size_bytes,
                        mtime_ns = excluded.mtime_ns,
                        partial_sha256 = excluded.partial_sha256,
                        full_sha256 = excluded.full_sha256,
                        updated_at = excluded.updated_at
                    """,
                    (new_key, size_bytes, mtime_ns, row[0], row[1], int(time.time())),
                )
            self._maybe_commit()
        except sqlite3.Error as exc:
            logger.debug("Hash cache move update failed (%s -> %s): %s", old_key, new_key, exc)

    def _maybe_commit(self) -> None:
        self._dirty += 1
        if self._dirty >= 50:
            self.flush()

    def flush(self) -> None:
        if self._conn is not None and self._dirty > 0:
            try:
                self._conn.commit()
            except sqlite3.Error as exc:
                logger.debug("Hash cache commit failed: %s", exc)
            self._dirty = 0

    def close(self) -> None:
        if self._conn is not None:
            self.flush()
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None

    def __enter__(self) -> "HashCache":
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.close()
