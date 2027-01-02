import XCTest
@testable import FotoBackup

final class FotoBackupTests: XCTestCase {
    func testMountCheckerEmptyPath() {
        XCTAssertEqual(MountChecker.check(path: ""), .empty)
        XCTAssertEqual(MountChecker.check(path: "   "), .empty)
    }

    func testMountCheckerNonExistentVolume() {
        let state = MountChecker.check(path: "/Volumes/NonExistentTestVolumeXYZ123")
        if case .notMounted = state {
            XCTAssertFalse(state.isReady)
        } else {
            XCTFail("Expected .notMounted, got \(state)")
        }
    }

    func testMountCheckerLocalPathOnRootIsRejected() {
        let state = MountChecker.check(path: "/tmp")
        if case .notMounted(let reason) = state {
            XCTAssertTrue(reason.contains("Lokales Volume"), "Unexpected reason: \(reason)")
        } else {
            XCTFail("Expected .notMounted for /tmp on root volume, got \(state)")
        }
    }

    func testMountCheckerTrailingSlashNormalized() {
        XCTAssertEqual(MountChecker.normalizePath("/Volumes/photo///"), "/Volumes/photo")
        XCTAssertEqual(MountChecker.normalizePath("/"), "/")
    }

    func testLogParserFiltersTqdmAndSplitsCarriageReturns() {
        var buffer = "Processing images:  50%|████      | 5/10 [00:01<00:01, 5.0file/s]\r2026-12-20 - INFO - Copied: a.jpg -> 2024-01-01/a.jpg\r\n"
        let lines = LogParser.splitLines(from: &buffer, isEOF: false)
        XCTAssertEqual(lines, ["2026-12-20 - INFO - Copied: a.jpg -> 2024-01-01/a.jpg"])
        XCTAssertEqual(buffer, "")
    }

    func testLogParserExtractsSortSummary() {
        var summary = SortSummary()
        let lines = [
            "2026-12-20 20:07:35,691 - INFO -   Total processed: 5",
            "2026-12-20 20:07:35,691 - INFO -   Moved: 0",
            "2026-12-20 20:07:35,691 - INFO -   Copied: 5",
            "2026-12-20 20:07:35,691 - INFO -   Duplicates skipped: 1",
            "2026-12-20 20:07:35,691 - INFO -   Skipped: 2",
            "2026-12-20 20:07:35,691 - INFO -   Failed: 3"
        ]
        for line in lines {
            XCTAssertTrue(LogParser.parseSortSummaryLine(line, into: &summary))
        }
        XCTAssertEqual(
            summary,
            SortSummary(processed: 5, moved: 0, copied: 5, duplicates: 1, skipped: 2, failed: 3)
        )
    }

    func testLogParserClassifiesLevels() {
        XCTAssertEqual(LogParser.classify("2026-12-20 - ERROR - Something broke"), .error)
        XCTAssertEqual(LogParser.classify("SKIPPED: Synology NAS is not mounted."), .error)
        XCTAssertEqual(LogParser.classify("2026-12-20 - WARNING - No EXIF data"), .warning)
        XCTAssertEqual(LogParser.classify("2026-12-20 - INFO - [DRY RUN] Would copy: a.jpg"), .dryRun)
        XCTAssertEqual(LogParser.classify("2026-12-20 - INFO - DRY-RUN OK: Synology NAS"), .dryRun)
        XCTAssertEqual(LogParser.classify("2026-12-20 - INFO - Copied: a.jpg -> 2024-01-01/a.jpg"), .success)
        XCTAssertEqual(LogParser.classify("2026-12-20 - INFO - Starting"), .info)
    }

