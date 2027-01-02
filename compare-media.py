"""
Media Directory Comparator & 2-Way Master/Backup Sync (compare-media.py)

Compares two media directories by CONTENT — not just by filename:
  1. Fast size index (st_size) — unique sizes are immediately classified.
  2. Partial hash (first 64 KB + last 64 KB for files > 128 KB), then full SHA-256.
  3. Persistent SQLite Hash-Cache (~/.cache/foto-backup/hash_cache.sqlite) keyed by
     (path, size_bytes, mtime_ns) so repeated NAS/SSD scans take seconds.

Modes:
  - 1-Way (default, backwards compatible): src_dir -> dest_dir
    Lists files missing in dest_dir and optionally copies them preserving relative paths.
  - 2-Way Master/Backup (--two-way): Master (e.g. SSD) <-> Backup (e.g. NAS)
    * identical_same_path: same path & SHA-256 on both sides.
    * relocated_files: byte-identical file exists on Backup at a different path;
      --align-structure moves/renames it on Backup to match Master (two-phase safe rename
      for swaps/chains, removes empty old parent folders, zero re-copying, zero duplicates).
    * new_files: only on Master -> copy Master -> Backup (collision-safe _001).
    * only_in_backup_files: only on Backup -> optionally copy Backup -> Master (--pull-from-backup).
    * Zero deletes, zero overwrites!

Usage:
    python compare-media.py <master_or_src> <backup_or_dest> [--two-way]
                            [--align-structure] [--pull-from-backup]
                            [--apply] [--yes] [--dry-run]
                            [--files-from FILE] [--relocate-from FILE] [--pull-from FILE]
                            [--cache-file FILE] [--no-cache]
                            [--json] [--json-out FILE] [--all-files] [--log-file FILE]
"""

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None

try:
    from hash_cache import DEFAULT_CACHE_PATH, HashCache
except ImportError:
    DEFAULT_CACHE_PATH = None
    HashCache = None

try:
    from progress_reporter import (
        ProgressReporter,
        StopRequested,
        StopToken,
        atomic_copy2,
        install_signal_handlers,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from progress_reporter import (
        ProgressReporter,
        StopRequested,
        StopToken,
        atomic_copy2,
        install_signal_handlers,
    )

SUPPORTED_MEDIA_EXTENSIONS: Set[str] = {
    "jpg",
    "jpeg",
    "png",
    "heic",
    "heif",
    "mov",
    "mp4",
}

PARTIAL_HASH_BYTES = 64 * 1024
PARTIAL_HASH_THRESHOLD = PARTIAL_HASH_BYTES * 2
FULL_HASH_CHUNK_BYTES = 64 * 1024

logger = logging.getLogger(__name__)


def _load_version() -> str:
    """Read application version from repository VERSION file."""
    version_file = Path(__file__).resolve().parent / "VERSION"
    try:
        value = version_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    return "1.4.0"


__version__ = _load_version()


def setup_logging(log_file: Optional[str] = None, quiet_console: bool = False) -> None:
    """Configure console and optional file logging."""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    if not quiet_console:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    if log_file:
        log_path = Path(log_file)
        if log_path.parent and str(log_path.parent) not in ("", "."):
            log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)


def format_bytes(size_bytes: int) -> str:
    """Format byte size into a human-readable string."""
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size_bytes} B"


