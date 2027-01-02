"""
Media File Sorter

Sorts media files (JPG, JPEG, PNG, HEIC, HEIF, MOV, MP4) into subdirectories based on metadata
timestamps. Supports flat YYYY-MM-DD/ folders (default) or YYYY/YYYY-MM-DD/ folders
(--year-folders), idempotent timestamp prefixes, SHA-256 deduplication on collisions,
non-destructive copying (--copy), and safe video metadata extraction via exiftool
(preferred) or ffprobe.

Usage:
    python sort-media.py <src_dir> [dest_dir] [--dry-run] [--copy] [--year-folders] [--log-file FILE]
"""

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from PIL import Image
except ImportError:
    print("Error: Pillow library not found. Install with: pip install Pillow", file=sys.stderr)
    sys.exit(1)

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HAS_PILLOW_HEIF = True
except ImportError:
    HAS_PILLOW_HEIF = False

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

# EXIF tags & IFD pointer
EXIF_IFD_TAG = 0x8769  # Exif Sub-IFD pointer in IFD0
EXIF_TAG_DATETIME = 306  # IFD0 DateTime (file modification)
EXIF_TAG_DATETIME_ORIGINAL = 36867  # Exif Sub-IFD DateTimeOriginal (capture time)
EXIF_TAG_DATETIME_DIGITIZED = 36868  # Exif Sub-IFD DateTimeDigitized

MIN_VALID_YEAR = 1970
MAX_VALID_YEAR = datetime.now().year + 1

SUPPORTED_IMAGE_FORMATS = ["jpg", "jpeg", "png", "heic", "heif"]
HEIF_FORMATS = {"heic", "heif"}
SUPPORTED_VIDEO_FORMATS = ["mov", "mp4"]

EXIFTOOL_IMAGE_TAGS = [
    "DateTimeOriginal",
    "CreateDate",
    "ModifyDate",
]

TIMESTAMP_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_")
EXIF_DATETIME_RE = re.compile(r"^(\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2})")
VIDEO_DATETIME_RE = re.compile(
    r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[T ](\d{2}):(\d{2}):(\d{2})"
    r"(?:\.\d+)?"
    r"(Z|[+-]\d{2}:?\d{2})?$"
)

EXIFTOOL_TAGS = [
    "CreationDate",
    "DateTimeOriginal",
    "CreateDate",
    "MediaCreateDate",
    "TrackCreateDate",
]

FFPROBE_TAGS = [
    "com.apple.quicktime.creationdate",
    "creation_time",
]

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


def setup_logging(log_file: Optional[str] = "media_sorter.log") -> None:
    """Configure console and optional file logging without creating duplicate handlers."""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    # Reset existing handlers attached by previous setup_logging calls
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    if log_file:
        log_path = Path(log_file)
        if log_path.parent and str(log_path.parent) not in ("", "."):
            log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)


def detect_video_tool() -> Optional[str]:
    """Return preferred installed video metadata tool ('exiftool' or 'ffprobe'), or None."""
    if shutil.which("exiftool"):
        return "exiftool"
    if shutil.which("ffprobe"):
        return "ffprobe"
    return None


