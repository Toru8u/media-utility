"""
Recursive Media Duplicate Finder (find-duplicates.py)

Scans a directory tree recursively for byte-identical media duplicates using a fast
2-stage SHA-256 pipeline:
  1. Group by file size (st_size) — unique sizes are immediately discarded.
  2. Partial hash (first 64 KB + last 64 KB for files > 128 KB), then full SHA-256
     streaming hash only on colliding candidates.

Smart recommendation:
  - Extracts capture date (EXIF Sub-IFD / HEIC / MOV via sort-media.py) once per group.
  - Prefers keeping the copy in the matching date folder (YYYY-MM-DD/ or YYYY/YYYY-MM-DD/),
    with timestamp prefix (YYYY-MM-DD_HH-MM-SS_...), and without copy suffixes (_001, (1), Kopie).

Safe removal:
  - Default action is macOS Trash (~/.Trash), automatically falling back to an in-tree
    quarantine folder (_Duplikate_Archiv/) on external/NAS volumes where st_dev differs.
  - Hard safety guard guarantees at least 1 copy per duplicate group always remains.

Usage:
    python find-duplicates.py <root_dir> [--apply] [--yes] [--dry-run]
                              [--action {trash,quarantine,delete}]
                              [--files-from FILE] [--json] [--json-out FILE]
                              [--all-files] [--log-file FILE]
"""

import argparse
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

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
        install_signal_handlers,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from progress_reporter import (
        ProgressReporter,
        StopRequested,
        StopToken,
        install_signal_handlers,
    )

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None

SUPPORTED_IMAGE_EXTENSIONS: Set[str] = {"jpg", "jpeg", "png", "heic", "heif"}
SUPPORTED_VIDEO_EXTENSIONS: Set[str] = {"mov", "mp4"}
SUPPORTED_MEDIA_EXTENSIONS: Set[str] = SUPPORTED_IMAGE_EXTENSIONS | SUPPORTED_VIDEO_EXTENSIONS

QUARANTINE_DIR_NAME = "_Duplikate_Archiv"
PARTIAL_HASH_BYTES = 64 * 1024
PARTIAL_HASH_THRESHOLD = PARTIAL_HASH_BYTES * 2
FULL_HASH_CHUNK_BYTES = 64 * 1024

DATE_FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIMESTAMP_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_")
COPY_SUFFIX_RE = re.compile(r"(?:_\d{3}| \(\d+\)|[ _-]?(?:kopie|copy))$", re.IGNORECASE)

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


def collect_files(
    root_dir: Path,
    all_files: bool = False,
    progress: Optional[ProgressReporter] = None,
    stop_token: Optional[StopToken] = None,
) -> List[Tuple[str, Path, int]]:
    """
    Recursively collect non-hidden files under root_dir, skipping _Duplikate_Archiv.
    Returns sorted list of (relative_posix_path, absolute_path, size_bytes).
    """
    results: List[Tuple[str, Path, int]] = []
    for current_root, dirnames, filenames in os.walk(root_dir):
        if stop_token is not None:
            stop_token.check()
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d != QUARANTINE_DIR_NAME
        )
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
                size_bytes = full_path.stat().st_size
            except OSError as exc:
                logger.warning("Could not stat %s: %s", full_path, exc)
                continue
            rel_path = full_path.relative_to(root_dir).as_posix()
            results.append((rel_path, full_path, size_bytes))
            if progress is not None:
                progress.emit(phase="Scanne Verzeichnis", current=len(results), total=0, detail=rel_path)
    if progress is not None:
        progress.emit(phase="Scanne Verzeichnis", current=len(results), total=0, detail="", force=True)
    results.sort(key=lambda item: item[0].lower())
    return results


def _load_media_sorter(root_dir: Path):
    """Lazily load sort-media.py MediaSorter for EXIF/HEIC/video date extraction."""
    sort_script = Path(__file__).resolve().parent / "sort-media.py"
    if not sort_script.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("sort_media_shared", sort_script)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.MediaSorter(str(root_dir), str(root_dir), dry_run=True)
    except Exception as exc:
        logger.warning("Could not load sort-media.py for metadata extraction: %s", exc)
        return None


