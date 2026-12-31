"""
Media Directory Comparator (compare-media.py)

Compares a source media folder (e.g. newly sorted 2022/) against a destination
archive folder (e.g. backup 2022/) by CONTENT — not by filename:
  1. Fast size index (st_size) — unique sizes are immediately detected as NEW.
  2. Partial hash (first 64 KB + last 64 KB for files > 128 KB), then full SHA-256
     streaming hash only when sizes and partial hashes collide.

Uses Variante A (non-destructive, preserves relative folder structure):
  - Lists all new/missing files with proposed target paths first.
  - Copies ONLY after explicit confirmation (--apply) or pre-confirmed selection
    (--apply --yes --files-from <list>).
  - Never overwrites existing files (adds _001, _002, ... on name collisions).

Usage:
    python compare-media.py <src_dir> <dest_dir> [--apply] [--yes] [--dry-run]
                            [--files-from FILE] [--json] [--json-out FILE]
                            [--all-files] [--log-file FILE]
"""

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None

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
    return "1.3.0"


__version__ = _load_version()


def setup_logging(log_file: Optional[str] = None, quiet_console: bool = False) -> None:
    """Configure console (stderr when JSON stdout is used) and optional file logging."""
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


def collect_media_files(root_dir: Path, all_files: bool = False) -> List[Tuple[str, Path, int]]:
    """
    Recursively collect non-hidden files under root_dir.
    Returns sorted list of (relative_posix_path, absolute_path, size_bytes).
    """
    results: List[Tuple[str, Path, int]] = []
    for current_root, dirnames, filenames in os.walk(root_dir):
        # Skip hidden directories in-place (e.g. .Spotlight-V100, .Trashes, .git)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current_path = Path(current_root)
        for name in sorted(filenames):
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
    results.sort(key=lambda item: item[0].lower())
    return results


def paths_overlap(src_dir: Path, dest_dir: Path) -> bool:
    """Return True if src_dir and dest_dir are identical or one is nested inside the other."""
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
class CompareSummary:
    source_total: int
    already_present: int
    new_count: int
    source_duplicates: int
    new_total_bytes: int


@dataclass
class CompareReport:
    version: str
    src_dir: str
    dest_dir: str
    summary: CompareSummary
    new_files: List[CompareNewFile]
    already_present_files: List[ComparePresentFile]
    source_duplicate_files: List[CompareSourceDuplicate]

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


class MediaComparator:
    """Fast 2-stage content-based directory comparator (size -> partial hash -> full SHA-256)."""

    def __init__(self, src_dir: str, dest_dir: str, all_files: bool = False):
        self.src_dir = Path(src_dir).resolve()
        self.dest_dir = Path(dest_dir).resolve()
        self.all_files = all_files
        self._partial_cache: Dict[Path, str] = {}
        self._full_cache: Dict[Path, str] = {}

    def _get_partial(self, path: Path, size_bytes: int) -> str:
        cached = self._partial_cache.get(path)
        if cached is not None:
            return cached
        digest = compute_partial_sha256(path, size_bytes)
        self._partial_cache[path] = digest
        return digest

    def _get_full(self, path: Path) -> str:
        cached = self._full_cache.get(path)
        if cached is not None:
            return cached
        digest = compute_full_sha256(path)
        self._full_cache[path] = digest
        return digest

    def compare(self, show_progress: bool = False) -> CompareReport:
        """Scan both directories and produce a structured comparison report."""
        logger.info("Scanning destination directory: %s", self.dest_dir)
        dest_entries = collect_media_files(self.dest_dir, all_files=self.all_files)
        dest_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        for rel_path, abs_path, size_bytes in dest_entries:
            dest_by_size[size_bytes].append((rel_path, abs_path))
        logger.info("Indexed %d file(s) in destination", len(dest_entries))

        logger.info("Scanning source directory: %s", self.src_dir)
        src_entries = collect_media_files(self.src_dir, all_files=self.all_files)
        logger.info("Found %d file(s) in source to compare", len(src_entries))

        iterator = (
            tqdm(src_entries, desc="Comparing files", unit="file")
            if (show_progress and tqdm is not None)
            else src_entries
        )

        new_files: List[CompareNewFile] = []
        already_present: List[ComparePresentFile] = []
        source_duplicates: List[CompareSourceDuplicate] = []

        # Track hashes of newly discovered source files to avoid copying internal duplicates twice
        new_by_size: Dict[int, List[Tuple[str, Path]]] = defaultdict(list)
        reserved_targets: Set[str] = set()

        for src_rel, src_abs, size_bytes in iterator:
            # Stage 1 & 2 against destination archive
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

            # Also check duplicates within the new source set itself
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

        new_total_bytes = sum(item.size_bytes for item in new_files)
        summary = CompareSummary(
            source_total=len(src_entries),
            already_present=len(already_present),
            new_count=len(new_files),
            source_duplicates=len(source_duplicates),
            new_total_bytes=new_total_bytes,
        )
        return CompareReport(
            version=__version__,
            src_dir=str(self.src_dir),
            dest_dir=str(self.dest_dir),
            summary=summary,
            new_files=new_files,
            already_present_files=already_present,
            source_duplicate_files=source_duplicates,
        )

    def _find_content_match(
        self, src_abs: Path, size_bytes: int, candidates: List[Tuple[str, Path]]
    ) -> Optional[str]:
        if not candidates:
            return None

        use_partial = size_bytes > PARTIAL_HASH_THRESHOLD
        src_partial: Optional[str] = None
        src_full: Optional[str] = None

        for cand_rel, cand_abs in candidates:
            if use_partial:
                if src_partial is None:
                    src_partial = self._get_partial(src_abs, size_bytes)
                cand_partial = self._get_partial(cand_abs, size_bytes)
                if src_partial != cand_partial:
                    continue

            if src_full is None:
                src_full = self._get_full(src_abs)
            cand_full = self._get_full(cand_abs)
            if src_full == cand_full:
                return cand_rel

        return None


