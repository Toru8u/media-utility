"""Automated pytest suite for find-duplicates.py."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "find-duplicates.py"


def _load_find_duplicates():
    spec = importlib.util.spec_from_file_location("find_duplicates", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


find_duplicates = _load_find_duplicates()
DuplicateScanner = find_duplicates.DuplicateScanner


def _create_jpg_bytes(date_time_original: str, color=(120, 140, 160)) -> bytes:
    from io import BytesIO

    img = Image.new("RGB", (32, 32), color=color)
    exif = Image.Exif()
    sub_ifd = exif.get_ifd(0x8769)
    sub_ifd[36867] = date_time_original
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class TestDuplicateDetectionAndRecommendation:
    def test_prefers_copy_in_matching_exif_date_folder(self, tmp_path):
        data = _create_jpg_bytes("2022:07:14 15:22:10")
        _write(tmp_path / "Unsortiert" / "IMG_1 (1).jpg", data)
        _write(tmp_path / "2022-07-14" / "2022-07-14_15-22-10_IMG_1.jpg", data)

        report = DuplicateScanner(str(tmp_path)).scan()
        assert report.summary.total_files == 2
        assert report.summary.duplicate_groups == 1
        assert report.summary.removable_files == 1
        assert report.summary.reclaimable_bytes == len(data)

        group = report.groups[0]
        assert group.expected_date == "2022-07-14"
        assert group.recommended_keep_rel_path == "2022-07-14/2022-07-14_15-22-10_IMG_1.jpg"
        assert "2022-07-14" in group.recommendation_reason

        by_rel = {f.rel_path: f for f in group.files}
        assert by_rel["2022-07-14/2022-07-14_15-22-10_IMG_1.jpg"].recommended_keep is True
        assert by_rel["2022-07-14/2022-07-14_15-22-10_IMG_1.jpg"].in_expected_date_folder is True
        assert by_rel["Unsortiert/IMG_1 (1).jpg"].recommended_keep is False
        assert by_rel["Unsortiert/IMG_1 (1).jpg"].has_copy_suffix is True

    def test_same_date_folder_prefers_prefix_and_no_copy_suffix(self, tmp_path):
        data = _create_jpg_bytes("2023:05:10 09:00:00", color=(10, 80, 200))
        folder = tmp_path / "2023-05-10"
        _write(folder / "2023-05-10_09-00-00_IMG_5.jpg", data)
        _write(folder / "2023-05-10_09-00-00_IMG_5_001.jpg", data)
        _write(folder / "IMG_5.jpg", data)

        report = DuplicateScanner(str(tmp_path)).scan()
        assert report.summary.duplicate_groups == 1
        assert report.summary.removable_files == 2
        assert report.groups[0].recommended_keep_rel_path == (
            "2023-05-10/2023-05-10_09-00-00_IMG_5.jpg"
        )

    def test_handles_heic_mov_png_and_skips_quarantine_and_hidden(self, tmp_path):
        payload = b"BINARY_VIDEO_PAYLOAD_" * 50
        _write(tmp_path / "a" / "clip.MOV", payload)
        _write(tmp_path / "b" / "clip_copy.mov", payload)
        _write(tmp_path / "_Duplikate_Archiv" / "old.mov", payload)
        _write(tmp_path / "._clip.MOV", payload)
        _write(tmp_path / ".hidden_dir" / "clip.mov", payload)
        _write(tmp_path / "unique.heic", b"UNIQUE_HEIC_DATA")

        report = DuplicateScanner(str(tmp_path)).scan()
        assert report.summary.total_files == 3
        assert report.summary.duplicate_groups == 1
        assert report.summary.removable_files == 1


class TestSafetyAndRemovals:
    def test_hard_safety_guard_refuses_removing_all_copies(self, tmp_path):
        data = b"MUST_NEVER_DELETE_ALL" * 10
        f1 = _write(tmp_path / "a" / "photo.png", data)
        f2 = _write(tmp_path / "b" / "photo.png", data)

        sel_file = tmp_path / "remove_all.txt"
        sel_file.write_text("a/photo.png\nb/photo.png\n", encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                str(tmp_path),
                "--apply",
                "--yes",
                "--action",
                "delete",
                "--files-from",
                str(sel_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1
        assert "SICHERHEITSSTOPP" in result.stdout
        assert f1.exists() and f2.exists()

    def test_quarantine_mode_moves_only_non_kept_copy(self, tmp_path):
        data = _create_jpg_bytes("2022:07:14 15:22:10", color=(50, 120, 90))
        keep = _write(tmp_path / "2022-07-14" / "2022-07-14_15-22-10_IMG_2.jpg", data)
        dup = _write(tmp_path / "Unsortiert" / "IMG_2_copy.jpg", data)

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                str(tmp_path),
                "--apply",
                "--yes",
                "--action",
                "quarantine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert keep.exists()
        assert not dup.exists()
        assert (tmp_path / "_Duplikate_Archiv" / "Unsortiert" / "IMG_2_copy.jpg").exists()

    def test_trash_mode_moves_to_trash_on_same_device(self, tmp_path):
        root = tmp_path / "library"
        trash = tmp_path / "fake_trash"
        trash.mkdir()
        data = b"TRASH_TEST_DATA" * 10
        keep = _write(root / "2024-01-01" / "keep.png", data)
        dup = _write(root / "misc" / "dup.png", data)

        report = DuplicateScanner(str(root)).scan()
        to_remove = {f.rel_path for g in report.groups for f in g.files if not f.recommended_keep}
        safe, refused = find_duplicates.validate_removal_selection(report, to_remove)
        assert not refused

        removed, failed, fallbacks = find_duplicates.execute_removals(
            safe, root, action="trash", dry_run=False, trash_dir=trash
        )
        assert removed == 1 and failed == 0 and fallbacks == 0
        assert keep.exists()
        assert not dup.exists()
        assert len(list(trash.iterdir())) == 1

    def test_trash_mode_falls_back_to_quarantine_across_devices(self, tmp_path, monkeypatch):
        root = tmp_path / "nas_share"
        trash = tmp_path / "local_trash"
        trash.mkdir()
        data = b"NAS_DUPLICATE_DATA" * 10
        keep = _write(root / "2024-01-01" / "keep.png", data)
        dup = _write(root / "misc" / "dup.png", data)

        real_stat = os.stat

        class _StatProxy:
            def __init__(self, orig):
                self._orig = orig
                self.st_dev = orig.st_dev + 999

            def __getattr__(self, name):
                return getattr(self._orig, name)

        def fake_stat(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if str(path) == str(trash):
                return _StatProxy(st)
            return st

        monkeypatch.setattr(find_duplicates.os, "stat", fake_stat)

        report = DuplicateScanner(str(root)).scan()
        to_remove = {f.rel_path for g in report.groups for f in g.files if not f.recommended_keep}
        safe, _ = find_duplicates.validate_removal_selection(report, to_remove)

        removed, failed, fallbacks = find_duplicates.execute_removals(
            safe, root, action="trash", dry_run=False, trash_dir=trash
        )
        assert removed == 1 and failed == 0 and fallbacks == 1
        assert keep.exists()
        assert not dup.exists()
        assert (root / "_Duplikate_Archiv" / "misc" / "dup.png").exists()
        assert list(trash.iterdir()) == []

    def test_cli_prompt_decline_dry_run_json_and_version(self, tmp_path):
        data = _create_jpg_bytes("2024:03:01 12:00:00", color=(200, 90, 40))
        _write(tmp_path / "2024-03-01" / "2024-03-01_12-00-00_a.jpg", data)
        dup = _write(tmp_path / "extra" / "a.jpg", data)

        # Decline interactive prompt
        declined = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(tmp_path), "--apply", "--action", "quarantine"],
            input="n\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert declined.returncode == 0
        assert dup.exists()
        assert "Abgebrochen" in declined.stdout

        # Dry run
        dry = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(tmp_path), "--dry-run", "--action", "quarantine"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert dry.returncode == 0
        assert dup.exists()
        assert "[DRY RUN]" in dry.stdout

        # JSON output + --json-out
        json_out = tmp_path / "dups.json"
        js = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(tmp_path), "--json", "--json-out", str(json_out)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert js.returncode == 0
        parsed = json.loads(js.stdout)
        expected_version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        assert parsed["version"] == expected_version
        assert parsed["summary"]["duplicate_groups"] == 1
        assert json.loads(json_out.read_text(encoding="utf-8")) == parsed

        # --version
        ver = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert ver.returncode == 0
        assert expected_version in ver.stdout