def extract_expected_date(file_path: Path, sorter) -> Optional[str]:
    """Return 'YYYY-MM-DD' capture date from metadata (no filesystem fallback)."""
    if sorter is None:
        return None
    ext = file_path.suffix.lstrip(".").lower()
    if ext in SUPPORTED_IMAGE_EXTENSIONS:
        short_date, _ = sorter.get_image_timestamps(str(file_path))
        return short_date
    if ext in SUPPORTED_VIDEO_EXTENSIONS:
        short_date, _ = sorter.get_video_timestamps(str(file_path))
        return short_date
    return None


@dataclass
class DuplicateFileEntry:
    rel_path: str
    abs_path: str
    size_bytes: int
    in_expected_date_folder: bool
    has_timestamp_prefix: bool
    has_copy_suffix: bool
    recommended_keep: bool


@dataclass
class DuplicateGroup:
    group_id: int
    sha256: str
    size_bytes: int
    expected_date: Optional[str]
    recommended_keep_rel_path: str
    recommendation_reason: str
    files: List[DuplicateFileEntry]


@dataclass
class DuplicateSummary:
    total_files: int
    duplicate_groups: int
    removable_files: int
    reclaimable_bytes: int


@dataclass
class DuplicateReport:
    version: str
    root_dir: str
    summary: DuplicateSummary
    groups: List[DuplicateGroup]

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def score_candidate(rel_path: str, expected_date: Optional[str]) -> Tuple[int, ...]:
    """
    Score a duplicate file for keeping (higher tuple = better to keep).
    """
    rel = Path(rel_path)
    parent = rel.parent
    parent_name = parent.name if str(parent) != "." else ""
    grandparent_name = parent.parent.name if str(parent.parent) != "." else ""
    stem = rel.stem

    in_expected_date = bool(expected_date and parent_name == expected_date)
    in_expected_year_and_date = bool(
        in_expected_date and expected_date and grandparent_name == expected_date[:4]
    )
    in_any_date_folder = bool(DATE_FOLDER_RE.match(parent_name))
    has_prefix = bool(TIMESTAMP_PREFIX_RE.match(stem))
    no_copy_suffix = not bool(COPY_SUFFIX_RE.search(stem))
    depth_score = -len(rel.parts)

    return (
        int(in_expected_date),
        int(in_expected_year_and_date),
        int(in_any_date_folder),
        int(has_prefix),
        int(no_copy_suffix),
        depth_score,
    )


def build_recommendation_reason(
    entry: DuplicateFileEntry, expected_date: Optional[str], rel_path: str
) -> str:
    """Create a concise German explanation why this file was chosen to keep."""
    reasons: List[str] = []
    parent_name = Path(rel_path).parent.name
    if entry.in_expected_date_folder and expected_date:
        reasons.append(f"Passender Ordner {expected_date}")
    elif DATE_FOLDER_RE.match(parent_name):
        reasons.append(f"Datumsordner {parent_name}")
    if entry.has_timestamp_prefix:
        reasons.append("Zeitstempel-Präfix")
    if not entry.has_copy_suffix:
        reasons.append("ohne Kopie-Suffix")
    if not reasons:
        return "Kürzerer / saubererer Pfad"
    return " + ".join(reasons)


