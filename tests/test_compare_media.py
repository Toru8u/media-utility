"""Automated pytest suite for compare-media.py."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "compare-media.py"


def _load_compare_media():
    spec = importlib.util.spec_from_file_location("compare_media", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


compare_media = _load_compare_media()
MediaComparator = compare_media.MediaComparator


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestContentComparison:
    def test_identical_content_different_name_and_folder_is_already_present(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        payload = b"JPEG_DATA_IDENTICAL_" * 50

        _write(src / "2022-05-01" / "IMG_0001.JPG", payload)
        _write(dest / "archiv" / "2022-05-01_10-00-00_renamed.jpg", payload)

        report = MediaComparator(str(src), str(dest)).compare()
        assert report.summary.source_total == 1
        assert report.summary.already_present == 1
        assert report.summary.new_count == 0
        assert report.already_present_files[0].matched_dest_rel_path == (
            "archiv/2022-05-01_10-00-00_renamed.jpg"
        )

    def test_same_filename_and_size_different_content_gets_001_suffix(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        _write(src / "2022-06-10" / "photo.jpg", b"AAAA" * 100)
        _write(dest / "2022-06-10" / "photo.jpg", b"BBBB" * 100)

        report = MediaComparator(str(src), str(dest)).compare()
        assert report.summary.already_present == 0
        assert report.summary.new_count == 1

        new_item = report.new_files[0]
        assert new_item.name_collision is True
        assert new_item.rel_path == "2022-06-10/photo.jpg"
        assert new_item.proposed_rel_path == "2022-06-10/photo_001.jpg"

        copied, failed = compare_media.copy_selected_files(report.new_files, dest, dry_run=False)
        assert copied == 1 and failed == 0
        assert (dest / "2022-06-10" / "photo.jpg").read_bytes() == b"BBBB" * 100
        assert (dest / "2022-06-10" / "photo_001.jpg").read_bytes() == b"AAAA" * 100

    def test_unique_size_detected_without_hashing(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        _write(src / "2022-07-14" / "new_photo.heic", b"UNIQUE_HEIC_CONTENT")
        _write(src / "2022-07-14" / "new_video.MOV", b"UNIQUE_MOV_CONTENT_LONGER")
        _write(src / "2022-07-14" / "new_pic.jpg", b"X" * 7)
        _write(dest / "2022-01-01" / "existing.jpg", b"DIFFERENT_LENGTH")

        def fail_if_called(_path):
            raise AssertionError("Should not compute SHA-256 when byte sizes differ!")

        monkeypatch.setattr(compare_media, "compute_full_sha256", fail_if_called)
        monkeypatch.setattr(compare_media, "compute_partial_sha256", fail_if_called)

        report = MediaComparator(str(src), str(dest)).compare()
        assert report.summary.new_count == 3
        assert report.summary.already_present == 0

    def test_large_file_partial_hash_mismatch_skips_full_hash(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        size = 200 * 1024  # > 128 KB threshold
        _write(src / "clip.mov", b"A" + b"0" * (size - 1))
        _write(dest / "clip.mov", b"B" + b"0" * (size - 1))

        def fail_full(_path):
            raise AssertionError("Should not compute full SHA-256 when partial hash differs!")

        monkeypatch.setattr(compare_media, "compute_full_sha256", fail_full)

        report = MediaComparator(str(src), str(dest)).compare()
        assert report.summary.new_count == 1
        assert report.new_files[0].name_collision is True

    def test_internal_duplicate_in_source_is_flagged_once(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        dest.mkdir()
        payload = b"NEW_DUPLICATE_IN_SRC" * 20
        _write(src / "a" / "IMG_1.heic", payload)
        _write(src / "b" / "IMG_1_copy.heic", payload)

        report = MediaComparator(str(src), str(dest)).compare()
        assert report.summary.source_total == 2
        assert report.summary.new_count == 1
        assert report.summary.source_duplicates == 1
        assert report.new_files[0].rel_path == "a/IMG_1.heic"
        assert report.source_duplicate_files[0].rel_path == "b/IMG_1_copy.heic"
        assert report.source_duplicate_files[0].duplicate_of_rel_path == "a/IMG_1.heic"

    def test_hidden_files_and_non_media_ignored_by_default(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        dest.mkdir()
        _write(src / ".DS_Store", b"junk")
        _write(src / "._IMG_1.jpg", b"appledouble")
        _write(src / "notes.txt", b"hello")
        _write(src / "real.jpg", b"realdata")

        default_report = MediaComparator(str(src), str(dest)).compare()
        assert default_report.summary.source_total == 1
        assert default_report.new_files[0].rel_path == "real.jpg"

        all_report = MediaComparator(str(src), str(dest), all_files=True).compare()
        assert all_report.summary.source_total == 2


class TestCliAndConfirmation:
    def test_apply_prompt_decline_copies_nothing(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        dest.mkdir()
        _write(src / "2022-03-04" / "missing.jpg", b"NEW_CONTENT")

        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(src), str(dest), "--apply"],
            input="n\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert not (dest / "2022-03-04" / "missing.jpg").exists()
        assert "Abgebrochen" in result.stdout

    def test_apply_prompt_confirm_copies_preserving_structure(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        dest.mkdir()
        src_file = _write(src / "2022-03-04" / "missing.jpg", b"NEW_CONTENT")

        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(src), str(dest), "--apply"],
            input="j\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0
        assert src_file.exists()  # non-destructive
        assert (dest / "2022-03-04" / "missing.jpg").read_bytes() == b"NEW_CONTENT"

    def test_apply_yes_with_files_from_copies_only_subset(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        dest.mkdir()
        _write(src / "2022-01-01" / "keep.jpg", b"KEEP_ME")
        _write(src / "2022-01-02" / "skip.jpg", b"SKIP_ME")

        sel_file = tmp_path / "selected.txt"
        sel_file.write_text("2022-01-01/keep.jpg\n", encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                str(src),
                str(dest),
                "--apply",
                "--yes",
                "--files-from",
                str(sel_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert (dest / "2022-01-01" / "keep.jpg").exists()
        assert not (dest / "2022-01-02" / "skip.jpg").exists()

    def test_dry_run_and_json_outputs_and_version_and_overlap(self, tmp_path):
        src = tmp_path / "src"
        dest = tmp_path / "dest"
        json_out = tmp_path / "report.json"
        dest.mkdir()
        _write(src / "2022-08-01" / "only_new.png", b"PNGDATA")

        # --dry-run
        dry = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(src), str(dest), "--dry-run", "--json-out", str(json_out)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert dry.returncode == 0, dry.stderr
        assert not (dest / "2022-08-01" / "only_new.png").exists()
        data = json.loads(json_out.read_text(encoding="utf-8"))
        assert data["summary"]["new_count"] == 1
        assert data["new_files"][0]["rel_path"] == "2022-08-01/only_new.png"

        # --json stdout
        js = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(src), str(dest), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert js.returncode == 0
        parsed = json.loads(js.stdout)
        assert parsed["version"] == (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()

        # --version
        ver = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert ver.returncode == 0
        assert parsed["version"] in ver.stdout

        # Overlapping directories rejected
        nested = src / "nested"
        nested.mkdir()
        overlap = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(src), str(nested)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert overlap.returncode == 1