def compute_partial_sha256(file_path: Path, size_bytes: int) -> str:
    """Compute SHA-256 of the first 64 KB and last 64 KB of a file."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        digest.update(f.read(PARTIAL_HASH_BYTES))
        if size_bytes > PARTIAL_HASH_THRESHOLD:
            f.seek(-PARTIAL_HASH_BYTES, os.SEEK_END)
            digest.update(f.read(PARTIAL_HASH_BYTES))
    return digest.hexdigest()


def compute_full_sha256(file_path: Path) -> str:
    """Compute full streaming SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(FULL_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def collect_media_files(
    root_dir: Path,
    all_files: bool = False,
    progress: Optional[ProgressReporter] = None,
    phase: str = "",
    stop_token: Optional[StopToken] = None,
) -> List[Tuple[str, Path, int, int]]:
    """
    Recursively collect non-hidden files under root_dir.
    Returns sorted list of (relative_posix_path, absolute_path, size_bytes, mtime_ns).
    """
    results: List[Tuple[str, Path, int, int]] = []
    for current_root, dirnames, filenames in os.walk(root_dir):
        if stop_token is not None:
            stop_token.check()
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current_path = Path(current_root)
        for name in sorted(filenames):
            if stop_token is not None:
                stop_token.check()
            if name.startswith("."):
                continue
            full_path = current_path / name
            if not full_path.is_file():
                continue
            if not all_files:
                ext = full_path.suffix.lstrip(".").lower()
                if ext not in SUPPORTED_MEDIA_EXTENSIONS:
                    continue
            try:
                st = full_path.stat()
            except OSError as exc:
                logger.warning("Could not stat %s: %s", full_path, exc)
                continue
            rel_path = full_path.relative_to(root_dir).as_posix()
            results.append((rel_path, full_path, st.st_size, st.st_mtime_ns))
            if progress is not None and phase:
                progress.emit(phase=phase, current=len(results), total=0, detail=rel_path)
    if progress is not None and phase:
        progress.emit(phase=phase, current=len(results), total=0, detail="", force=True)
    results.sort(key=lambda item: item[0].lower())
    return results


def paths_overlap(src_dir: Path, dest_dir: Path) -> bool:
    """Return True if src_dir and dest_dir are identical or nested inside each other."""
    src_resolved = src_dir.resolve()
    dest_resolved = dest_dir.resolve()
    if src_resolved == dest_resolved:
        return True
    try:
        src_resolved.relative_to(dest_resolved)
        return True
    except ValueError:
        pass
    try:
        dest_resolved.relative_to(src_resolved)
        return True
    except ValueError:
        return False


def propose_target_rel_path(
    rel_path: str, dest_dir: Path, reserved_rel_paths: Set[str]
) -> Tuple[str, bool]:
    """
    Propose a non-overwriting relative destination path (Variante A: keep relative structure).
    Returns (proposed_rel_posix_path, name_collision_flag).
    """
    rel = Path(rel_path)
    parent = rel.parent
    stem = rel.stem
    suffix = rel.suffix

    for counter in range(0, 1000):
        candidate_name = f"{stem}{suffix}" if counter == 0 else f"{stem}_{counter:03d}{suffix}"
        candidate_rel = (parent / candidate_name).as_posix() if str(parent) != "." else candidate_name
        candidate_abs = dest_dir / candidate_rel
        if candidate_rel not in reserved_rel_paths and not candidate_abs.exists():
            reserved_rel_paths.add(candidate_rel)
            return candidate_rel, counter > 0

    raise RuntimeError(f"Too many filename collisions for {rel_path}")


@dataclass
class CompareNewFile:
    rel_path: str
    abs_path: str
    proposed_rel_path: str
    size_bytes: int
    name_collision: bool


@dataclass
class ComparePresentFile:
    rel_path: str
    matched_dest_rel_path: str
    size_bytes: int


@dataclass
class CompareSourceDuplicate:
    rel_path: str
    duplicate_of_rel_path: str
    size_bytes: int


@dataclass
class CompareRelocatedFile:
    master_rel_path: str
    backup_rel_path: str
    backup_abs_path: str
    target_backup_rel_path: str
    size_bytes: int
    target_occupied: bool


@dataclass
class CompareOnlyInBackupFile:
    rel_path: str
    abs_path: str
    proposed_rel_path: str
    size_bytes: int
    name_collision: bool


@dataclass
class CompareSummary:
    source_total: int
    already_present: int
    new_count: int
    source_duplicates: int
    new_total_bytes: int
    identical_same_path: int = 0
    relocated_count: int = 0
    only_in_backup_count: int = 0
    only_in_backup_bytes: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


@dataclass
class CompareReport:
    version: str
    mode: str
    src_dir: str
    dest_dir: str
    summary: CompareSummary
    new_files: List[CompareNewFile]
    already_present_files: List[ComparePresentFile]
    source_duplicate_files: List[CompareSourceDuplicate]
    relocated_files: List[CompareRelocatedFile]
    only_in_backup_files: List[CompareOnlyInBackupFile]

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


class MediaComparator:
    """Fast 2-stage content-based comparator supporting 1-way and 2-way Master/Backup modes."""

    def __init__(
        self,
        src_dir: str,
        dest_dir: str,
        all_files: bool = False,
        cache: Optional["HashCache"] = None,
        progress: Optional[ProgressReporter] = None,
        stop_token: Optional[StopToken] = None,
    ):
        self.src_dir = Path(src_dir).resolve()
        self.dest_dir = Path(dest_dir).resolve()
        self.all_files = all_files
        self.cache = cache
        self.progress = progress
        self.stop_token = stop_token
        self._partial_cache: Dict[Path, str] = {}
        self._full_cache: Dict[Path, str] = {}
        self._meta: Dict[Path, Tuple[int, int]] = {}

    def _register_meta(self, path: Path, size_bytes: int, mtime_ns: int) -> None:
        self._meta[path] = (size_bytes, mtime_ns)

    def _get_partial(self, path: Path, size_bytes: int) -> str:
        cached = self._partial_cache.get(path)
        if cached is not None:
            return cached
        meta = self._meta.get(path)
        if meta is None:
            st = path.stat()
            meta = (st.st_size, st.st_mtime_ns)
            self._meta[path] = meta
        if self.cache is not None:
            db_cached = self.cache.get_partial(path, meta[0], meta[1])
            if db_cached is not None:
                self._partial_cache[path] = db_cached
                return db_cached
        digest = compute_partial_sha256(path, size_bytes)
        self._partial_cache[path] = digest
        if self.cache is not None:
            self.cache.set_partial(path, meta[0], meta[1], digest)
        return digest

    def _get_full(self, path: Path) -> str:
        cached = self._full_cache.get(path)
        if cached is not None:
            return cached
        meta = self._meta.get(path)
        if meta is None:
            st = path.stat()
            meta = (st.st_size, st.st_mtime_ns)
            self._meta[path] = meta
        if self.cache is not None:
            db_cached = self.cache.get_full(path, meta[0], meta[1])
            if db_cached is not None:
                self._full_cache[path] = db_cached
                return db_cached
        digest = compute_full_sha256(path)
        self._full_cache[path] = digest
        if self.cache is not None:
            self.cache.set_full(path, meta[0], meta[1], digest)
        return digest

    def _files_equal(self, path_a: Path, path_b: Path, size_bytes: int) -> bool:
        if size_bytes > PARTIAL_HASH_THRESHOLD:
            if self._get_partial(path_a, size_bytes) != self._get_partial(path_b, size_bytes):
                return False
        return self._get_full(path_a) == self._get_full(path_b)

    def _find_content_match(
        self,
        src_abs: Path,
        size_bytes: int,
        candidates: List[Tuple[str, Path]],
        exclude_rels: Optional[Set[str]] = None,
    ) -> Optional[str]:
        if not candidates:
            return None
        for cand_rel, cand_abs in candidates:
            if exclude_rels and cand_rel in exclude_rels:
                continue
            if self._files_equal(src_abs, cand_abs, size_bytes):
                return cand_rel
        return None

    def compare(self, show_progress: bool = False) -> CompareReport:
        """1-way content comparison: src_dir -> dest_dir."""
        logger.info("Scanning destination directory: %s", self.dest_dir)
        dest_entries = collect_media_files(
            self.dest_dir,
            all_files=self.all_files,
            progress=self.progress,
            phase="Scanne Ziel",
            stop_token=self.stop_token,
        )
        dest_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        for rel_path, abs_path, size_bytes, mtime_ns in dest_entries:
            self._register_meta(abs_path, size_bytes, mtime_ns)
            dest_by_size[size_bytes].append((rel_path, abs_path))
        logger.info("Indexed %d file(s) in destination", len(dest_entries))

        logger.info("Scanning source directory: %s", self.src_dir)
        src_entries = collect_media_files(
            self.src_dir,
            all_files=self.all_files,
            progress=self.progress,
            phase="Scanne Quelle",
            stop_token=self.stop_token,
        )
        for _rel, abs_path, size_bytes, mtime_ns in src_entries:
            self._register_meta(abs_path, size_bytes, mtime_ns)
        logger.info("Found %d file(s) in source to compare", len(src_entries))

        iterator = (
            tqdm(src_entries, desc="Comparing files", unit="file")
            if (show_progress and tqdm is not None)
            else src_entries
        )

        new_files: List[CompareNewFile] = []
        already_present: List[ComparePresentFile] = []
        source_duplicates: List[CompareSourceDuplicate] = []
        new_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        reserved_targets: Set[str] = set()
        total_src = len(src_entries)

        for idx, (src_rel, src_abs, size_bytes, _mtime) in enumerate(iterator, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Vergleiche Inhalte",
                    current=idx,
                    total=total_src,
                    detail=src_rel,
                    cache_hits=self.cache.hits if self.cache is not None else None,
                )
            matched_dest = self._find_content_match(
                src_abs, size_bytes, dest_by_size.get(size_bytes, [])
            )
            if matched_dest is not None:
                already_present.append(
                    ComparePresentFile(
                        rel_path=src_rel,
                        matched_dest_rel_path=matched_dest,
                        size_bytes=size_bytes,
                    )
                )
                continue

            matched_src = self._find_content_match(
                src_abs, size_bytes, new_by_size.get(size_bytes, [])
            )
            if matched_src is not None:
                source_duplicates.append(
                    CompareSourceDuplicate(
                        rel_path=src_rel,
                        duplicate_of_rel_path=matched_src,
                        size_bytes=size_bytes,
                    )
                )
                continue

            proposed_rel, name_collision = propose_target_rel_path(
                src_rel, self.dest_dir, reserved_targets
            )
            new_by_size[size_bytes].append((src_rel, src_abs))
            new_files.append(
                CompareNewFile(
                    rel_path=src_rel,
                    abs_path=str(src_abs),
                    proposed_rel_path=proposed_rel,
                    size_bytes=size_bytes,
                    name_collision=name_collision,
                )
            )

        summary = CompareSummary(
            source_total=len(src_entries),
            already_present=len(already_present),
            new_count=len(new_files),
            source_duplicates=len(source_duplicates),
            new_total_bytes=sum(item.size_bytes for item in new_files),
            cache_hits=self.cache.hits if self.cache is not None else 0,
            cache_misses=self.cache.misses if self.cache is not None else 0,
        )
        return CompareReport(
            version=__version__,
            mode="one_way",
            src_dir=str(self.src_dir),
            dest_dir=str(self.dest_dir),
            summary=summary,
            new_files=new_files,
            already_present_files=already_present,
            source_duplicate_files=source_duplicates,
            relocated_files=[],
            only_in_backup_files=[],
        )

    def compare_two_way(self, show_progress: bool = False) -> CompareReport:
        """
        2-way Master/Backup comparison in a single scan:
          - src_dir  = Master (e.g. SSD)
          - dest_dir = Backup (e.g. NAS)
        """
        logger.info("Scanning Master (SSD): %s", self.src_dir)
        master_entries = collect_media_files(
            self.src_dir,
            all_files=self.all_files,
            progress=self.progress,
            phase="Scanne Master (SSD)",
            stop_token=self.stop_token,
        )
        for _rel, abs_path, size_bytes, mtime_ns in master_entries:
            self._register_meta(abs_path, size_bytes, mtime_ns)
        logger.info("Indexed %d file(s) in Master", len(master_entries))

        logger.info("Scanning Backup (NAS): %s", self.dest_dir)
        backup_entries = collect_media_files(
            self.dest_dir,
            all_files=self.all_files,
            progress=self.progress,
            phase="Scanne Backup (NAS)",
            stop_token=self.stop_token,
        )
        backup_by_rel: Dict[str, Tuple[Path, int]] = {}
        backup_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        for rel_path, abs_path, size_bytes, mtime_ns in backup_entries:
            self._register_meta(abs_path, size_bytes, mtime_ns)
            backup_by_rel[rel_path] = (abs_path, size_bytes)
            backup_by_size[size_bytes].append((rel_path, abs_path))
        logger.info("Indexed %d file(s) in Backup", len(backup_entries))

        already_present: List[ComparePresentFile] = []
        relocated_files: List[CompareRelocatedFile] = []
        new_files: List[CompareNewFile] = []
        source_duplicates: List[CompareSourceDuplicate] = []
        only_in_backup_files: List[CompareOnlyInBackupFile] = []

        matched_backup_rels: Set[str] = set()
        unmatched_master: List[Tuple[str, Path, int]] = []
        master_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        identical_same_path = 0

        # Pass 1: Same relative path & same byte size -> verify content
        master_iter = (
            tqdm(master_entries, desc="Pass 1 (same path)", unit="file")
            if (show_progress and tqdm is not None)
            else master_entries
        )
        total_master = len(master_entries)
        for idx, (m_rel, m_abs, m_size, _m_mtime) in enumerate(master_iter, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Pass 1/2: Vergleiche gleiche Pfade",
                    current=idx,
                    total=total_master,
                    detail=m_rel,
                    cache_hits=self.cache.hits if self.cache is not None else None,
                )
            master_by_size[m_size].append((m_rel, m_abs))
            b_info = backup_by_rel.get(m_rel)
            if b_info is not None and b_info[1] == m_size:
                if self._files_equal(m_abs, b_info[0], m_size):
                    matched_backup_rels.add(m_rel)
                    identical_same_path += 1
                    already_present.append(
                        ComparePresentFile(
                            rel_path=m_rel,
                            matched_dest_rel_path=m_rel,
                            size_bytes=m_size,
                        )
                    )
                    continue
            unmatched_master.append((m_rel, m_abs, m_size))

        # Pass 2: Unmatched Master files -> relocated / duplicate / only_in_master
        new_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        reserved_backup_targets: Set[str] = set()
        reloc_iter = (
            tqdm(unmatched_master, desc="Pass 2 (matching)", unit="file")
            if (show_progress and tqdm is not None)
            else unmatched_master
        )
        total_unmatched = len(unmatched_master)
        for idx, (m_rel, m_abs, m_size) in enumerate(reloc_iter, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Pass 2/2: Suche Umbenennungen & neue Dateien",
                    current=idx,
                    total=total_unmatched,
                    detail=m_rel,
                    cache_hits=self.cache.hits if self.cache is not None else None,
                )
            # Prefer an unmatched Backup file (so we can relocate it to match Master)
            unmatched_match = self._find_content_match(
                m_abs,
                m_size,
                backup_by_size.get(m_size, []),
                exclude_rels=matched_backup_rels,
            )
            if unmatched_match is not None:
                matched_backup_rels.add(unmatched_match)
                b_abs, _ = backup_by_rel[unmatched_match]
                target_exists = (self.dest_dir / m_rel).exists() or (m_rel in reserved_backup_targets)
                reserved_backup_targets.add(m_rel)
                relocated_files.append(
                    CompareRelocatedFile(
                        master_rel_path=m_rel,
                        backup_rel_path=unmatched_match,
                        backup_abs_path=str(b_abs),
                        target_backup_rel_path=m_rel,
                        size_bytes=m_size,
                        target_occupied=target_exists,
                    )
                )
                continue

            # Already matched on Backup (meaning Master has a duplicate copy)?
            any_backup_match = self._find_content_match(
                m_abs, m_size, backup_by_size.get(m_size, [])
            )
            if any_backup_match is not None:
                already_present.append(
                    ComparePresentFile(
                        rel_path=m_rel,
                        matched_dest_rel_path=any_backup_match,
                        size_bytes=m_size,
                    )
                )
                continue

            # Internal duplicate among new Master files?
            dup_master = self._find_content_match(m_abs, m_size, new_by_size.get(m_size, []))
            if dup_master is not None:
                source_duplicates.append(
                    CompareSourceDuplicate(
                        rel_path=m_rel,
                        duplicate_of_rel_path=dup_master,
                        size_bytes=m_size,
                    )
                )
                continue

            proposed_rel, name_collision = propose_target_rel_path(
                m_rel, self.dest_dir, reserved_backup_targets
            )
            new_by_size[m_size].append((m_rel, m_abs))
            new_files.append(
                CompareNewFile(
                    rel_path=m_rel,
                    abs_path=str(m_abs),
                    proposed_rel_path=proposed_rel,
                    size_bytes=m_size,
                    name_collision=name_collision,
                )
            )

        # Pass 3: Remaining unmatched Backup files -> only_in_backup (if absent from Master)
        reserved_master_targets: Set[str] = set()
        remaining_backup = [e for e in backup_entries if e[0] not in matched_backup_rels]
        total_remaining_backup = len(remaining_backup)
        for idx, (b_rel, b_abs, b_size, _b_mtime) in enumerate(remaining_backup, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Prüfe Dateien nur auf Backup",
                    current=idx,
                    total=total_remaining_backup,
                    detail=b_rel,
                    cache_hits=self.cache.hits if self.cache is not None else None,
                )
            master_match = self._find_content_match(
                b_abs, b_size, master_by_size.get(b_size, [])
            )
            if master_match is not None:
                # Extra duplicate sitting on Backup — never delete in compare mode
                continue
            proposed_rel, name_collision = propose_target_rel_path(
                b_rel, self.src_dir, reserved_master_targets
            )
            only_in_backup_files.append(
                CompareOnlyInBackupFile(
                    rel_path=b_rel,
                    abs_path=str(b_abs),
                    proposed_rel_path=proposed_rel,
                    size_bytes=b_size,
                    name_collision=name_collision,
                )
            )

        summary = CompareSummary(
            source_total=len(master_entries),
            already_present=len(already_present),
            new_count=len(new_files),
            source_duplicates=len(source_duplicates),
            new_total_bytes=sum(item.size_bytes for item in new_files),
            identical_same_path=identical_same_path,
            relocated_count=len(relocated_files),
            only_in_backup_count=len(only_in_backup_files),
            only_in_backup_bytes=sum(item.size_bytes for item in only_in_backup_files),
            cache_hits=self.cache.hits if self.cache is not None else 0,
            cache_misses=self.cache.misses if self.cache is not None else 0,
        )
        return CompareReport(
            version=__version__,
            mode="two_way",
            src_dir=str(self.src_dir),
            dest_dir=str(self.dest_dir),
            summary=summary,
            new_files=new_files,
            already_present_files=already_present,
            source_duplicate_files=source_duplicates,
            relocated_files=relocated_files,
            only_in_backup_files=only_in_backup_files,
        )


def _prune_empty_parents(start_dir: Path, stop_root: Path) -> None:
    """Remove empty parent directories up to (but never including) stop_root."""
    current = start_dir
    stop_resolved = stop_root.resolve()
    while True:
        try:
            if current.resolve() == stop_resolved:
                break
            current.relative_to(stop_resolved)
            # Only remove if truly empty (ignoring nothing so hidden files stay safe)
            if any(current.iterdir()):
                break
            current.rmdir()
            current = current.parent
        except (ValueError, OSError):
            break


def relocate_backup_files(
    items: List[CompareRelocatedFile],
    backup_dir: Path,
    dry_run: bool = False,
    cache: Optional["HashCache"] = None,
    progress: Optional[ProgressReporter] = None,
    stop_token: Optional[StopToken] = None,
) -> Tuple[int, int]:
    """
    Safely move/rename existing files inside backup_dir to match Master's relative paths.
    Uses a two-phase temp rename when a target is occupied by another file being moved
    in the same batch (supports swaps & rename chains without overwriting!).
    Returns (relocated_count, failed_count).
    """
    if not items:
        return 0, 0

    if dry_run:
        for item in items:
            logger.info(
                "[DRY RUN] Would align on Backup: %s -> %s (%s)",
                item.backup_rel_path,
                item.target_backup_rel_path,
                format_bytes(item.size_bytes),
            )
        return len(items), 0

    backup_root = backup_dir.resolve()
    source_set = {item.backup_rel_path for item in items}

    # Filter out unsafe targets occupied by unrelated files (never overwrite!)
    plan: List[Tuple[CompareRelocatedFile, Path, Path]] = []
    failed = 0
    for item in items:
        src_path = Path(item.backup_abs_path)
        dst_path = backup_root / item.target_backup_rel_path
        if dst_path.exists() and item.target_backup_rel_path not in source_set:
            logger.error(
                "Skipping relocation %s -> %s: target already occupied by another file",
                item.backup_rel_path,
                item.target_backup_rel_path,
            )
            failed += 1
            continue
        plan.append((item, src_path, dst_path))

    # Phase 1: Stage EVERY file to a unique temp path on the same volume first
    # so swaps and rename chains (a -> b, b -> a) can never overwrite each other.
    staged: List[Tuple[CompareRelocatedFile, Path, Path, Path]] = []  # (item, orig_src, tmp_src, dst)
    for item, src_path, dst_path in plan:
        tmp_name = f"._fotobackup_tmp_{uuid.uuid4().hex}{src_path.suffix}"
        tmp_path = src_path.parent / tmp_name
        try:
            os.rename(src_path, tmp_path)
            staged.append((item, src_path, tmp_path, dst_path))
        except OSError as exc:
            logger.error("Failed staging %s: %s", item.backup_rel_path, exc)
            failed += 1

    # Phase 2: Move each file to its final destination
    relocated = 0
    old_parents: List[Path] = []
    total_staged = len(staged)
    for idx, (item, orig_src, current_src, dst_path) in enumerate(staged, start=1):
        if stop_token is not None:
            stop_token.check()
        if progress is not None:
            progress.emit(
                phase="Struktur angleichen",
                current=idx,
                total=total_staged,
                detail=item.target_backup_rel_path,
            )
        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current_src), str(dst_path))
            old_parents.append(orig_src.parent)
            if cache is not None:
                st = dst_path.stat()
                cache.record_move(orig_src, dst_path, st.st_size, st.st_mtime_ns)
            logger.info(
                "Aligned on Backup: %s -> %s (%s)",
                item.backup_rel_path,
                item.target_backup_rel_path,
                format_bytes(item.size_bytes),
            )
            relocated += 1
        except Exception as exc:
            logger.error(
                "Failed relocating %s -> %s: %s",
                item.backup_rel_path,
                item.target_backup_rel_path,
                exc,
            )
            failed += 1

    # Remove empty ancestor folders inside backup_dir
    for parent in sorted(set(old_parents), key=lambda p: len(p.parts), reverse=True):
        _prune_empty_parents(parent, backup_root)

    return relocated, failed