class DuplicateScanner:
    """Finds byte-identical duplicate files in a directory tree."""

    def __init__(
        self,
        root_dir: str,
        all_files: bool = False,
        cache: Optional["HashCache"] = None,
        progress: Optional[ProgressReporter] = None,
        stop_token: Optional[StopToken] = None,
    ):
        self.root_dir = Path(root_dir).resolve()
        self.all_files = all_files
        self.cache = cache
        self.progress = progress
        self.stop_token = stop_token

    def _partial_hash(self, abs_path: Path, size_bytes: int) -> str:
        mtime_ns = abs_path.stat().st_mtime_ns
        if self.cache is not None:
            cached = self.cache.get_partial(abs_path, size_bytes, mtime_ns)
            if cached is not None:
                return cached
        digest = compute_partial_sha256(abs_path, size_bytes)
        if self.cache is not None:
            self.cache.set_partial(abs_path, size_bytes, mtime_ns, digest)
        return digest

    def _full_hash(self, abs_path: Path, size_bytes: int) -> str:
        mtime_ns = abs_path.stat().st_mtime_ns
        if self.cache is not None:
            cached = self.cache.get_full(abs_path, size_bytes, mtime_ns)
            if cached is not None:
                return cached
        digest = compute_full_sha256(abs_path)
        if self.cache is not None:
            self.cache.set_full(abs_path, size_bytes, mtime_ns, digest)
        return digest

    def scan(self, show_progress: bool = False) -> DuplicateReport:
        """Scan root_dir and return a structured DuplicateReport."""
        logger.info("Scanning directory recursively: %s", self.root_dir)
        entries = collect_files(
            self.root_dir,
            all_files=self.all_files,
            progress=self.progress,
            stop_token=self.stop_token,
        )
        logger.info("Found %d file(s) to analyze", len(entries))

        # Stage 1: Group by file size
        by_size: Dict[int, List[Tuple[str, Path, int]]] = defaultdict(list)
        for item in entries:
            by_size[item[2]].append(item)

        size_buckets = [bucket for bucket in by_size.values() if len(bucket) >= 2]
        logger.info("Found %d size collision bucket(s)", len(size_buckets))

        # Stage 2: Partial hash (for files > 128 KB) -> full SHA-256
        exact_groups: List[Tuple[str, int, List[Tuple[str, Path, int]]]] = []
        bucket_iter = (
            tqdm(size_buckets, desc="Hashing candidates", unit="bucket")
            if (show_progress and tqdm is not None)
            else size_buckets
        )
        total_buckets = len(size_buckets)
        for idx, bucket in enumerate(bucket_iter, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Hashe Duplikat-Kandidaten",
                    current=idx,
                    total=total_buckets,
                    detail=bucket[0][0],
                    cache_hits=self.cache.hits if self.cache is not None else None,
                )
            size_bytes = bucket[0][2]
            if size_bytes > PARTIAL_HASH_THRESHOLD:
                partial_map: Dict[str, List[Tuple[str, Path, int]]] = defaultdict(list)
                for rel_path, abs_path, sz in bucket:
                    try:
                        p_hash = self._partial_hash(abs_path, sz)
                    except OSError as exc:
                        logger.warning("Could not hash %s: %s", abs_path, exc)
                        continue
                    partial_map[p_hash].append((rel_path, abs_path, sz))
                candidate_lists = [c for c in partial_map.values() if len(c) >= 2]
            else:
                candidate_lists = [bucket]

            for candidates in candidate_lists:
                full_map: Dict[str, List[Tuple[str, Path, int]]] = defaultdict(list)
                for rel_path, abs_path, sz in candidates:
                    try:
                        f_hash = self._full_hash(abs_path, sz)
                    except OSError as exc:
                        logger.warning("Could not hash %s: %s", abs_path, exc)
                        continue
                    full_map[f_hash].append((rel_path, abs_path, sz))
                for f_hash, group_items in full_map.items():
                    if len(group_items) >= 2:
                        exact_groups.append((f_hash, size_bytes, group_items))

        # Sort groups deterministically by first relative path
        exact_groups.sort(key=lambda g: g[2][0][0].lower())

        sorter = _load_media_sorter(self.root_dir) if exact_groups else None
        groups: List[DuplicateGroup] = []
        removable_total = 0
        reclaimable_total = 0

        total_groups = len(exact_groups)
        for idx, (sha256_hex, size_bytes, group_items) in enumerate(exact_groups, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase="Prüfe Aufnahmedaten (EXIF)",
                    current=idx,
                    total=total_groups,
                    detail=group_items[0][0],
                )
            # Extract metadata ONCE per group (all files are byte-identical)
            expected_date = extract_expected_date(group_items[0][1], sorter)

            # Rank files deterministically (highest score first, then alphabetical)
            ranked = sorted(
                group_items,
                key=lambda item: (
                    tuple(-v for v in score_candidate(item[0], expected_date)),
                    item[0].lower(),
                ),
            )
            keep_rel = ranked[0][0]

            file_entries: List[DuplicateFileEntry] = []
            for rel_path, abs_path, sz in sorted(group_items, key=lambda item: item[0].lower()):
                parent_name = Path(rel_path).parent.name
                stem = Path(rel_path).stem
                file_entries.append(
                    DuplicateFileEntry(
                        rel_path=rel_path,
                        abs_path=str(abs_path),
                        size_bytes=sz,
                        in_expected_date_folder=bool(expected_date and parent_name == expected_date),
                        has_timestamp_prefix=bool(TIMESTAMP_PREFIX_RE.match(stem)),
                        has_copy_suffix=bool(COPY_SUFFIX_RE.search(stem)),
                        recommended_keep=(rel_path == keep_rel),
                    )
                )

            keep_entry = next(e for e in file_entries if e.recommended_keep)
            reason = build_recommendation_reason(keep_entry, expected_date, keep_rel)
            removable_in_group = len(file_entries) - 1
            removable_total += removable_in_group
            reclaimable_total += removable_in_group * size_bytes

            groups.append(
                DuplicateGroup(
                    group_id=idx,
                    sha256=sha256_hex,
                    size_bytes=size_bytes,
                    expected_date=expected_date,
                    recommended_keep_rel_path=keep_rel,
                    recommendation_reason=reason,
                    files=file_entries,
                )
            )

        summary = DuplicateSummary(
            total_files=len(entries),
            duplicate_groups=len(groups),
            removable_files=removable_total,
            reclaimable_bytes=reclaimable_total,
        )
        return DuplicateReport(
            version=__version__,
            root_dir=str(self.root_dir),
            summary=summary,
            groups=groups,
        )


