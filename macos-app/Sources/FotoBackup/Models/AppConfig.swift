import Foundation

struct ToolCheckItem: Identifiable {
    let id = UUID()
    let name: String
    let path: String
    let isAvailable: Bool
    let note: String?
}

@MainActor
final class AppConfig: ObservableObject {
    private enum Keys {
        static let scriptsDir = "fotoBackup.scriptsDir"
        static let sortSourceDir = "fotoBackup.sortSourceDir"
        static let sortDestDir = "fotoBackup.sortDestDir"
        static let sortSameAsSource = "fotoBackup.sortSameAsSource"
        static let sortCopyMode = "fotoBackup.sortCopyMode"
        static let sortYearFolders = "fotoBackup.sortYearFolders"
        static let backupSourceDir = "fotoBackup.backupSourceDir"
        static let nasDestDir = "fotoBackup.nasDestDir"
        static let hddDestDir = "fotoBackup.hddDestDir"
        static let nasEnabled = "fotoBackup.nasEnabled"
        static let hddEnabled = "fotoBackup.hddEnabled"
        static let compareSourceDir = "fotoBackup.compareSourceDir"
        static let compareDestDir = "fotoBackup.compareDestDir"
        static let compareTwoWay = "fotoBackup.compareTwoWay"
        static let compareUseCache = "fotoBackup.compareUseCache"
        static let duplicatesRootDir = "fotoBackup.duplicatesRootDir"
        static let playCompletionSound = "fotoBackup.playCompletionSound"
        static let completionSoundName = "fotoBackup.completionSoundName"
    }

    static let availableSounds = ["Glass", "Hero", "Ping", "Purr", "Submarine"]

    static let defaultNasDestDir = "/Volumes/photo"
    static let defaultHddDestDir = "/Volumes/BackupHDD/Fotos"