def compute_sha256(file_path: str, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hex digest for a file by reading it in chunks."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class MediaSorter:
    """Main class for sorting media files by metadata timestamps."""

    def __init__(
        self,
        src_dir: str,
        dest_dir: str,
        dry_run: bool = False,
        copy_mode: bool = False,
        year_folders: bool = False,
        video_tool: Optional[str] = None,
        progress: Optional[ProgressReporter] = None,
        stop_token: Optional[StopToken] = None,
    ):
        self.src_dir = src_dir
        self.dest_dir = dest_dir
        self.dry_run = dry_run
        self.copy_mode = copy_mode
        self.year_folders = year_folders
        self.video_tool = video_tool if video_tool is not None else detect_video_tool()
        self.progress = progress
        self.stop_token = stop_token
        self.stats: Dict[str, int] = {
            "processed": 0,
            "moved": 0,
            "copied": 0,
            "duplicates": 0,
            "skipped": 0,
            "failed": 0,
        }

    def validate_date(self, date_obj: Optional[datetime]) -> bool:
        """Validate that date is within reasonable bounds."""
        if date_obj is None:
            return False
        return MIN_VALID_YEAR <= date_obj.year <= MAX_VALID_YEAR

    def _parse_exif_datetime(self, raw_value: object) -> Optional[datetime]:
        """Parse an EXIF datetime value into a validated naive datetime."""
        if raw_value is None:
            return None
        if isinstance(raw_value, bytes):
            raw_str = raw_value.decode("utf-8", errors="ignore")
        else:
            raw_str = str(raw_value)
        cleaned = raw_str.replace("\x00", "").strip()
        if not cleaned:
            return None

        match = EXIF_DATETIME_RE.match(cleaned)
        if not match:
            return None

        try:
            dt = datetime.strptime(match.group(1), "%Y:%m:%d %H:%M:%S")
        except ValueError:
            return None

        return dt if self.validate_date(dt) else None

    def _extract_image_timestamp_exiftool(
        self, filename: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """Extract EXIF timestamp from HEIC/HEIF images using exiftool."""
        file_name = Path(filename).name
        if not shutil.which("exiftool"):
            logger.warning(
                "exiftool not found in PATH for HEIC/HEIF file %s. "
                "Install with: brew install exiftool (or pip install pillow-heif)",
                file_name,
            )
            return None, None

        cmd = [
            "exiftool",
            "-json",
            "-s",
            *[f"-{tag}" for tag in EXIFTOOL_IMAGE_TAGS],
            filename,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
            if result.returncode != 0:
                logger.error(
                    "exiftool failed for %s (exit %d): %s",
                    file_name,
                    result.returncode,
                    result.stderr.strip(),
                )
                return None, None

            payload = json.loads(result.stdout or "[]")
            if not payload or not isinstance(payload, list) or not isinstance(payload[0], dict):
                logger.warning("No EXIF data found in %s", file_name)
                return None, None

            metadata = payload[0]
            for tag in EXIFTOOL_IMAGE_TAGS:
                raw_value = metadata.get(tag)
                if not raw_value:
                    continue
                dt = self._parse_exif_datetime(raw_value)
                if dt is not None:
                    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d_%H-%M-%S")
                logger.warning(
                    "Ignoring invalid EXIF timestamp in %s (%s): %r",
                    file_name,
                    tag,
                    raw_value,
                )

            logger.warning("No valid timestamp tags found in %s", file_name)
            return None, None
        except Exception as e:
            logger.error("Error reading EXIF via exiftool from %s: %s", file_name, e)
            return None, None

    def get_image_timestamps(self, filename: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Extract timestamp from image EXIF data, reading the Exif Sub-IFD (0x8769).
        Uses exiftool for HEIC/HEIF when pillow-heif is not installed.
        Priority: Exif-IFD DateTimeOriginal (36867) -> Exif-IFD DateTimeDigitized (36868)
                  -> IFD0 DateTime (306).
        Returns: (short_date, long_datetime) as ('YYYY-MM-DD', 'YYYY-MM-DD_HH-MM-SS')
        """
        ext = Path(filename).suffix.lstrip(".").lower()
        if ext in HEIF_FORMATS and not HAS_PILLOW_HEIF:
            return self._extract_image_timestamp_exiftool(filename)

        file_name = Path(filename).name
        try:
            with Image.open(filename) as img:
                exif_data = img.getexif()
                if not exif_data:
                    logger.warning("No EXIF data found in %s", file_name)
                    return None, None

                exif_ifd = exif_data.get_ifd(EXIF_IFD_TAG) or {}

                candidates = [
                    ("ExifIFD.DateTimeOriginal", exif_ifd.get(EXIF_TAG_DATETIME_ORIGINAL)),
                    ("ExifIFD.DateTimeDigitized", exif_ifd.get(EXIF_TAG_DATETIME_DIGITIZED)),
                    ("IFD0.DateTime", exif_data.get(EXIF_TAG_DATETIME)),
                ]

                for tag_name, raw_value in candidates:
                    if not raw_value:
                        continue
                    dt = self._parse_exif_datetime(raw_value)
                    if dt is not None:
                        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d_%H-%M-%S")
                    logger.warning(
                        "Ignoring invalid EXIF timestamp in %s (%s): %r",
                        file_name,
                        tag_name,
                        raw_value,
                    )

                logger.warning("No valid timestamp tags found in %s", file_name)
                return None, None

        except Exception as e:
            logger.error("Error reading EXIF from %s: %s", file_name, e)
            return None, None

    def _parse_video_timestamp(self, raw_value: object) -> Optional[datetime]:
        """
        Parse a video metadata timestamp string into a validated naive local datetime.
        - Semicolon-separated values are tried in order.
        - Explicit UTC ('Z') timestamps are converted to the local timezone.
        - Non-Z timezone offsets (e.g. '+02:00', '+0200') preserve local wall-clock time.
        """
        if raw_value is None:
            return None
        for part in str(raw_value).split(";"):
            candidate = part.strip()
            if not candidate:
                continue
            match = VIDEO_DATETIME_RE.match(candidate)
            if not match:
                continue
            year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
            tz_str = match.group(7)
            try:
                if tz_str == "Z":
                    dt = datetime(
                        year, month, day, hour, minute, second, tzinfo=timezone.utc
                    ).astimezone().replace(tzinfo=None)
                else:
                    # Preserve local wall-clock time for explicit non-Z offsets or naive values
                    dt = datetime(year, month, day, hour, minute, second)
            except ValueError:
                continue

            if self.validate_date(dt):
                return dt
        return None

    def _extract_video_timestamp_exiftool(self, filename: str) -> Optional[datetime]:
        """Extract creation timestamp from video using exiftool (preferred)."""
        cmd = [
            "exiftool",
            "-json",
            "-s",
            "-api",
            "QuickTimeUTC=1",
            *[f"-{tag}" for tag in EXIFTOOL_TAGS],
            filename,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if result.returncode != 0:
            logger.error(
                "exiftool failed for %s (exit %d): %s",
                Path(filename).name,
                result.returncode,
                result.stderr.strip(),
            )
            return None

        payload = json.loads(result.stdout or "[]")
        if not payload or not isinstance(payload, list):
            return None

        metadata = payload[0]
        if not isinstance(metadata, dict):
            return None

        for tag in EXIFTOOL_TAGS:
            raw_value = metadata.get(tag)
            if not raw_value:
                continue
            dt = self._parse_video_timestamp(raw_value)
            if dt is not None:
                return dt
            logger.warning(
                "Ignoring invalid video timestamp in %s (%s): %r",
                Path(filename).name,
                tag,
                raw_value,
            )
        return None

    def _extract_video_timestamp_ffprobe(self, filename: str) -> Optional[datetime]:
        """Extract creation timestamp from video using ffprobe (fallback)."""
        cmd = [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            filename,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if result.returncode != 0:
            logger.error(
                "ffprobe failed for %s (exit %d): %s",
                Path(filename).name,
                result.returncode,
                result.stderr.strip(),
            )
            return None

        payload = json.loads(result.stdout or "{}")
        tag_sources: List[Dict[str, object]] = []
        format_tags = (payload.get("format") or {}).get("tags")
        if isinstance(format_tags, dict):
            tag_sources.append({k.lower(): v for k, v in format_tags.items()})
        for stream in payload.get("streams") or []:
            stream_tags = stream.get("tags") if isinstance(stream, dict) else None
            if isinstance(stream_tags, dict):
                tag_sources.append({k.lower(): v for k, v in stream_tags.items()})

        for tag in FFPROBE_TAGS:
            for source in tag_sources:
                raw_value = source.get(tag)
                if not raw_value:
                    continue
                dt = self._parse_video_timestamp(raw_value)
                if dt is not None:
                    return dt
                logger.warning(
                    "Ignoring invalid ffprobe timestamp in %s (%s): %r",
                    Path(filename).name,
                    tag,
                    raw_value,
                )
        return None

    def get_video_timestamps(self, filename: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Extract timestamp from video metadata (MOV/MP4) using exiftool or ffprobe.
        Returns: (short_date, long_datetime) as ('YYYY-MM-DD', 'YYYY-MM-DD_HH-MM-SS')
        """
        file_name = Path(filename).name
        if not self.video_tool:
            logger.error(
                "Neither 'exiftool' nor 'ffprobe' found in PATH. "
                "Install with: brew install exiftool (recommended) or brew install ffmpeg"
            )
            return None, None

        try:
            if self.video_tool == "exiftool":
                dt = self._extract_video_timestamp_exiftool(filename)
            elif self.video_tool == "ffprobe":
                dt = self._extract_video_timestamp_ffprobe(filename)
            else:
                logger.error("Unsupported video metadata tool: %s", self.video_tool)
                return None, None

            if dt is None:
                logger.warning("No valid video timestamp found in %s", file_name)
                return None, None

            return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d_%H-%M-%S")
        except Exception as e:
            logger.error("Error reading video metadata from %s: %s", file_name, e)
            return None, None

    def get_file_creation_fallback(self, filename: str) -> Tuple[Optional[str], Optional[str]]:
        """Fallback: use macOS st_birthtime if available and valid, otherwise st_mtime."""
        file_name = Path(filename).name
        try:
            stat = os.stat(filename)
            birthtime = getattr(stat, "st_birthtime", None)
            used_birthtime = birthtime is not None and birthtime > 0
            timestamp = birthtime if used_birthtime else stat.st_mtime
            dt = datetime.fromtimestamp(timestamp)

            if not self.validate_date(dt) and used_birthtime:
                logger.warning(
                    "Invalid birthtime in %s (%s), falling back to st_mtime",
                    file_name,
                    dt.year,
                )
                dt = datetime.fromtimestamp(stat.st_mtime)

            if not self.validate_date(dt):
                logger.warning("Invalid fallback timestamp in %s: %s", file_name, dt.year)
                return None, None

            logger.info("Using file timestamp as fallback for %s", file_name)
            return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d_%H-%M-%S")
        except Exception as e:
            logger.error("Error getting file timestamp for %s: %s", file_name, e)
            return None, None

    def generate_unique_filename(
        self, src_path: str, dest_dir: str, base_name: str, extension: str
    ) -> Optional[str]:
        """
        Generate a unique filename in dest_dir, checking SHA-256 hashes on collisions.
        Returns None if an identical file (duplicate) already exists at destination.
        """
        src_hash: Optional[str] = None

        for counter in range(0, 1000):
            if counter == 0:
                candidate = f"{base_name}.{extension}"
            else:
                candidate = f"{base_name}_{counter:03d}.{extension}"

            target_path = os.path.join(dest_dir, candidate)
            if not os.path.exists(target_path):
                if counter > 0:
                    logger.info("Filename collision detected, using %s", candidate)
                return candidate

            if os.path.samefile(src_path, target_path):
                logger.info(
                    "Duplicate skipped (same file): %s == %s",
                    Path(src_path).name,
                    candidate,
                )
                return None

            if src_hash is None:
                src_hash = compute_sha256(src_path)
            target_hash = compute_sha256(target_path)

            if src_hash == target_hash:
                logger.info(
                    "Duplicate skipped (identical SHA-256): %s matches existing %s",
                    Path(src_path).name,
                    candidate,
                )
                return None

        raise RuntimeError(f"Too many filename collisions for {base_name}")

    def check_disk_space(self, file_path: str) -> bool:
        """Check if there's enough disk space on the destination volume."""
        try:
            file_size = os.path.getsize(file_path)
            stat = shutil.disk_usage(self.dest_dir)
            # Require at least 100MB free or 2x file size, whichever is larger
            required_space = max(file_size * 2, 100 * 1024 * 1024)
            if stat.free < required_space:
                logger.error("Insufficient disk space. Free: %.2f GB", stat.free / (1024**3))
                return False
            return True
        except Exception as e:
            logger.error("Error checking disk space: %s", e)
            return False

    def _build_relative_target_dir(self, short_date: str) -> str:
        """Return target directory relative to dest_dir based on --year-folders."""
        if self.year_folders:
            return os.path.join(short_date[:4], short_date)
        return short_date

    def process_file(self, file_path: str, file_type: str) -> bool:
        """
        Process a single file: extract timestamp, deduplicate, and copy/move it.
        Returns True if processed (moved, copied, or skipped as duplicate), False on error/skip.
        """
        file_name = Path(file_path).name
        try:
            extension = Path(file_path).suffix.lstrip(".").lower()

            if file_type == "image":
                short_date, long_datetime = self.get_image_timestamps(file_path)
            elif file_type == "video":
                short_date, long_datetime = self.get_video_timestamps(file_path)
            else:
                logger.error("Unknown file type: %s", file_type)
                return False

            if short_date is None or long_datetime is None:
                logger.info("Trying fallback method for %s", file_name)
                short_date, long_datetime = self.get_file_creation_fallback(file_path)

            if short_date is None or long_datetime is None:
                logger.error("Could not determine timestamp for %s, skipping", file_name)
                self.stats["skipped"] += 1
                return False

            rel_dir = self._build_relative_target_dir(short_date)
            target_dir = os.path.join(self.dest_dir, rel_dir)

            # Idempotent naming: do not prepend timestamp prefix if already present
            original_stem = Path(file_path).stem
            if TIMESTAMP_PREFIX_RE.match(original_stem):
                new_base_name = original_stem
            else:
                new_base_name = f"{long_datetime}_{original_stem}"

            new_file_name = self.generate_unique_filename(
                file_path, target_dir, new_base_name, extension
            )
            if new_file_name is None:
                self.stats["duplicates"] += 1
                return True

            if not self.dry_run and not self.check_disk_space(file_path):
                logger.error("Skipping %s due to insufficient disk space", file_name)
                self.stats["skipped"] += 1
                return False

            if not self.dry_run and not os.path.exists(target_dir):
                os.makedirs(target_dir, exist_ok=True)
                logger.info("Created directory: %s", rel_dir)

            target_path = os.path.join(target_dir, new_file_name)
            rel_target = os.path.join(rel_dir, new_file_name)

            if self.copy_mode:
                if self.dry_run:
                    logger.info("[DRY RUN] Would copy: %s -> %s", file_name, rel_target)
                else:
                    atomic_copy2(Path(file_path), Path(target_path), stop_token=self.stop_token)
                    logger.info("Copied: %s -> %s", file_name, rel_target)
                self.stats["copied"] += 1
            else:
                if self.dry_run:
                    logger.info("[DRY RUN] Would move: %s -> %s", file_name, rel_target)
                else:
                    shutil.move(file_path, target_path)
                    logger.info("Moved: %s -> %s", file_name, rel_target)
                self.stats["moved"] += 1

            self.stats["processed"] += 1
            return True

        except StopRequested:
            raise
        except Exception as e:
            logger.error("Error processing %s: %s", file_name, e)
            self.stats["failed"] += 1
            return False

    def collect_files(self, extensions: List[str]) -> List[str]:
        """Collect non-hidden files matching extensions (case-insensitive) in src_dir."""
        ext_set = {ext.lower().lstrip(".") for ext in extensions}
        src_path = Path(self.src_dir)
        files = [
            str(entry)
            for entry in sorted(src_path.iterdir(), key=lambda p: p.name.lower())
            if entry.is_file()
            and not entry.name.startswith(".")
            and entry.suffix.lstrip(".").lower() in ext_set
        ]
        return files

    def process_files_by_type(self, extensions: List[str], file_type: str) -> None:
        """Process all files matching the given extensions."""
        all_files = self.collect_files(extensions)
        if not all_files:
            logger.info("No %s files found with extensions: %s", file_type, extensions)
            return

        logger.info("Found %d %s file(s) to process", len(all_files), file_type)
        phase = "Sortiere Bilder" if file_type == "image" else "Sortiere Videos"
        total = len(all_files)
        iterator = (
            tqdm(all_files, desc=f"Processing {file_type}s", unit="file")
            if (tqdm and not (self.progress and self.progress.enabled))
            else all_files
        )
        for idx, file_path in enumerate(iterator, start=1):
            if self.stop_token is not None:
                self.stop_token.check()
            if self.progress is not None:
                self.progress.emit(
                    phase=phase,
                    current=idx,
                    total=total,
                    detail=Path(file_path).name,
                )
            self.process_file(file_path, file_type)

    def run(self) -> Dict[str, int]:
        """Main execution method."""
        mode_label = "copy" if self.copy_mode else "move"
        logger.info("=" * 60)
        logger.info("Media Sorter v%s - Starting", __version__)
        logger.info("Source directory: %s", self.src_dir)
        logger.info("Destination directory: %s", self.dest_dir)
        logger.info("Mode: %s", mode_label)
        logger.info("Year folders: %s", self.year_folders)
        logger.info("Dry run mode: %s", self.dry_run)
        logger.info("Video metadata tool: %s", self.video_tool or "none")
        logger.info("=" * 60)

        self.process_files_by_type(SUPPORTED_IMAGE_FORMATS, "image")
        self.process_files_by_type(SUPPORTED_VIDEO_FORMATS, "video")

        logger.info("=" * 60)
        logger.info("Processing complete - Summary:")
        logger.info("  Total processed: %d", self.stats["processed"])
        logger.info("  Moved: %d", self.stats["moved"])
        logger.info("  Copied: %d", self.stats["copied"])
        logger.info("  Duplicates skipped: %d", self.stats["duplicates"])
        logger.info("  Skipped: %d", self.stats["skipped"])
        logger.info("  Failed: %d", self.stats["failed"])
        logger.info("=" * 60)
        return dict(self.stats)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Sort media files (JPG, JPEG, PNG, HEIC, HEIF, MOV, MP4) by metadata timestamps."
    )
    parser.add_argument("src_dir", help="Source directory containing media files")
    parser.add_argument(
        "dest_dir",
        nargs="?",
        default=None,
        help="Destination directory (optional, defaults to src_dir)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate operations without making changes",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy files instead of moving them (non-destructive)",
    )
    parser.add_argument(
        "--year-folders",
        action="store_true",
        help="Organize into YYYY/YYYY-MM-DD/ instead of flat YYYY-MM-DD/ folders",
    )
    parser.add_argument(
        "--log-file",
        default="media_sorter.log",
        help="Path to log file (default: media_sorter.log)",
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
    src_dir = args.src_dir
    dest_dir = args.dest_dir if args.dest_dir is not None else src_dir

    if not os.path.isdir(src_dir):
        print(f"Error: Source directory does not exist: {src_dir}", file=sys.stderr)
        sys.exit(1)

    if not os.path.isdir(dest_dir):
        print(f"Error: Destination directory does not exist: {dest_dir}", file=sys.stderr)
        sys.exit(1)

    if not args.dry_run and not os.access(dest_dir, os.W_OK):
        print(f"Error: No write permission for destination directory: {dest_dir}", file=sys.stderr)
        sys.exit(1)

    video_tool = detect_video_tool()
    if video_tool is None:
        print(
            "Error: Neither 'exiftool' nor 'ffprobe' was found in PATH.\n"
            "Video metadata extraction requires one of them. Install with:\n"
            "  brew install exiftool   (recommended, reads Apple QuickTime CreationDate + timezone)\n"
            "or:\n"
            "  brew install ffmpeg     (provides ffprobe)",
            file=sys.stderr,
        )
        sys.exit(1)

    setup_logging(args.log_file)
    stop_token = StopToken()
    install_signal_handlers(stop_token)
    progress = ProgressReporter(enabled=args.progress)

    sorter = MediaSorter(
        src_dir=src_dir,
        dest_dir=dest_dir,
        dry_run=args.dry_run,
        copy_mode=args.copy,
        year_folders=args.year_folders,
        video_tool=video_tool,
        progress=progress,
        stop_token=stop_token,
    )
    try:
        sorter.run()
    except StopRequested:
        logger.warning("Sauber abgebrochen — unfertige Temp-Dateien wurden entfernt.")
        sys.exit(130)


if __name__ == "__main__":
    main()