    @MainActor
    func testAppVersionIsValidSemVer() {
        let version = AppConfig.appVersion
        XCTAssertNotNil(
            version.range(of: #"^\d+\.\d+\.\d+$"#, options: .regularExpression),
            "Expected semantic version X.Y.Z, got '\(version)'"
        )
    }

    func testCompareReportJSONDecoding() throws {
        let json = """
        {
          "version": "1.2.0",
          "src_dir": "/tmp/src",
          "dest_dir": "/tmp/dest",
          "summary": {
            "source_total": 3,
            "already_present": 1,
            "new_count": 1,
            "source_duplicates": 1,
            "new_total_bytes": 4096
          },
          "new_files": [
            {
              "rel_path": "2022-07-14/IMG_4812.heic",
              "abs_path": "/tmp/src/2022-07-14/IMG_4812.heic",
              "proposed_rel_path": "2022-07-14/IMG_4812_001.heic",
              "size_bytes": 4096,
              "name_collision": true
            }
          ],
          "already_present_files": [
            {
              "rel_path": "2022-05-01/IMG_0001.jpg",
              "matched_dest_rel_path": "archiv/IMG_0001_old.jpg",
              "size_bytes": 2048
            }
          ],
          "source_duplicate_files": [
            {
              "rel_path": "dup/IMG_4812.heic",
              "duplicate_of_rel_path": "2022-07-14/IMG_4812.heic",
              "size_bytes": 4096
            }
          ]
        }
        """.data(using: .utf8)!

        let report = try JSONDecoder().decode(CompareReport.self, from: json)
        XCTAssertEqual(report.version, "1.2.0")
        XCTAssertEqual(report.summary.newCount, 1)
        XCTAssertEqual(report.summary.alreadyPresent, 1)
        XCTAssertEqual(report.summary.sourceDuplicates, 1)
        XCTAssertEqual(report.newFiles.first?.nameCollision, true)
        XCTAssertEqual(report.newFiles.first?.proposedRelPath, "2022-07-14/IMG_4812_001.heic")
        XCTAssertEqual(report.alreadyPresentFiles.first?.matchedDestRelPath, "archiv/IMG_0001_old.jpg")
        XCTAssertEqual(report.sourceDuplicateFiles.first?.duplicateOfRelPath, "2022-07-14/IMG_4812.heic")
    }

    func testDuplicateReportJSONDecoding() throws {
        let json = """
        {
          "version": "1.3.0",
          "root_dir": "/tmp/archive",
          "summary": {
            "total_files": 4,
            "duplicate_groups": 1,
            "removable_files": 1,
            "reclaimable_bytes": 2048
          },
          "groups": [
            {
              "group_id": 1,
              "sha256": "abc123",
              "size_bytes": 2048,
              "expected_date": "2022-07-14",
              "recommended_keep_rel_path": "2022-07-14/2022-07-14_15-22-10_IMG_1.jpg",
              "recommendation_reason": "Passender Ordner 2022-07-14 + Zeitstempel-Präfix",
              "files": [
                {
                  "rel_path": "2022-07-14/2022-07-14_15-22-10_IMG_1.jpg",
                  "abs_path": "/tmp/archive/2022-07-14/2022-07-14_15-22-10_IMG_1.jpg",
                  "size_bytes": 2048,
                  "in_expected_date_folder": true,
                  "has_timestamp_prefix": true,
                  "has_copy_suffix": false,
                  "recommended_keep": true
                },
                {
                  "rel_path": "Unsortiert/IMG_1 (1).jpg",
                  "abs_path": "/tmp/archive/Unsortiert/IMG_1 (1).jpg",
                  "size_bytes": 2048,
                  "in_expected_date_folder": false,
                  "has_timestamp_prefix": false,
                  "has_copy_suffix": true,
                  "recommended_keep": false
                }
              ]
            }
          ]
        }
        """.data(using: .utf8)!

        let report = try JSONDecoder().decode(DuplicateReport.self, from: json)
        XCTAssertEqual(report.version, "1.3.0")
        XCTAssertEqual(report.summary.duplicateGroups, 1)
        XCTAssertEqual(report.summary.reclaimableBytes, 2048)
        XCTAssertEqual(report.groups.first?.expectedDate, "2022-07-14")
        XCTAssertEqual(report.groups.first?.files.count, 2)
        XCTAssertEqual(report.groups.first?.files.first?.recommendedKeep, true)
        XCTAssertEqual(report.groups.first?.files.last?.hasCopySuffix, true)
    }

    func testTwoWayCompareReportJSONDecoding() throws {
        let json = """
        {
          "version": "1.4.0",
          "mode": "two_way",
          "src_dir": "/tmp/ssd",
          "dest_dir": "/tmp/nas",
          "summary": {
            "source_total": 4,
            "already_present": 1,
            "new_count": 1,
            "source_duplicates": 0,
            "new_total_bytes": 1024,
            "identical_same_path": 1,
            "relocated_count": 1,
            "only_in_backup_count": 1,
            "only_in_backup_bytes": 2048,
            "cache_hits": 6,
            "cache_misses": 2
          },
          "new_files": [
            {
              "rel_path": "2022-08-01/new.mov",
              "abs_path": "/tmp/ssd/2022-08-01/new.mov",
              "proposed_rel_path": "2022-08-01/new.mov",
              "size_bytes": 1024,
              "name_collision": false
            }
          ],
          "already_present_files": [],
          "source_duplicate_files": [],
          "relocated_files": [
            {
              "master_rel_path": "2022-07-14/moved.heic",
              "backup_rel_path": "alt/moved.heic",
              "backup_abs_path": "/tmp/nas/alt/moved.heic",
              "target_backup_rel_path": "2022-07-14/moved.heic",
              "size_bytes": 512,
              "target_occupied": false
            }
          ],
          "only_in_backup_files": [
            {
              "rel_path": "2022-09-01/old.jpg",
              "abs_path": "/tmp/nas/2022-09-01/old.jpg",
              "proposed_rel_path": "2022-09-01/old.jpg",
              "size_bytes": 2048,
              "name_collision": false
            }
          ]
        }
        """.data(using: .utf8)!

        let report = try JSONDecoder().decode(CompareReport.self, from: json)
        XCTAssertEqual(report.mode, "two_way")
        XCTAssertEqual(report.summary.identicalSamePath, 1)
        XCTAssertEqual(report.summary.relocatedCount, 1)
        XCTAssertEqual(report.summary.onlyInBackupCount, 1)
        XCTAssertEqual(report.summary.cacheHits, 6)
        XCTAssertEqual(report.summary.cacheMisses, 2)
        XCTAssertEqual(report.relocatedFiles.first?.backupRelPath, "alt/moved.heic")
        XCTAssertEqual(report.onlyInBackupFiles.first?.relPath, "2022-09-01/old.jpg")
    }

    func testLogParserParsesProgressLine() {
        let line = #"@@PROGRESS {"phase":"Pass 1/2: Vergleiche gleiche Pfade","current":42,"total":100,"detail":"2022-07-14/IMG_1.heic","cache_hits":30,"bytes_done":1024,"bytes_total":4096}"#
        let progress = LogParser.parseProgressLine(line)
        XCTAssertNotNil(progress)
        XCTAssertEqual(progress?.phase, "Pass 1/2: Vergleiche gleiche Pfade")
        XCTAssertEqual(progress?.current, 42)
        XCTAssertEqual(progress?.total, 100)
        XCTAssertEqual(progress?.cacheHits, 30)
        XCTAssertEqual(progress?.bytesDone, 1024)
        XCTAssertEqual(progress?.bytesTotal, 4096)
        XCTAssertEqual(progress?.fraction, 0.25)

        XCTAssertNil(LogParser.parseProgressLine("2027-01-02 - INFO - Normal log line"))
    }
}
