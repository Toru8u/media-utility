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

struct TaskProgress: Equatable, Codable {
    let phase: String
    let current: Int
    let total: Int
    let detail: String
    let bytesDone: Int64?
    let bytesTotal: Int64?
    let cacheHits: Int?

    enum CodingKeys: String, CodingKey {
        case phase
        case current
        case total
        case detail
        case bytesDone = "bytes_done"
        case bytesTotal = "bytes_total"
        case cacheHits = "cache_hits"
    }

    var fraction: Double? {
        if let bytesDone, let bytesTotal, bytesTotal > 0 {
            return min(max(Double(bytesDone) / Double(bytesTotal), 0.0), 1.0)
        }
        guard total > 0 else { return nil }
        return min(max(Double(current) / Double(total), 0.0), 1.0)
    }
}

enum LogParser {
    static let progressPrefix = "@@PROGRESS "

    static func parseProgressLine(_ line: String) -> TaskProgress? {
        guard line.hasPrefix(progressPrefix) else { return nil }
        let jsonString = String(line.dropFirst(progressPrefix.count))
        guard let data = jsonString.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(TaskProgress.self, from: data)
    }

    static func shouldIgnoreLine(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return true }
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
        if line.contains("Copied:") || line.contains("Moved:") || line.contains("Aligned on Backup:") || upper.contains(" - OK:") || line.hasPrefix("OK:") || line.contains("Duplicate skipped") {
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

    static func formatDuration(seconds: TimeInterval) -> String {
        let secs = max(1, Int(seconds.rounded()))
        if secs < 60 {
            return "~\(secs) Sek."
        }
        let mins = secs / 60
        let rem = secs % 60
        if mins < 60 {
            return rem > 0 ? "~\(mins) Min. \(rem) Sek." : "~\(mins) Min."
        }
        let hours = mins / 60
        let remMins = mins % 60
        return "~\(hours) Std. \(remMins) Min."
    }
}

@MainActor
final class ProcessRunner: ObservableObject {
    @Published var isRunning = false
    @Published var logs: [LogEntry] = []
    @Published var lastExitCode: Int32?
    @Published var sortSummary: SortSummary?
    @Published var lastWasDryRun = false
    @Published var wasCancelled = false
    @Published var progress: TaskProgress?
    @Published var etaText: String?

    private var process: Process?
    private var outputPipe: Pipe?
    private var lineBuffer = ""
    private var pendingSummary = SortSummary()
    private var sawSummaryLine = false
    private var lastPhase: String?
    private var phaseStartDate: Date?

    func run(
        executable: String,
        arguments: [String],
        workingDirectory: String,
        isDryRun: Bool,
        playSound: Bool = false,
        soundName: String = "Glass"
    ) {
        guard !isRunning else { return }

        logs.removeAll()
        lastExitCode = nil
        sortSummary = nil
        pendingSummary = SortSummary()
        sawSummaryLine = false
        lastWasDryRun = isDryRun
        wasCancelled = false
        progress = nil
        etaText = nil
        lastPhase = nil
        phaseStartDate = nil
        lineBuffer = ""

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = arguments
        proc.currentDirectoryURL = URL(fileURLWithPath: workingDirectory)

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
                self.progress = nil
                self.etaText = nil
                self.lastExitCode = exitStatus
                self.process = nil
                self.outputPipe = nil

                if !self.wasCancelled {
                    if playSound {
                        let chosen = exitStatus == 0 ? soundName : "Basso"
                        NSSound(named: NSSound.Name(chosen))?.play()
                    }
                    if !NSApp.isActive {
                        NSApp.requestUserAttention(.informationalRequest)
                    }
                }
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
        wasCancelled = true
        proc.terminate()
        appendLog(text: "Sauberer Abbruch angefordert (Cache wird gesichert) …", level: .warning)
    }

    func clearLogs() {
        logs.removeAll()
        lastExitCode = nil
        sortSummary = nil
        wasCancelled = false
        progress = nil
        etaText = nil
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
            if let prog = LogParser.parseProgressLine(line) {
                updateProgress(prog)
                continue
            }
            if LogParser.parseSortSummaryLine(line, into: &pendingSummary) {
                sawSummaryLine = true
            }
            appendLog(text: line, level: LogParser.classify(line))
        }
    }

    private func updateProgress(_ newProgress: TaskProgress) {
        let now = Date()
        if newProgress.phase != lastPhase {
            lastPhase = newProgress.phase
            phaseStartDate = now
            etaText = nil
        }

        progress = newProgress

        if let start = phaseStartDate,
           let fraction = newProgress.fraction,
           fraction > 0.01,
           fraction < 0.995,
           newProgress.current >= 3 {
            let elapsed = now.timeIntervalSince(start)
            if elapsed >= 1.5 {
                let remaining = elapsed * (1.0 - fraction) / fraction
                etaText = LogParser.formatDuration(seconds: remaining)
            }
        } else {
            etaText = nil
        }
    }

    private func appendLog(text: String, level: LogLevel) {
        logs.append(LogEntry(text: text, level: level))
    }
}
