import AppKit
import Foundation

enum MountState: Equatable {
    case mountedReady
    case mountedMissingSubdir(volumeRoot: String)
    case notMounted(reason: String)
    case empty

    var isReady: Bool {
        if case .mountedReady = self { return true }
        return false
    }

    var shortLabel: String {
        switch self {
        case .mountedReady:
            return "Bereit"
        case .mountedMissingSubdir:
            return "Ordner fehlt"
        case .notMounted:
            return "Nicht gemountet"
        case .empty:
            return "Kein Pfad"
        }
    }

    var detailText: String {
        switch self {
        case .mountedReady:
            return "Volume ist gemountet und Zielordner existiert."
        case .mountedMissingSubdir(let root):
            return "Volume \(root) ist gemountet, aber der Unterordner fehlt."
        case .notMounted(let reason):
            return reason
        case .empty:
            return "Bitte einen Zielpfad angeben."
        }
    }
}

enum MountChecker {
    static func normalizePath(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let expanded = (trimmed as NSString).expandingTildeInPath
        if expanded == "/" { return "/" }
        return expanded.replacingOccurrences(of: "/+$", with: "", options: .regularExpression)
    }

    private static func deviceID(for path: String) -> UInt64? {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: path),
              let number = attrs[.systemNumber] as? NSNumber else {
            return nil
        }
        return number.uint64Value
    }

    private static func isDirectory(_ path: String) -> Bool {
        var isDir: ObjCBool = false
        return FileManager.default.fileExists(atPath: path, isDirectory: &isDir) && isDir.boolValue
    }

    static func check(path rawPath: String) -> MountState {
        let normalized = normalizePath(rawPath)
        guard !normalized.isEmpty else {
            return .empty
        }

        if normalized == "/Volumes" {
            return .notMounted(reason: "Bitte ein Volume unter /Volumes/<Name> angeben.")
        }

        if normalized.hasPrefix("/Volumes/") {
            let rest = String(normalized.dropFirst("/Volumes/".count))
            let components = rest.split(separator: "/", maxSplits: 1, omittingEmptySubsequences: true)
            guard let volName = components.first, !volName.isEmpty else {
                return .notMounted(reason: "Ungültiger Volume-Pfad.")
            }
            let volRoot = "/Volumes/\(volName)"

            guard isDirectory(volRoot) else {
                return .notMounted(reason: "Volume \(volRoot) existiert nicht.")
            }
            guard let volumesDev = deviceID(for: "/Volumes"),
                  let volDev = deviceID(for: volRoot) else {
                return .notMounted(reason: "Mount-Status für \(volRoot) konnte nicht geprüft werden.")
            }
            guard volDev != volumesDev else {
                return .notMounted(reason: "\(volRoot) ist nicht gemountet (lokaler Ordner auf Systemplatte).")
            }

            if isDirectory(normalized) {
                return .mountedReady
            } else {
                return .mountedMissingSubdir(volumeRoot: volRoot)
            }
        }

        // Paths outside /Volumes/
        guard isDirectory(normalized) else {
            return .notMounted(reason: "Ordner existiert nicht.")
        }
        guard let rootDev = deviceID(for: "/"),
              let destDev = deviceID(for: normalized) else {
            return .notMounted(reason: "Mount-Status konnte nicht geprüft werden.")
        }
        guard destDev != rootDev else {
            return .notMounted(reason: "Lokales Volume (nicht extern gemountet).")
        }
        return .mountedReady
    }
}

@MainActor
final class MountMonitor: ObservableObject {
    @Published var nasState: MountState = .empty
    @Published var hddState: MountState = .empty

    private var mountObserver: NSObjectProtocol?
    private var unmountObserver: NSObjectProtocol?
    private var lastNasPath: String = ""
    private var lastHddPath: String = ""

    init() {
        let center = NSWorkspace.shared.notificationCenter
        mountObserver = center.addObserver(
            forName: NSWorkspace.didMountNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.refresh(nasPath: self?.lastNasPath ?? "", hddPath: self?.lastHddPath ?? "")
            }
        }
        unmountObserver = center.addObserver(
            forName: NSWorkspace.didUnmountNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.refresh(nasPath: self?.lastNasPath ?? "", hddPath: self?.lastHddPath ?? "")
            }
        }
    }

    deinit {
        let center = NSWorkspace.shared.notificationCenter
        if let mountObserver { center.removeObserver(mountObserver) }
        if let unmountObserver { center.removeObserver(unmountObserver) }
    }

    func refresh(nasPath: String, hddPath: String) {
        lastNasPath = nasPath
        lastHddPath = hddPath
        nasState = MountChecker.check(path: nasPath)
        hddState = MountChecker.check(path: hddPath)
    }
}
