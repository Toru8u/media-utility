import AppKit
import Foundation

enum LogLevel {
    case info
    case warning
    case error
    case success
    case dryRun
}

struct LogEntry: Identifiable, Equatable {
    let id = UUID()
    let text: String
    let level: LogLevel
}

struct SortSummary: Equatable {
    var processed: Int = 0
    var moved: Int = 0
    var copied: Int = 0
    var duplicates: Int = 0
    var skipped: Int = 0
    var failed: Int = 0
}

enum LogParser {
    static func shouldIgnoreLine(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return true }
        // Filter tqdm progress bar fragments (e.g. "Processing images:  50%|████| 5/10")
        if trimmed.contains("%|") && (trimmed.contains("file/s") || trimmed.contains("it/s")) {
            return true
        }
        return false
    }

    static func classify(_ line: String) -> LogLevel {
        let upper = line.uppercased()
        if upper.contains(" - ERROR - ") || upper.hasPrefix("ERROR:") || upper.contains("FAILED:") || upper.contains("SKIPPED:") {
            return .error
        }
        if upper.contains(" - WARNING - ") || upper.hasPrefix("WARNING:") {
            return .warning
        }
        if upper.contains("[DRY RUN]") || upper.contains("DRY-RUN OK") {
            return .dryRun
        }
        if line.contains("Copied:") || line.contains("Moved:") || upper.contains(" - OK:") || line.hasPrefix("OK:") || line.contains("Duplicate skipped") {
            return .success
        }
        return .info
    }

    static func parseSortSummaryLine(_ line: String, into summary: inout SortSummary) -> Bool {
        let patterns: [(String, WritableKeyPath<SortSummary, Int>)] = [
            ("Total processed:", \.processed),
            ("Moved:", \.moved),
            ("Copied:", \.copied),
            ("Duplicates skipped:", \.duplicates),
            ("Skipped:", \.skipped),
            ("Failed:", \.failed)
        ]

        for (label, keyPath) in patterns {
            if let range = line.range(of: label) {
                let tail = line[range.upperBound...].trimmingCharacters(in: .whitespacesAndNewlines)
                if let value = Int(tail) {
                    summary[keyPath: keyPath] = value
                    return true
                }
            }
        }
        return false
    }

    static func splitLines(from buffer: inout String, isEOF: Bool) -> [String] {
        var result: [String] = []
        // Normalize \r\n and standalone \r (tqdm uses \r)
        let normalized = buffer
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")

        var parts = normalized.components(separatedBy: "\n")
        if isEOF {
            buffer = ""
        } else {
            buffer = parts.removeLast()
        }

        for part in parts {
            let trimmed = part.trimmingCharacters(in: .whitespaces)
            if !shouldIgnoreLine(trimmed) {
                result.append(trimmed)
            }
        }
        return result
    }
}

@MainActor
final class ProcessRunner: ObservableObject {
    @Published var isRunning = false
    @Published var logs: [LogEntry] = []
    @Published var lastExitCode: Int32?
    @Published var sortSummary: SortSummary?
    @Published var lastWasDryRun = false

    private var process: Process?
    private var outputPipe: Pipe?
    private var lineBuffer = ""
    private var pendingSummary = SortSummary()
    private var sawSummaryLine = false

    func run(
        executable: String,
        arguments: [String],
        workingDirectory: String,
        isDryRun: Bool
    ) {
        guard !isRunning else { return }

        logs.removeAll()
        lastExitCode = nil
        sortSummary = nil
        pendingSummary = SortSummary()
        sawSummaryLine = false
        lastWasDryRun = isDryRun
        lineBuffer = ""

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = arguments
        proc.currentDirectoryURL = URL(fileURLWithPath: workingDirectory)

        // Ensure Homebrew tools (exiftool, ffprobe) are visible when launched from Finder
        var env = ProcessInfo.processInfo.environment
        let currentPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(currentPath)"
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        self.outputPipe = pipe
        self.process = proc

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let chunk = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) {
                Task { @MainActor [weak self] in
                    self?.consume(chunk: chunk, isEOF: false)
                }
            }
        }

        proc.terminationHandler = { [weak self] terminatedProc in
            let exitStatus = terminatedProc.terminationStatus
            let handle = pipe.fileHandleForReading
            handle.readabilityHandler = nil
            let remainingData = handle.readDataToEndOfFile()
            let remainingChunk = String(data: remainingData, encoding: .utf8)
                ?? String(data: remainingData, encoding: .isoLatin1)
                ?? ""

            Task { @MainActor [weak self] in
                guard let self else { return }
                self.consume(chunk: remainingChunk, isEOF: true)
                if self.sawSummaryLine {
                    self.sortSummary = self.pendingSummary
                }
                self.isRunning = false
                self.lastExitCode = exitStatus
                self.process = nil
                self.outputPipe = nil
            }
        }

        isRunning = true
        appendLog(
            text: "Starte: \(executable) \(arguments.joined(separator: " "))",
            level: .info
        )

        do {
            try proc.run()
        } catch {
            pipe.fileHandleForReading.readabilityHandler = nil
            isRunning = false
            lastExitCode = -1
            process = nil
            outputPipe = nil
            appendLog(text: "Fehler beim Starten: \(error.localizedDescription)", level: .error)
        }
    }

    func cancel() {
        guard let proc = process, proc.isRunning else { return }
        proc.terminate()
        appendLog(text: "Abbruch angefordert …", level: .warning)
    }

    func clearLogs() {
        logs.removeAll()
        lastExitCode = nil
        sortSummary = nil
    }

    func copyLogsToPasteboard() {
        let text = logs.map(\.text).joined(separator: "\n")
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private func consume(chunk: String, isEOF: Bool) {
        if !chunk.isEmpty {
            lineBuffer.append(chunk)
        }
        let lines = LogParser.splitLines(from: &lineBuffer, isEOF: isEOF)
        for line in lines {
            if LogParser.parseSortSummaryLine(line, into: &pendingSummary) {
                sawSummaryLine = true
            }
            appendLog(text: line, level: LogParser.classify(line))
        }
    }

    private func appendLog(text: String, level: LogLevel) {
        logs.append(LogEntry(text: text, level: level))
    }
}