def copy_selected_files(
    items: List[CompareNewFile],
    dest_dir: Path,
    dry_run: bool = False,
    direction_label: str = "",
    progress: Optional[ProgressReporter] = None,
    stop_token: Optional[StopToken] = None,
) -> Tuple[int, int]:
    """Copy selected new files atomically into dest_dir using their proposed relative paths."""
    copied = 0
    failed = 0
    prefix = f"[{direction_label}] " if direction_label else ""
    phase_name = f"Kopiere {direction_label}" if direction_label else "Kopiere Dateien"
    total_items = len(items)
    total_bytes = sum(i.size_bytes for i in items)
    bytes_done = 0

    for idx, item in enumerate(items, start=1):
        if stop_token is not None:
            stop_token.check()
        src_path = Path(item.abs_path)
        target_path = dest_dir / item.proposed_rel_path
        if progress is not None:
            progress.emit(
                phase=phase_name,
                current=idx,
                total=total_items,
                detail=item.proposed_rel_path,
                bytes_done=bytes_done,
                bytes_total=total_bytes,
            )
        try:
            if dry_run:
                logger.info(
                    "[DRY RUN] %sWould copy: %s -> %s (%s)",
                    prefix,
                    item.rel_path,
                    item.proposed_rel_path,
                    format_bytes(item.size_bytes),
                )
                bytes_done += item.size_bytes
            else:
                def _on_bytes(n: int) -> None:
                    nonlocal bytes_done
                    bytes_done += n
                    if progress is not None:
                        progress.emit(
                            phase=phase_name,
                            current=idx,
                            total=total_items,
                            detail=item.proposed_rel_path,
                            bytes_done=bytes_done,
                            bytes_total=total_bytes,
                        )

                atomic_copy2(src_path, target_path, stop_token=stop_token, on_bytes=_on_bytes)
                logger.info(
                    "%sCopied: %s -> %s (%s)",
                    prefix,
                    item.rel_path,
                    item.proposed_rel_path,
                    format_bytes(item.size_bytes),
                )
            copied += 1
        except StopRequested:
            raise
        except Exception as exc:
            logger.error("%sFailed to copy %s -> %s: %s", prefix, item.rel_path, item.proposed_rel_path, exc)
            failed += 1
    if progress is not None and total_items > 0:
        progress.emit(
            phase=phase_name,
            current=total_items,
            total=total_items,
            detail="",
            bytes_done=bytes_done,
            bytes_total=total_bytes,
            force=True,
        )
    return copied, failed