    static var appVersion: String {
        if Bundle.main.bundleURL.pathExtension == "app",
           let bundleVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String,
           !bundleVersion.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return bundleVersion.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let scriptsDir = detectDefaultScriptsDir()
        if !scriptsDir.isEmpty {
            let versionURL = URL(fileURLWithPath: scriptsDir).appendingPathComponent("VERSION")
            if let text = try? String(contentsOf: versionURL, encoding: .utf8) {
                let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    return trimmed
                }
            }
        }
        return "1.4.0"
    }

    static func detectDefaultScriptsDir() -> String {
        let fm = FileManager.default
        var candidate = Bundle.main.bundleURL.deletingLastPathComponent()
        for _ in 0..<4 {
            let scriptPath = candidate.appendingPathComponent("sort-media.py").path
            if fm.fileExists(atPath: scriptPath) {
                return candidate.path
            }
            let parent = candidate.deletingLastPathComponent()
            if parent.path == candidate.path { break }
            candidate = parent
        }
        let cwd = fm.currentDirectoryPath
        if fm.fileExists(atPath: "\(cwd)/sort-media.py") {
            return cwd
        }
        return ""
    }

    private let defaults: UserDefaults

    @Published var scriptsDir: String {
        didSet { defaults.set(scriptsDir, forKey: Keys.scriptsDir) }
    }
    @Published var sortSourceDir: String {
        didSet { defaults.set(sortSourceDir, forKey: Keys.sortSourceDir) }
    }
    @Published var sortDestDir: String {
        didSet { defaults.set(sortDestDir, forKey: Keys.sortDestDir) }
    }
    @Published var sortSameAsSource: Bool {
        didSet { defaults.set(sortSameAsSource, forKey: Keys.sortSameAsSource) }
    }
    @Published var sortCopyMode: Bool {
        didSet { defaults.set(sortCopyMode, forKey: Keys.sortCopyMode) }
    }
    @Published var sortYearFolders: Bool {
        didSet { defaults.set(sortYearFolders, forKey: Keys.sortYearFolders) }
    }
    @Published var backupSourceDir: String {
        didSet { defaults.set(backupSourceDir, forKey: Keys.backupSourceDir) }
    }
    @Published var nasDestDir: String {
        didSet { defaults.set(nasDestDir, forKey: Keys.nasDestDir) }
    }
    @Published var hddDestDir: String {
        didSet { defaults.set(hddDestDir, forKey: Keys.hddDestDir) }
    }
    @Published var nasEnabled: Bool {
        didSet { defaults.set(nasEnabled, forKey: Keys.nasEnabled) }
    }
    @Published var hddEnabled: Bool {
        didSet { defaults.set(hddEnabled, forKey: Keys.hddEnabled) }
    }
    @Published var compareSourceDir: String {
        didSet { defaults.set(compareSourceDir, forKey: Keys.compareSourceDir) }
    }
    @Published var compareDestDir: String {
        didSet { defaults.set(compareDestDir, forKey: Keys.compareDestDir) }
    }
    @Published var compareTwoWay: Bool {
        didSet { defaults.set(compareTwoWay, forKey: Keys.compareTwoWay) }
    }
    @Published var compareUseCache: Bool {
        didSet { defaults.set(compareUseCache, forKey: Keys.compareUseCache) }
    }
    @Published var duplicatesRootDir: String {
        didSet { defaults.set(duplicatesRootDir, forKey: Keys.duplicatesRootDir) }
    }
    @Published var playCompletionSound: Bool {
        didSet { defaults.set(playCompletionSound, forKey: Keys.playCompletionSound) }
    }
    @Published var completionSoundName: String {
        didSet { defaults.set(completionSoundName, forKey: Keys.completionSoundName) }
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let defaultSortDest = "\(home)/Pictures/Sortiert"

        self.scriptsDir = defaults.string(forKey: Keys.scriptsDir) ?? Self.detectDefaultScriptsDir()
        self.sortSourceDir = defaults.string(forKey: Keys.sortSourceDir) ?? ""
        self.sortDestDir = defaults.string(forKey: Keys.sortDestDir) ?? defaultSortDest
        self.sortSameAsSource = defaults.object(forKey: Keys.sortSameAsSource) as? Bool ?? false
        self.sortCopyMode = defaults.object(forKey: Keys.sortCopyMode) as? Bool ?? true
        self.sortYearFolders = defaults.object(forKey: Keys.sortYearFolders) as? Bool ?? false
        self.backupSourceDir = defaults.string(forKey: Keys.backupSourceDir) ?? defaultSortDest
        self.nasDestDir = defaults.string(forKey: Keys.nasDestDir) ?? Self.defaultNasDestDir
        self.hddDestDir = defaults.string(forKey: Keys.hddDestDir) ?? Self.defaultHddDestDir
        self.nasEnabled = defaults.object(forKey: Keys.nasEnabled) as? Bool ?? true
        self.hddEnabled = defaults.object(forKey: Keys.hddEnabled) as? Bool ?? true
        self.compareSourceDir = defaults.string(forKey: Keys.compareSourceDir) ?? defaultSortDest
        self.compareDestDir = defaults.string(forKey: Keys.compareDestDir) ?? Self.defaultNasDestDir
        self.compareTwoWay = defaults.object(forKey: Keys.compareTwoWay) as? Bool ?? true
        self.compareUseCache = defaults.object(forKey: Keys.compareUseCache) as? Bool ?? true
        self.duplicatesRootDir = defaults.string(forKey: Keys.duplicatesRootDir) ?? defaultSortDest
        self.playCompletionSound = defaults.object(forKey: Keys.playCompletionSound) as? Bool ?? true
        self.completionSoundName = defaults.string(forKey: Keys.completionSoundName) ?? "Glass"
    }

    var normalizedScriptsDir: String {
        scriptsDir.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "/+$", with: "", options: .regularExpression)
    }

    var sortScriptPath: String {
        "\(normalizedScriptsDir)/sort-media.py"
    }

    var syncScriptPath: String {
        "\(normalizedScriptsDir)/sync-backup.sh"
    }

    var compareScriptPath: String {
        "\(normalizedScriptsDir)/compare-media.py"
    }

    var duplicatesScriptPath: String {
        "\(normalizedScriptsDir)/find-duplicates.py"
    }

    var sortLogPath: String {
        "\(normalizedScriptsDir)/media_sorter.log"
    }

    var effectiveSortDestDir: String {
        sortSameAsSource ? sortSourceDir : sortDestDir
    }

    var resolvedPythonPath: String {
        let fm = FileManager.default
        let candidates = [
            "\(normalizedScriptsDir)/.venv/bin/python",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3"
        ]
        return candidates.first { fm.isExecutableFile(atPath: $0) } ?? "/usr/bin/python3"
    }

    static func findExecutable(named name: String, extraDirs: [String] = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]) -> String? {
        let fm = FileManager.default
        for dir in extraDirs {
            let candidate = "\(dir)/\(name)"
            if fm.isExecutableFile(atPath: candidate) {
                return candidate
            }
        }
        return nil
    }

    func toolStatus() -> [ToolCheckItem] {
        let fm = FileManager.default
        let venvPython = "\(normalizedScriptsDir)/.venv/bin/python"
        let hasVenv = fm.isExecutableFile(atPath: venvPython)
        let exiftoolPath = Self.findExecutable(named: "exiftool")
        let ffprobePath = Self.findExecutable(named: "ffprobe")
        let rsyncPath = Self.findExecutable(named: "rsync")

        let videoToolAvailable = exiftoolPath != nil || ffprobePath != nil
        let videoToolPath = exiftoolPath ?? ffprobePath ?? "nicht gefunden"
        let videoToolNote: String? = exiftoolPath != nil
            ? "exiftool (Video & HEIC)"
            : (ffprobePath != nil ? "ffprobe (nur Video; für HEIC: brew install exiftool)" : "brew install exiftool")

        return [
            ToolCheckItem(
                name: "sort-media.py",
                path: sortScriptPath,
                isAvailable: fm.fileExists(atPath: sortScriptPath),
                note: nil
            ),
            ToolCheckItem(
                name: "sync-backup.sh",
                path: syncScriptPath,
                isAvailable: fm.isExecutableFile(atPath: syncScriptPath),
                note: fm.fileExists(atPath: syncScriptPath) && !fm.isExecutableFile(atPath: syncScriptPath)
                    ? "nicht ausführbar (chmod +x)" : nil
            ),
            ToolCheckItem(
                name: "compare-media.py",
                path: compareScriptPath,
                isAvailable: fm.fileExists(atPath: compareScriptPath),
                note: nil
            ),
            ToolCheckItem(
                name: "find-duplicates.py",
                path: duplicatesScriptPath,
                isAvailable: fm.fileExists(atPath: duplicatesScriptPath),
                note: nil
            ),
            ToolCheckItem(
                name: "Python (.venv)",
                path: resolvedPythonPath,
                isAvailable: hasVenv || fm.isExecutableFile(atPath: resolvedPythonPath),
                note: hasVenv ? "Projekt-.venv aktiv" : "Fallback auf System-Python"
            ),
            ToolCheckItem(
                name: "Metadaten (Video & HEIC)",
                path: videoToolPath,
                isAvailable: videoToolAvailable,
                note: videoToolNote
            ),
            ToolCheckItem(
                name: "rsync",
                path: rsyncPath ?? "nicht gefunden",
                isAvailable: rsyncPath != nil,
                note: nil
            )
        ]
    }
}
