"""Automated pytest suite for sort-media.py."""

import importlib.util
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "sort-media.py"


def _load_sort_media():
    spec = importlib.util.spec_from_file_location("sort_media", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


sort_media = _load_sort_media()
MediaSorter = sort_media.MediaSorter


def _create_jpg(
    path: Path,
    color=(120, 140, 160),
    ifd0_datetime: Optional[str] = None,
    sub_original: Optional[str] = None,
    sub_digitized: Optional[str] = None,
) -> Path:
    img = Image.new("RGB", (32, 32), color=color)
    exif = Image.Exif()
    if ifd0_datetime is not None:
        exif[sort_media.EXIF_TAG_DATETIME] = ifd0_datetime
    if sub_original is not None or sub_digitized is not None:
        sub_ifd = exif.get_ifd(sort_media.EXIF_IFD_TAG)
        if sub_original is not None:
            sub_ifd[sort_media.EXIF_TAG_DATETIME_ORIGINAL] = sub_original
        if sub_digitized is not None:
            sub_ifd[sort_media.EXIF_TAG_DATETIME_DIGITIZED] = sub_digitized
    img.save(path, format="JPEG", exif=exif.tobytes())
    return path


def _create_png(path: Path, color=(80, 90, 100)) -> Path:
    img = Image.new("RGB", (32, 32), color=color)
    img.save(path, format="PNG")
    return path


def _create_apple_mov(path: Path) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available to synthesize test .mov")
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=16x16:d=0.1",
        "-metadata",
        "creation_time=2024-07-15T12:30:45Z",
        "-metadata",
        "com.apple.quicktime.creationdate=2024-07-15T14:30:45+0200",
        "-movflags",
        "use_metadata_tags",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"ffmpeg failed: {result.stderr}"
    return path


class TestExifSubIfd:
    def test_prefers_sub_ifd_datetime_original_over_ifd0_and_digitized(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()

        jpg = _create_jpg(
            src / "IMG_1001.JPG",
            ifd0_datetime="2025:12:31 23:59:59",
            sub_digitized="2024:06:10 11:22:33",
            sub_original="2023:05:14 09:15:42",
        )

        # Verify Pillow actually wrote tags into the Exif Sub-IFD (not IFD0)
        with Image.open(jpg) as loaded:
            exif_data = loaded.getexif()
            assert exif_data.get(sort_media.EXIF_TAG_DATETIME_ORIGINAL) is None
            assert exif_data.get(sort_media.EXIF_TAG_DATETIME) == "2025:12:31 23:59:59"
            sub_ifd = exif_data.get_ifd(sort_media.EXIF_IFD_TAG)
            assert sub_ifd.get(sort_media.EXIF_TAG_DATETIME_ORIGINAL) == "2023:05:14 09:15:42"

        sorter = MediaSorter(str(src), str(dest))
        short_date, long_dt = sorter.get_image_timestamps(str(jpg))
        assert short_date == "2023-05-14"
        assert long_dt == "2023-05-14_09-15-42"

    def test_priority_digitized_beats_ifd0_datetime(self, tmp_path):
        jpg = _create_jpg(
            tmp_path / "IMG_1002.JPG",
            ifd0_datetime="2025:01:02 03:04:05",
            sub_digitized="2024:04:05 16:17:18",
        )
        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        assert sorter.get_image_timestamps(str(jpg)) == ("2024-04-05", "2024-04-05_16-17-18")

    def test_falls_back_to_ifd0_datetime_when_sub_ifd_absent(self, tmp_path):
        jpg = _create_jpg(tmp_path / "IMG_1003.JPG", ifd0_datetime="2022:11:03 08:09:10")
        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        assert sorter.get_image_timestamps(str(jpg)) == ("2022-11-03", "2022-11-03_08-09-10")

    def test_invalid_sub_ifd_timestamp_falls_through(self, tmp_path):
        jpg = _create_jpg(
            tmp_path / "IMG_1004.JPG",
            sub_original="0000:00:00 00:00:00",
            sub_digitized="2024:08:20 12:00:00",
            ifd0_datetime="2025:08:20 12:00:00",
        )
        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        assert sorter.get_image_timestamps(str(jpg)) == ("2024-08-20", "2024-08-20_12-00-00")


class TestVideoMetadata:
    @pytest.mark.parametrize("tool", ["exiftool", "ffprobe"])
    def test_apple_mov_creation_date_with_timezone(self, tmp_path, tool):
        if not shutil.which(tool):
            pytest.skip(f"{tool} not installed")
        mov = _create_apple_mov(tmp_path / "IMG_2001.MOV")

        sorter = MediaSorter(str(tmp_path), str(tmp_path), video_tool=tool)
        short_date, long_dt = sorter.get_video_timestamps(str(mov))
        assert short_date == "2024-07-15"
        assert long_dt == "2024-07-15_14-30-45"

    def test_missing_video_tools_exits_with_helpful_error(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sort_media.shutil, "which", lambda _name: None)
        with pytest.raises(SystemExit) as exc_info:
            sort_media.main([str(tmp_path)])
        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "brew install exiftool" in captured.err


class TestMacOSFallback:
    def test_uses_st_birthtime_instead_of_ctime_or_mtime(self, tmp_path, monkeypatch):
        png = _create_png(tmp_path / "screenshot.png")
        birthtime = datetime(2023, 3, 10, 14, 25, 30).timestamp()
        ctime = datetime(2021, 1, 1, 0, 0, 0).timestamp()
        mtime = datetime(2024, 9, 20, 18, 0, 0).timestamp()

        real_stat = os.stat
        fake_stat = SimpleNamespace(st_birthtime=birthtime, st_ctime=ctime, st_mtime=mtime)

        def patched_stat(path, *args, **kwargs):
            if str(path) == str(png):
                return fake_stat
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(sort_media.os, "stat", patched_stat)

        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        assert sorter.get_file_creation_fallback(str(png)) == (
            "2023-03-10",
            "2023-03-10_14-25-30",
        )

    def test_falls_back_to_st_mtime_when_birthtime_missing(self, tmp_path, monkeypatch):
        png = _create_png(tmp_path / "legacy.png")
        ctime = datetime(2021, 1, 1, 0, 0, 0).timestamp()
        mtime = datetime(2024, 9, 20, 18, 5, 10).timestamp()

        real_stat = os.stat
        fake_stat = SimpleNamespace(st_ctime=ctime, st_mtime=mtime)

        def patched_stat(path, *args, **kwargs):
            if str(path) == str(png):
                return fake_stat
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(sort_media.os, "stat", patched_stat)

        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        assert sorter.get_file_creation_fallback(str(png)) == (
            "2024-09-20",
            "2024-09-20_18-05-10",
        )


class TestDeduplicationAndNaming:
    def test_identical_duplicate_is_skipped_without_counter_suffix(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        (dest / "2024-05-10").mkdir(parents=True)

        src_file = _create_jpg(
            src / "IMG_3001.JPG",
            color=(10, 20, 30),
            sub_original="2024:05:10 14:22:33",
        )
        existing = dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3001.jpg"
        shutil.copy2(src_file, existing)

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["duplicates"] == 1
        assert stats["copied"] == 0
        assert stats["processed"] == 0
        assert not (dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3001_001.jpg").exists()

    def test_name_collision_with_different_content_gets_001_suffix(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        (dest / "2024-05-10").mkdir(parents=True)

        _create_jpg(
            src / "IMG_3002.JPG",
            color=(250, 10, 10),
            sub_original="2024:05:10 14:22:33",
        )
        _create_jpg(
            dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3002.jpg",
            color=(10, 10, 250),
            sub_original="2024:05:10 14:22:33",
        )

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["duplicates"] == 0
        assert stats["copied"] == 1
        assert (dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3002_001.jpg").exists()

    def test_multi_level_collision_detects_duplicate_at_001(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        (dest / "2024-05-10").mkdir(parents=True)

        src_file = _create_jpg(
            src / "IMG_3003.JPG",
            color=(40, 180, 90),
            sub_original="2024:05:10 14:22:33",
        )
        _create_jpg(
            dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3003.jpg",
            color=(200, 10, 10),
            sub_original="2024:05:10 14:22:33",
        )
        shutil.copy2(
            src_file,
            dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3003_001.jpg",
        )

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["duplicates"] == 1
        assert stats["copied"] == 0
        assert not (dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_3003_002.jpg").exists()

    def test_already_prefixed_filename_is_idempotent(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()

        _create_jpg(
            src / "2024-05-10_14-22-33_IMG_1234.JPG",
            sub_original="2024:05:10 14:22:33",
        )

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["copied"] == 1
        expected = dest / "2024-05-10" / "2024-05-10_14-22-33_IMG_1234.jpg"
        assert expected.exists()
        assert not (
            dest / "2024-05-10" / "2024-05-10_14-22-33_2024-05-10_14-22-33_IMG_1234.jpg"
        ).exists()


def _create_heic(
    path: Path,
    color=(120, 140, 160),
    date_time_original: Optional[str] = None,
    create_date: Optional[str] = None,
    modify_date: Optional[str] = None,
) -> Path:
    if not shutil.which("heif-enc"):
        pytest.skip("heif-enc not available to synthesize test .heic")
    tmp_jpg = path.with_suffix(".tmp.jpg")
    Image.new("RGB", (32, 32), color=color).save(tmp_jpg, format="JPEG")
    try:
        enc = subprocess.run(
            ["heif-enc", str(tmp_jpg), "-o", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert enc.returncode == 0, f"heif-enc failed: {enc.stderr}"
    finally:
        tmp_jpg.unlink(missing_ok=True)

    tag_args = []
    if date_time_original is not None:
        tag_args.append(f"-DateTimeOriginal={date_time_original}")
    if create_date is not None:
        tag_args.append(f"-CreateDate={create_date}")
    if modify_date is not None:
        tag_args.append(f"-ModifyDate={modify_date}")

    if tag_args:
        if not shutil.which("exiftool"):
            pytest.skip("exiftool not available to tag test .heic")
        tag = subprocess.run(
            ["exiftool", "-overwrite_original", *tag_args, str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert tag.returncode == 0, f"exiftool failed: {tag.stderr}"

    return path


class TestHeicSupport:
    def test_heic_prefers_datetime_original_and_copies_file(self, tmp_path):
        if not shutil.which("exiftool"):
            pytest.skip("exiftool not installed")
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()

        heic = _create_heic(
            src / "IMG_7001.HEIC",
            date_time_original="2024:08:15 16:45:10",
            create_date="2025:01:02 03:04:05",
            modify_date="2026:01:01 00:00:00",
        )

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["copied"] == 1
        assert stats["duplicates"] == 0
        assert stats["failed"] == 0
        assert heic.exists()
        assert (dest / "2024-08-15" / "2024-08-15_16-45-10_IMG_7001.heic").exists()

    def test_heic_duplicate_is_skipped(self, tmp_path):
        if not shutil.which("exiftool"):
            pytest.skip("exiftool not installed")
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()

        _create_heic(
            src / "IMG_7002.HEIC",
            date_time_original="2024:08:15 16:45:10",
        )

        first_stats = MediaSorter(str(src), str(dest), copy_mode=True).run()
        assert first_stats["copied"] == 1

        second_stats = MediaSorter(str(src), str(dest), copy_mode=True).run()
        assert second_stats["duplicates"] == 1
        assert second_stats["copied"] == 0
        assert not (dest / "2024-08-15" / "2024-08-15_16-45-10_IMG_7002_001.heic").exists()

    def test_heic_without_exif_falls_back_to_birthtime(self, tmp_path, monkeypatch):
        if not shutil.which("exiftool"):
            pytest.skip("exiftool not installed")
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()

        heic = _create_heic(src / "IMG_7003.heic")
        birthtime = datetime(2023, 7, 4, 12, 30, 0).timestamp()
        real_stat = os.stat
        orig = real_stat(heic)

        class _StatProxy:
            st_birthtime = birthtime
            st_ctime = datetime(2021, 1, 1, 0, 0, 0).timestamp()
            st_mtime = datetime(2025, 1, 1, 0, 0, 0).timestamp()

            def __getattr__(self, name):
                return getattr(orig, name)

        fake_stat = _StatProxy()

        def patched_stat(path, *args, **kwargs):
            if str(path) == str(heic):
                return fake_stat
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(sort_media.os, "stat", patched_stat)

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["copied"] == 1
        assert (dest / "2023-07-04" / "2023-07-04_12-30-00_IMG_7003.heic").exists()

    def test_collect_files_includes_heic_and_heif_case_insensitive(self, tmp_path):
        (tmp_path / "a.HEIC").write_bytes(b"1")
        (tmp_path / "b.heif").write_bytes(b"2")
        (tmp_path / "c.HEIF").write_bytes(b"3")
        (tmp_path / "d.JPG").write_bytes(b"4")
        (tmp_path / "e.txt").write_bytes(b"5")

        sorter = MediaSorter(str(tmp_path), str(tmp_path))
        names = [Path(p).name for p in sorter.collect_files(sort_media.SUPPORTED_IMAGE_FORMATS)]
        assert names == ["a.HEIC", "b.heif", "c.HEIF", "d.JPG"]


class TestModesAndCli:
    def test_dry_run_makes_no_filesystem_changes(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()
        src_file = _create_jpg(src / "IMG_4001.JPG", sub_original="2024:09:01 10:20:30")

        sorter = MediaSorter(str(src), str(dest), dry_run=True)
        stats = sorter.run()

        assert stats["moved"] == 1
        assert src_file.exists()
        assert list(dest.iterdir()) == []

    def test_copy_mode_preserves_source_file(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        src.mkdir()
        dest.mkdir()
        src_file = _create_jpg(src / "IMG_4002.JPG", sub_original="2024:09:02 10:20:30")

        sorter = MediaSorter(str(src), str(dest), copy_mode=True)
        stats = sorter.run()

        assert stats["copied"] == 1
        assert stats["moved"] == 0
        assert src_file.exists()
        assert (dest / "2024-09-02" / "2024-09-02_10-20-30_IMG_4002.jpg").exists()

    def test_year_folders_flag_changes_layout(self, tmp_path):
        src_flat = tmp_path / "src_flat"
        dest_flat = tmp_path / "dest_flat"
        src_year = tmp_path / "src_year"
        dest_year = tmp_path / "dest_year"
        for d in (src_flat, dest_flat, src_year, dest_year):
            d.mkdir()

        _create_jpg(src_flat / "IMG_5001.JPG", sub_original="2024:03:15 08:00:00")
        _create_jpg(src_year / "IMG_5001.JPG", sub_original="2024:03:15 08:00:00")

        MediaSorter(str(src_flat), str(dest_flat), year_folders=False).run()
        MediaSorter(str(src_year), str(dest_year), year_folders=True).run()

        assert (dest_flat / "2024-03-15" / "2024-03-15_08-00-00_IMG_5001.jpg").exists()
        assert (dest_year / "2024" / "2024-03-15" / "2024-03-15_08-00-00_IMG_5001.jpg").exists()

    def test_cli_end_to_end_with_argparse_flags_and_log_file(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        log_file = tmp_path / "logs" / "run.log"
        src.mkdir()
        dest.mkdir()

        src_file = _create_jpg(src / "IMG_6001.JPG", sub_original="2024:11:20 19:45:00")

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                str(src),
                str(dest),
                "--copy",
                "--year-folders",
                "--dry-run",
                "--log-file",
                str(log_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert src_file.exists()
        assert list(dest.iterdir()) == []
        assert log_file.exists()
        log_content = log_file.read_text(encoding="utf-8")
        assert "Mode: copy" in log_content
        assert "Year folders: True" in log_content
        assert "Dry run mode: True" in log_content
        assert "2024/2024-11-20/2024-11-20_19-45-00_IMG_6001.jpg" in log_content
        assert "Duplicates skipped: 0" in log_content

    def test_version_matches_version_file_and_cli_flag(self):
        expected = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        assert sort_media.__version__ == expected

        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert expected in result.stdout