def _unique_destination(dest_path: Path) -> Path:
    """Return a non-existing path by appending _001, _002, ... if needed."""
    if not dest_path.exists():
        return dest_path
    parent = dest_path.parent
    stem = dest_path.stem
    suffix = dest_path.suffix
    for counter in range(1, 1000):
        candidate = parent / f"{stem}_{counter:03d}{suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Too many collisions for {dest_path}")


def _move_to_quarantine(src_path: Path, rel_path: str, root_dir: Path) -> Path:
    target = _unique_destination(root_dir / QUARANTINE_DIR_NAME / rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_path), str(target))
    return target


def _move_to_trash_or_quarantine(
    src_path: Path, rel_path: str, root_dir: Path, trash_dir: Path
) -> Tuple[str, Path]:
    """
    Move to macOS Trash if on the same device and writable; otherwise fall back
    atomically to <root_dir>/_Duplikate_Archiv/<rel_path> (e.g. for NAS / external HDD).
    Returns (used_action_label, target_path).
    """
    try:
        if trash_dir.is_dir() and os.access(trash_dir, os.W_OK):
            src_dev = os.stat(src_path).st_dev
            trash_dev = os.stat(trash_dir).st_dev
            if src_dev == trash_dev:
                target = _unique_destination(trash_dir / src_path.name)
                shutil.move(str(src_path), str(target))
                return "trash", target
    except OSError as exc:
        logger.warning("Trash unavailable for %s (%s); falling back to quarantine", rel_path, exc)

    target = _move_to_quarantine(src_path, rel_path, root_dir)
    return "quarantine-fallback", target


def validate_removal_selection(
    report: DuplicateReport, to_remove: Set[str]
) -> Tuple[List[DuplicateFileEntry], List[int]]:
    """
    Hard safety guard: verify that for every duplicate group, at least 1 copy
    remains unremoved. Returns (safe_entries_to_remove, refused_group_ids).
    """
    safe_entries: List[DuplicateFileEntry] = []
    refused_group_ids: List[int] = []

    for group in report.groups:
        requested = [f for f in group.files if f.rel_path in to_remove]
        if not requested:
            continue
        remaining = len(group.files) - len(requested)
        if remaining < 1:
            refused_group_ids.append(group.group_id)
            continue
        safe_entries.extend(requested)

    return safe_entries, refused_group_ids