def log_report(report: CompareReport) -> None:
    """Log a readable summary and list of differences."""
    s = report.summary
    logger.info("=" * 60)
    if report.mode == "two_way":
        logger.info("Media Comparator v%s - 2-Wege (Master ↔ Backup)", report.version)
        logger.info("  Master geprüft:              %d", s.source_total)
        logger.info("  Identisch (gleicher Pfad):   %d", s.identical_same_path)
        logger.info("  Umbenannt/verschoben (NAS):  %d", s.relocated_count)
        logger.info("  Nur auf Master (→ Backup):   %d (%s)", s.new_count, format_bytes(s.new_total_bytes))
        logger.info("  Nur auf Backup (→ Master):   %d (%s)", s.only_in_backup_count, format_bytes(s.only_in_backup_bytes))
        logger.info("  Duplikate in Master:         %d", s.source_duplicates)
    else:
        logger.info("Media Comparator v%s - Ergebnis", report.version)
        logger.info("  Geprüft (Quelle):          %d", s.source_total)
        logger.info("  Bereits im Ziel (SHA-256): %d", s.already_present)
        logger.info("  Duplikate in Quelle:       %d", s.source_duplicates)
        logger.info("  Neu / fehlend im Ziel:     %d (%s)", s.new_count, format_bytes(s.new_total_bytes))
    if s.cache_hits or s.cache_misses:
        logger.info("  Hash-Cache:                %d Treffer, %d neu berechnet", s.cache_hits, s.cache_misses)
    logger.info("=" * 60)

    if report.relocated_files:
        logger.info("Struktur-Angleichung auf Backup (Umbenennen/Verschieben):")
        for idx, item in enumerate(report.relocated_files, start=1):
            flag = " [Ziel belegt]" if item.target_occupied else ""
            logger.info("  %3d. %s -> %s (%s)%s", idx, item.backup_rel_path, item.target_backup_rel_path, format_bytes(item.size_bytes), flag)

    if report.new_files:
        logger.info("Neue Dateien (Master → Backup):")
        for idx, item in enumerate(report.new_files, start=1):
            suffix = " [Namenskollision → umbenannt]" if item.name_collision else ""
            logger.info(
                "  %3d. %s -> %s (%s)%s",
                idx,
                item.rel_path,
                item.proposed_rel_path,
                format_bytes(item.size_bytes),
                suffix,
            )

    if report.only_in_backup_files:
        logger.info("Nur auf Backup vorhanden (Backup → Master):")
        for idx, item in enumerate(report.only_in_backup_files, start=1):
            suffix = " [Namenskollision → umbenannt]" if item.name_collision else ""
            logger.info(
                "  %3d. %s -> %s (%s)%s",
                idx,
                item.rel_path,
                item.proposed_rel_path,
                format_bytes(item.size_bytes),
                suffix,
            )

    if not report.new_files and not report.relocated_files and not report.only_in_backup_files:
        logger.info("Alles synchron — keine Abweichungen gefunden!")