def copy_selected_files(
    items: List[CompareNewFile],
    dest_dir: Path,
    dry_run: bool = False,
) -> Tuple[int, int]:
    """
    Copy selected new files into dest_dir using their proposed relative paths.
    Returns (copied_count, failed_count).
    """
    copied = 0
    failed = 0
    for item in items:
        src_path = Path(item.abs_path)
        target_path = dest_dir / item.proposed_rel_path
        try:
            if dry_run:
                logger.info(
                    "[DRY RUN] Would copy: %s -> %s (%s)",
                    item.rel_path,
                    item.proposed_rel_path,
                    format_bytes(item.size_bytes),
                )
            else:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, target_path)
                logger.info(
                    "Copied: %s -> %s (%s)",
                    item.rel_path,
                    item.proposed_rel_path,
                    format_bytes(item.size_bytes),
                )
            copied += 1
        except Exception as exc:
            logger.error("Failed to copy %s -> %s: %s", item.rel_path, item.proposed_rel_path, exc)
            failed += 1
    return copied, failed


def log_report(report: CompareReport) -> None:
    """Log a readable German/English summary and list of new files."""
    s = report.summary
    logger.info("=" * 60)
    logger.info("Media Comparator v%s - Ergebnis", report.version)
    logger.info("  Geprüft (Quelle):          %d", s.source_total)
    logger.info("  Bereits im Ziel (SHA-256): %d", s.already_present)
    logger.info("  Duplikate in Quelle:       %d", s.source_duplicates)
    logger.info("  Neu / fehlend im Ziel:     %d (%s)", s.new_count, format_bytes(s.new_total_bytes))
    logger.info("=" * 60)

    if report.new_files:
        logger.info("Neue Dateien (Vorschlag zur Übernahme):")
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
    else:
        logger.info("Keine neuen Dateien gefunden — alle Inhalte sind bereits im Ziel vorhanden.")


def load_files_from(path_str: str) -> Set[str]:
    """Read newline-delimited relative paths from a selection file."""
    content = Path(path_str).read_text(encoding="utf-8")
    return {line.strip() for line in content.splitlines() if line.strip()}


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Compare two media directories by content (size + SHA-256) and optionally "
            "copy missing files while preserving relative folder structure (Variante A)."
        )
    )
    parser.add_argument("src_dir", help="Source directory to check (e.g. newly sorted folder)")
    parser.add_argument("dest_dir", help="Destination/archive directory (e.g. backup folder)")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="After listing missing files, ask for confirmation and copy them into dest_dir",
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
        help="Simulate copying without writing any files",
    )
    parser.add_argument(
        "--files-from",
        default=None,
        help="Path to file containing newline-delimited relative source paths to copy",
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
        logger.info("Media Comparator v%s - Starting", __version__)

    comparator = MediaComparator(str(src_path), str(dest_path), all_files=args.all_files)
    report = comparator.compare(show_progress=not args.json and sys.stdout.isatty())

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

    # Determine selection to copy
    selected_items = report.new_files
    if args.files_from:
        wanted = load_files_from(args.files_from)
        selected_items = [item for item in report.new_files if item.rel_path in wanted]
        logger.info(
            "Auswahl aus %s: %d von %d neuen Datei(en) ausgewählt",
            args.files_from,
            len(selected_items),
            len(report.new_files),
        )

    if not args.apply and not args.dry_run:
        return

    if not selected_items:
        logger.info("Keine Dateien zum Kopieren ausgewählt.")
        return

    total_selected_bytes = sum(item.size_bytes for item in selected_items)

    if args.dry_run:
        copied, failed = copy_selected_files(selected_items, dest_path.resolve(), dry_run=True)
        logger.info(
            "[DRY RUN] Zusammenfassung: %d Datei(en) (%s) würden kopiert, %d Fehler.",
            copied,
            format_bytes(total_selected_bytes),
            failed,
        )
        return

    if not args.yes:
        prompt = (
            f"\nMöchtest du diese {len(selected_items)} Datei(en) "
            f"({format_bytes(total_selected_bytes)}) nach '{dest_path}' kopieren? [j/N]: "
        )
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("j", "ja", "y", "yes"):
            logger.info("Abgebrochen — keine Dateien kopiert.")
            return

    copied, failed = copy_selected_files(selected_items, dest_path.resolve(), dry_run=False)
    logger.info("=" * 60)
    logger.info(
        "Übernahme abgeschlossen: %d kopiert (%s), %d Fehler.",
        copied,
        format_bytes(total_selected_bytes),
        failed,
    )
    logger.info("=" * 60)
    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