def execute_removals(
    entries: List[DuplicateFileEntry],
    root_dir: Path,
    action: str,
    dry_run: bool = False,
    trash_dir: Optional[Path] = None,
) -> Tuple[int, int, int]:
    """
    Remove selected duplicate entries using action ('trash', 'quarantine', or 'delete').
    Returns (removed_count, failed_count, quarantine_fallbacks).
    """
    resolved_trash = trash_dir if trash_dir is not None else (Path.home() / ".Trash")
    removed = 0
    failed = 0
    fallbacks = 0

    for entry in entries:
        src_path = Path(entry.abs_path)
        try:
            if dry_run:
                logger.info(
                    "[DRY RUN] Would remove (%s): %s (%s)",
                    action,
                    entry.rel_path,
                    format_bytes(entry.size_bytes),
                )
            elif action == "trash":
                used, target = _move_to_trash_or_quarantine(
                    src_path, entry.rel_path, root_dir, resolved_trash
                )
                if used == "quarantine-fallback":
                    fallbacks += 1
                    logger.info(
                        "Quarantined (NAS/external fallback): %s -> %s",
                        entry.rel_path,
                        target.relative_to(root_dir).as_posix(),
                    )
                else:
                    logger.info("Moved to Trash: %s -> %s", entry.rel_path, target)
            elif action == "quarantine":
                target = _move_to_quarantine(src_path, entry.rel_path, root_dir)
                logger.info(
                    "Quarantined: %s -> %s",
                    entry.rel_path,
                    target.relative_to(root_dir).as_posix(),
                )
            elif action == "delete":
                os.unlink(src_path)
                logger.info("Deleted: %s", entry.rel_path)
            else:
                raise ValueError(f"Unsupported action: {action}")
            removed += 1
        except Exception as exc:
            logger.error("Failed to remove %s: %s", entry.rel_path, exc)
            failed += 1

    return removed, failed, fallbacks


def log_report(report: DuplicateReport) -> None:
    """Print readable summary of duplicate groups."""
    s = report.summary
    logger.info("=" * 60)
    logger.info("Duplicate Finder v%s - Ergebnis", report.version)
    logger.info("  Geprüfte Dateien:    %d", s.total_files)
    logger.info("  Duplikat-Gruppen:    %d", s.duplicate_groups)
    logger.info("  Entfernbare Kopien:  %d", s.removable_files)
    logger.info("  Einsparung möglich:  %s", format_bytes(s.reclaimable_bytes))
    logger.info("=" * 60)

    if not report.groups:
        logger.info("Keine Duplikate gefunden!")
        return

    for group in report.groups:
        date_info = f" · Datum: {group.expected_date}" if group.expected_date else ""
        logger.info(
            "Gruppe #%d (%s%s) — Empfehlung: %s",
            group.group_id,
            format_bytes(group.size_bytes),
            date_info,
            group.recommendation_reason,
        )
        for entry in group.files:
            marker = "[BEHALTEN]" if entry.recommended_keep else "[entfernen]"
            logger.info("  %s %s", marker, entry.rel_path)