def load_lines_from(path_str: str) -> Set[str]:
    """Read newline-delimited relative paths from a selection file."""
    content = Path(path_str).read_text(encoding="utf-8")
    return {line.strip() for line in content.splitlines() if line.strip()}


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Compare two media directories by content (size + SHA-256) in 1-way or "
            "2-way Master/Backup mode with optional structure alignment and SQLite hash cache."
        )
    )
    parser.add_argument("src_dir", help="Source / Master directory (e.g. SSD)")
    parser.add_argument("dest_dir", help="Destination / Backup directory (e.g. NAS)")
    parser.add_argument(
        "--two-way",
        action="store_true",
        help="Run 2-way Master <-> Backup comparison in a single scan",
    )
    parser.add_argument(
        "--align-structure",
        action="store_true",
        help="In --two-way mode, move/rename matching Backup files to mirror Master's paths",
    )
    parser.add_argument(
        "--pull-from-backup",
        action="store_true",
        help="In --two-way mode, also copy files that exist only on Backup to Master",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="After listing changes, ask for confirmation and execute them",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt when used with --apply",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate operations without modifying any files",
    )
    parser.add_argument(
        "--files-from",
        default=None,
        help="Newline-delimited relative paths to copy Master -> Backup",
    )
    parser.add_argument(
        "--relocate-from",
        default=None,
        help="Newline-delimited Master relative paths whose Backup counterpart should be aligned",
    )
    parser.add_argument(
        "--pull-from",
        default=None,
        help="Newline-delimited Backup relative paths to copy Backup -> Master",
    )
    parser.add_argument(
        "--cache-file",
        default=None,
        help="Path to SQLite hash cache file (default: ~/.cache/foto-backup/hash_cache.sqlite)",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable persistent SQLite hash cache",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON report to stdout",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Write structured JSON report to the specified file path",
    )
    parser.add_argument(
        "--all-files",
        action="store_true",
        help="Compare all non-hidden files instead of only media formats",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional path to append log output",
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Emit throttled @@PROGRESS JSON lines for GUI progress bars",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    """Main CLI entry point."""
    args = parse_args(argv)
    src_path = Path(args.src_dir)
    dest_path = Path(args.dest_dir)

    if not src_path.is_dir():
        print(f"Error: Source directory does not exist: {src_path}", file=sys.stderr)
        sys.exit(1)
    if not dest_path.is_dir():
        print(f"Error: Destination directory does not exist: {dest_path}", file=sys.stderr)
        sys.exit(1)
    if paths_overlap(src_path, dest_path):
        print(
            "Error: Source and destination directories must not be identical or nested inside each other.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.apply and not args.dry_run and not os.access(dest_path, os.W_OK):
        print(f"Error: No write permission for destination directory: {dest_path}", file=sys.stderr)
        sys.exit(1)

    setup_logging(log_file=args.log_file, quiet_console=args.json)
    if not args.json:
        logger.info("Media Comparator v%s - Starting (%s)", __version__, "two-way" if args.two_way else "one-way")

    cache = None
    if HashCache is not None and not args.no_cache:
        cache_path = Path(args.cache_file) if args.cache_file else DEFAULT_CACHE_PATH
        cache = HashCache(cache_path=cache_path, enabled=True)

    stop_token = StopToken()
    install_signal_handlers(stop_token)
    progress = ProgressReporter(enabled=args.progress and not args.json)

    try:
        comparator = MediaComparator(
            str(src_path),
            str(dest_path),
            all_files=args.all_files,
            cache=cache,
            progress=progress,
            stop_token=stop_token,
        )
        show_prog = not args.json and not args.progress and sys.stdout.isatty()
        report = (
            comparator.compare_two_way(show_progress=show_prog)
            if args.two_way
            else comparator.compare(show_progress=show_prog)
        )

        if args.json_out:
            json_out_path = Path(args.json_out)
            if json_out_path.parent and str(json_out_path.parent) not in ("", "."):
                json_out_path.parent.mkdir(parents=True, exist_ok=True)
            json_out_path.write_text(
                json.dumps(report.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            if not args.json:
                logger.info("JSON report written to %s", json_out_path)

        if args.json:
            print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
            return

        log_report(report)

        # Build action selections
        selected_push = report.new_files
        if args.files_from:
            wanted = load_lines_from(args.files_from)
            selected_push = [item for item in report.new_files if item.rel_path in wanted]

        selected_relocate: List[CompareRelocatedFile] = []
        if args.two_way:
            if args.relocate_from:
                wanted_reloc = load_lines_from(args.relocate_from)
                selected_relocate = [
                    item for item in report.relocated_files if item.master_rel_path in wanted_reloc
                ]
            elif args.align_structure:
                selected_relocate = report.relocated_files

        selected_pull: List[CompareOnlyInBackupFile] = []
        if args.two_way:
            if args.pull_from:
                wanted_pull = load_lines_from(args.pull_from)
                selected_pull = [
                    item for item in report.only_in_backup_files if item.rel_path in wanted_pull
                ]
            elif args.pull_from_backup:
                selected_pull = report.only_in_backup_files

        if not args.apply and not args.dry_run:
            return

        total_ops = len(selected_push) + len(selected_relocate) + len(selected_pull)
        if total_ops == 0:
            logger.info("Keine Aktionen ausgewählt.")
            return

        if args.dry_run:
            reloc_ok, reloc_fail = relocate_backup_files(
                selected_relocate, dest_path.resolve(), dry_run=True, cache=cache,
                progress=progress, stop_token=stop_token,
            )
            push_ok, push_fail = copy_selected_files(
                selected_push, dest_path.resolve(), dry_run=True,
                direction_label="Master→Backup" if args.two_way else "",
                progress=progress, stop_token=stop_token,
            )
            pull_items = [
                CompareNewFile(
                    rel_path=i.rel_path,
                    abs_path=i.abs_path,
                    proposed_rel_path=i.proposed_rel_path,
                    size_bytes=i.size_bytes,
                    name_collision=i.name_collision,
                )
                for i in selected_pull
            ]
            pull_ok, pull_fail = copy_selected_files(
                pull_items, src_path.resolve(), dry_run=True, direction_label="Backup→Master",
                progress=progress, stop_token=stop_token,
            )
            logger.info(
                "[DRY RUN] Zusammenfassung: %d umbenennen/verschieben, %d Master→Backup, %d Backup→Master, %d Fehler.",
                reloc_ok,
                push_ok,
                pull_ok,
                reloc_fail + push_fail + pull_fail,
            )
            return

        if not args.yes:
            parts = []
            if selected_relocate:
                parts.append(f"{len(selected_relocate)} auf Backup umbenennen/verschieben")
            if selected_push:
                parts.append(f"{len(selected_push)} Master→Backup kopieren")
            if selected_pull:
                parts.append(f"{len(selected_pull)} Backup→Master kopieren")
            prompt = f"\nFolgende Aktionen ausführen ({', '.join(parts)})? [j/N]: "
            try:
                answer = input(prompt).strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("j", "ja", "y", "yes"):
                logger.info("Abgebrochen — keine Änderungen durchgeführt.")
                return

        reloc_ok, reloc_fail = relocate_backup_files(
            selected_relocate, dest_path.resolve(), dry_run=False, cache=cache,
            progress=progress, stop_token=stop_token,
        )
        push_ok, push_fail = copy_selected_files(
            selected_push, dest_path.resolve(), dry_run=False,
            direction_label="Master→Backup" if args.two_way else "",
            progress=progress, stop_token=stop_token,
        )
        pull_items = [
            CompareNewFile(
                rel_path=i.rel_path,
                abs_path=i.abs_path,
                proposed_rel_path=i.proposed_rel_path,
                size_bytes=i.size_bytes,
                name_collision=i.name_collision,
            )
            for i in selected_pull
        ]
        pull_ok, pull_fail = copy_selected_files(
            pull_items, src_path.resolve(), dry_run=False, direction_label="Backup→Master",
            progress=progress, stop_token=stop_token,
        )
        total_fail = reloc_fail + push_fail + pull_fail
        logger.info("=" * 60)
        logger.info(
            "Abgleich abgeschlossen: %d angeglichen, %d Master→Backup, %d Backup→Master, %d Fehler.",
            reloc_ok,
            push_ok,
            pull_ok,
            total_fail,
        )
        logger.info("=" * 60)
        if total_fail > 0:
            sys.exit(1)
    except StopRequested:
        logger.warning("Sauber abgebrochen — Hash-Cache wird gesichert, unfertige Temp-Dateien entfernt.")
        sys.exit(130)
    finally:
        if cache is not None:
            cache.close()


if __name__ == "__main__":
    main()
