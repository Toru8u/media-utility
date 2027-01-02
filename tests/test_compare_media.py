"""Automated pytest suite for compare-media.py."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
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


class TestTwoWayAndHashCache:
    def test_hash_cache_hits_and_invalidates_on_change(self, tmp_path):
        from hash_cache import HashCache

        cache_file = tmp_path / "cache.sqlite"
        target = _write(tmp_path / "a.jpg", b"HELLO_CACHE_" * 20)
        st = target.stat()

        with HashCache(cache_path=cache_file, enabled=True) as cache:
            assert cache.get_full(target, st.st_size, st.st_mtime_ns) is None
            assert cache.misses == 1
            cache.set_full(target, st.st_size, st.st_mtime_ns, "deadbeef")

        # Re-open persisted cache
        with HashCache(cache_path=cache_file, enabled=True) as cache2:
            assert cache2.get_full(target, st.st_size, st.st_mtime_ns) == "deadbeef"
            assert cache2.hits == 1
            # Changed mtime invalidates entry
            assert cache2.get_full(target, st.st_size, st.st_mtime_ns + 1) is None
            assert cache2.misses == 1

    def test_two_way_detects_identical_relocated_master_only_and_backup_only(self, tmp_path):
        from hash_cache import HashCache

        master = tmp_path / "ssd"
        backup = tmp_path / "nas"
        cache_file = tmp_path / "cache.sqlite"

        # 1. Identical same path
        _write(master / "2022-01-01" / "same.jpg", b"SAME_PATH_DATA" * 10)
        _write(backup / "2022-01-01" / "same.jpg", b"SAME_PATH_DATA" * 10)

        # 2. Relocated / renamed on Master relative to Backup
        _write(master / "2022-07-14" / "2022-07-14_15-00-00_moved.heic", b"MOVED_FILE_BYTES" * 10)
        _write(backup / "alt_unsortiert" / "moved.heic", b"MOVED_FILE_BYTES" * 10)

        # 3. Only on Master
        _write(master / "2022-08-01" / "only_master.mov", b"MASTER_ONLY_DATA")

        # 4. Only on Backup
        _write(backup / "2022-09-01" / "only_backup.jpg", b"BACKUP_ONLY_DATA_LONGER")

        with HashCache(cache_path=cache_file, enabled=True) as cache:
            report = MediaComparator(str(master), str(backup), cache=cache).compare_two_way()

        assert report.mode == "two_way"
        assert report.summary.identical_same_path == 1
        assert report.summary.relocated_count == 1
        assert report.summary.new_count == 1
        assert report.summary.only_in_backup_count == 1
        assert report.relocated_files[0].backup_rel_path == "alt_unsortiert/moved.heic"
        assert report.relocated_files[0].target_backup_rel_path == "2022-07-14/2022-07-14_15-00-00_moved.heic"
        assert report.new_files[0].rel_path == "2022-08-01/only_master.mov"
        assert report.only_in_backup_files[0].rel_path == "2022-09-01/only_backup.jpg"

        # Align structure + push + pull
        with HashCache(cache_path=cache_file, enabled=True) as cache2:
            r_ok, r_fail = compare_media.relocate_backup_files(
                report.relocated_files, backup, dry_run=False, cache=cache2
            )
            assert r_ok == 1 and r_fail == 0
        # Empty old folder removed on Backup
        assert not (backup / "alt_unsortiert").exists()
        assert (backup / "2022-07-14" / "2022-07-14_15-00-00_moved.heic").exists()

        c_ok, c_fail = compare_media.copy_selected_files(report.new_files, backup, dry_run=False)
        assert c_ok == 1 and c_fail == 0
        assert (backup / "2022-08-01" / "only_master.mov").exists()

        pull_items = [
            compare_media.CompareNewFile(
                rel_path=i.rel_path,
                abs_path=i.abs_path,
                proposed_rel_path=i.proposed_rel_path,
                size_bytes=i.size_bytes,
                name_collision=i.name_collision,
            )
            for i in report.only_in_backup_files
        ]
        p_ok, p_fail = compare_media.copy_selected_files(pull_items, master, dry_run=False)
        assert p_ok == 1 and p_fail == 0
        assert (master / "2022-09-01" / "only_backup.jpg").exists()

        # Second scan should be 100% in sync AND hit the HashCache!
        with HashCache(cache_path=cache_file, enabled=True) as cache3:
            after = MediaComparator(str(master), str(backup), cache=cache3).compare_two_way()
        assert after.summary.identical_same_path == 4
        assert after.summary.relocated_count == 0
        assert after.summary.new_count == 0
        assert after.summary.only_in_backup_count == 0
        assert after.summary.cache_hits > 0

    def test_two_way_relocation_swap_safe_two_phase(self, tmp_path):
        master = tmp_path / "ssd"
        backup = tmp_path / "nas"
        _write(master / "a.jpg", b"CONTENT_A" * 20)
        _write(master / "b.jpg", b"CONTENT_B" * 20)
        # Swapped on Backup!
        _write(backup / "b.jpg", b"CONTENT_A" * 20)
        _write(backup / "a.jpg", b"CONTENT_B" * 20)

        report = MediaComparator(str(master), str(backup)).compare_two_way()
        assert report.summary.relocated_count == 2
        ok, fail = compare_media.relocate_backup_files(report.relocated_files, backup, dry_run=False)
        assert ok == 2 and fail == 0
        assert (backup / "a.jpg").read_bytes() == b"CONTENT_A" * 20
        assert (backup / "b.jpg").read_bytes() == b"CONTENT_B" * 20

    def test_progress_flag_emits_structured_json_lines(self, tmp_path):
        master = tmp_path / "ssd"
        backup = tmp_path / "nas"
        backup.mkdir()
        _write(master / "2022-01-01" / "one.jpg", b"ONE_FILE_DATA")

        with_prog = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(master), str(backup), "--two-way", "--no-cache", "--progress"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert with_prog.returncode == 0
        prog_lines = [line for line in with_prog.stdout.splitlines() if line.startswith("@@PROGRESS ")]
        assert len(prog_lines) >= 2
        payload = json.loads(prog_lines[-1][len("@@PROGRESS "):])
        assert "phase" in payload and "current" in payload and "total" in payload

        without_prog = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(master), str(backup), "--two-way", "--no-cache"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert "@@PROGRESS " not in without_prog.stdout

    def test_atomic_copy_cleans_temp_file_on_stop_request(self, tmp_path):
        from progress_reporter import StopRequested, StopToken, atomic_copy2

        src = _write(tmp_path / "src.bin", b"X" * (2 * 1024 * 1024))
        dst = tmp_path / "dest_dir" / "target.bin"
        token = StopToken()

        def stop_after_first_chunk(_n):
            token.request()

        with pytest.raises(StopRequested):
            atomic_copy2(src, dst, stop_token=token, chunk_size=512 * 1024, on_bytes=stop_after_first_chunk)

        assert not dst.exists()
        assert list((tmp_path / "dest_dir").iterdir()) == []

    def test_stop_token_flushes_hash_cache(self, tmp_path):
        from hash_cache import HashCache
        from progress_reporter import StopRequested, StopToken

        master = tmp_path / "ssd"
        backup = tmp_path / "nas"
        cache_file = tmp_path / "cache.sqlite"
        _write(master / "a.jpg", b"AAAA" * 100)
        _write(backup / "a.jpg", b"AAAA" * 100)
        _write(master / "b.jpg", b"BBBB" * 100)
        _write(backup / "b.jpg", b"BBBB" * 100)
        _write(master / "c.jpg", b"CCCC" * 100)
        _write(backup / "c.jpg", b"CCCC" * 100)

        token = StopToken()

        class _StoppingProgress:
            def __init__(self):
                self.seen = 0

            def emit(self, **kwargs):
                if kwargs.get("phase") == "Pass 1/2: Vergleiche gleiche Pfade":
                    self.seen += 1
                    if self.seen == 2:
                        token.request()

        cache = HashCache(cache_path=cache_file, enabled=True)
        try:
            with pytest.raises(StopRequested):
                MediaComparator(
                    str(master), str(backup), cache=cache, progress=_StoppingProgress(), stop_token=token
                ).compare_two_way()
        finally:
            cache.close()

        # Re-open cache and confirm the first file's hash was persisted even though run stopped early
        st_a = (master / "a.jpg").stat()
        with HashCache(cache_path=cache_file, enabled=True) as reopened:
            assert reopened.get_full(master / "a.jpg", st_a.st_size, st_a.st_mtime_ns) is not None