def load_files_from(path_str: str) -> Set[str]:
    """Read newline-delimited relative paths from a selection file."""
    content = Path(path_str).read_text(encoding="utf-8")
    return {line.strip() for line in content.splitlines() if line.strip()}


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Recursively find exact media duplicates (SHA-256), recommend keeping the copy "
            "in the right date folder, and safely move extras to Trash or quarantine."
        )
    )
    parser.add_argument("root_dir", help="Root directory to scan recursively")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="After listing duplicates, confirm and remove non-kept copies",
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
        help="Simulate removals without changing any files",
    )
    parser.add_argument(
        "--action",
        choices=["trash", "quarantine", "delete"],
        default="trash",
        help="Removal mode (default: trash, auto-falls back to quarantine on external/NAS volumes)",
    )
    parser.add_argument(
        "--files-from",
        default=None,
        help="File containing newline-delimited relative paths to remove",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON report to stdout",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Write structured JSON report to file",
    )
    parser.add_argument(
        "--all-files",
        action="store_true",
        help="Scan all non-hidden files instead of only media formats",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional path to append log output",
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
    root_path = Path(args.root_dir)
    if not root_path.is_dir():
        print(f"Error: Directory does not exist: {root_path}", file=sys.stderr)
        sys.exit(1)

    if args.apply and not args.dry_run and not os.access(root_path, os.W_OK):
        print(f"Error: No write permission for directory: {root_path}", file=sys.stderr)
        sys.exit(1)

    setup_logging(log_file=args.log_file, quiet_console=args.json)
    if not args.json:
        logger.info("Duplicate Finder v%s - Starting", __version__)

    cache = None
    if HashCache is not None and not args.no_cache:
        cache_path = Path(args.cache_file) if args.cache_file else DEFAULT_CACHE_PATH
        cache = HashCache(cache_path=cache_path, enabled=True)

    stop_token = StopToken()
    install_signal_handlers(stop_token)
    progress = ProgressReporter(enabled=args.progress and not args.json)

    try:
        scanner = DuplicateScanner(
            str(root_path),
            all_files=args.all_files,
            cache=cache,
            progress=progress,
            stop_token=stop_token,
        )
        report = scanner.scan(show_progress=not args.json and not args.progress and sys.stdout.isatty())
        if cache is not None and not args.json:
            logger.info("Hash-Cache: %d Treffer, %d neu berechnet", cache.hits, cache.misses)
    except StopRequested:
        logger.warning("Sauber abgebrochen — Hash-Cache wird gesichert.")
        sys.exit(130)
    finally:
        if cache is not None:
            cache.close()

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

    if not args.apply and not args.dry_run:
        return

    if args.files_from:
        wanted_to_remove = load_files_from(args.files_from)
    else:
        wanted_to_remove = {
            f.rel_path
            for g in report.groups
            for f in g.files
            if not f.recommended_keep
        }

    safe_entries, refused_groups = validate_removal_selection(report, wanted_to_remove)
    if refused_groups:
        logger.error(
            "SICHERHEITSSTOPP: Gruppe(n) %s verweigert — mindestens 1 Kopie pro Gruppe muss behalten werden!",
            ", ".join(f"#{gid}" for gid in refused_groups),
        )
        sys.exit(1)

    if not safe_entries:
        logger.info("Keine Duplikate zum Entfernen ausgewählt.")
        return

    total_bytes = sum(e.size_bytes for e in safe_entries)

    if args.dry_run:
        removed, failed, _ = execute_removals(
            safe_entries, root_path.resolve(), action=args.action, dry_run=True
        )
        logger.info(
            "[DRY RUN] Zusammenfassung: %d Datei(en) (%s) würden entfernt (%s), %d Fehler.",
            removed,
            format_bytes(total_bytes),
            args.action,
            failed,
        )
        return

    if not args.yes:
        action_desc = {
            "trash": "in den Papierkorb (bzw. _Duplikate_Archiv auf NAS/extern)",
            "quarantine": f"nach '{QUARANTINE_DIR_NAME}/'",
            "delete": "ENDGÜLTIG",
        }[args.action]
        prompt = (
            f"\nMöchtest du diese {len(safe_entries)} Duplikat(e) "
            f"({format_bytes(total_bytes)}) {action_desc} entfernen? [j/N]: "
        )
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("j", "ja", "y", "yes"):
            logger.info("Abgebrochen — keine Dateien entfernt.")
            return

    removed, failed, fallbacks = execute_removals(
        safe_entries, root_path.resolve(), action=args.action, dry_run=False
    )
    logger.info("=" * 60)
    logger.info(
        "Bereinigung abgeschlossen: %d entfernt (%s), %d Quarantäne-Fallback(s), %d Fehler.",
        removed,
        format_bytes(total_bytes),
        fallbacks,
        failed,
    )
    logger.info("=" * 60)
    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
