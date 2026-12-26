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
}
