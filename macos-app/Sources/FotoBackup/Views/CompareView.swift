import AppKit
import SwiftUI

private enum CompareAction {
    case scan
    case dryRunApply
    case apply
}

struct CompareView: View {
    @ObservedObject var config: AppConfig
    @ObservedObject var runner: ProcessRunner

    @State private var report: CompareReport?
    @State private var selectedRelocations: Set<String> = []
    @State private var selectedMasterToBackup: Set<String> = []
    @State private var selectedBackupToMaster: Set<String> = []
    @State private var lastAction: CompareAction?
    @State private var lastReportURL: URL?
    @State private var tempSelectionURLs: [URL] = []
    @State private var showConfirmAlert = false
    @State private var showLogConsole = false

    private var sourceExists: Bool { isExistingDirectory(config.compareSourceDir) }
    private var destExists: Bool { isExistingDirectory(config.compareDestDir) }
    private var scriptExists: Bool { FileManager.default.fileExists(atPath: config.compareScriptPath) }

    private var validationMessage: String? {
        if !scriptExists {
            return "compare-media.py nicht gefunden unter \(config.compareScriptPath). Bitte Skript-Ordner in den Einstellungen prüfen."
        }
        if config.compareSourceDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte einen Master-/Quellordner auswählen oder per Drag & Drop ablegen."
        }
        if !sourceExists {
            return "Master-/Quellordner existiert nicht."
        }
        if config.compareDestDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte einen Backup-/Zielordner auswählen."
        }
        if !destExists {
            return "Backup-/Zielordner existiert nicht (oder Volume ist nicht gemountet)."
        }
        return nil
    }

    private var canScan: Bool { validationMessage == nil && !runner.isRunning }

    private var totalSelectedOps: Int {
        selectedRelocations.count + selectedMasterToBackup.count + selectedBackupToMaster.count
    }

    private var selectedPushBytes: Int64 {
        guard let report else { return 0 }
        return report.newFiles.filter { selectedMasterToBackup.contains($0.relPath) }.reduce(0) { $0 + $1.sizeBytes }
    }

    private var selectedPullBytes: Int64 {
        guard let report else { return 0 }
        return report.onlyInBackupFiles.filter { selectedBackupToMaster.contains($0.relPath) }.reduce(0) { $0 + $1.sizeBytes }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Folder & Mode selection
            GroupBox {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 12) {
                        Picker("Modus:", selection: $config.compareTwoWay) {
                            Text("2-Wege (Master SSD ↔ Backup NAS)").tag(true)
                            Text("1-Weg (Quelle → Ziel)").tag(false)
                        }
                        .pickerStyle(.segmented)
                        .frame(maxWidth: 420)
                        .disabled(runner.isRunning)

                        Spacer()

                        Toggle("Hash-Cache (SQLite)", isOn: $config.compareUseCache)
                            .toggleStyle(.checkbox)
                            .font(.caption)
                            .disabled(runner.isRunning)
                    }
                    .padding(.horizontal, 8)
                    .padding(.bottom, 2)

                    FolderPickerRow(
                        title: config.compareTwoWay
                            ? "Master (z. B. SSD — führende Ordnerstruktur)"
                            : "Quelle (zu prüfende Dateien)",
                        path: $config.compareSourceDir,
                        isDisabled: runner.isRunning
                    )
                    HStack {
                        Spacer()
                        Button {
                            config.compareSourceDir = config.effectiveSortDestDir
                        } label: {
                            Label("Zielordner aus Schritt 1 übernehmen", systemImage: "arrow.uturn.backward")
                        }
                        .controlSize(.small)
                        .disabled(runner.isRunning || config.effectiveSortDestDir.isEmpty)
                    }
                    .padding(.horizontal, 8)

                    FolderPickerRow(
                        title: config.compareTwoWay
                            ? "Backup (z. B. NAS — wird an Master angeglichen)"
                            : "Ziel / Archiv (Bestand)",
                        path: $config.compareDestDir,
                        isDisabled: runner.isRunning
                    )
                }
                .padding(.vertical, 4)
            } label: {
                Label("Ordner vergleichen (Inhalt / SHA-256)", systemImage: "rectangle.on.rectangle.angled")
                    .font(.headline)
            }

            if let message = validationMessage {
                HStack(spacing: 6) {
                    Image(systemName: "info.circle")
                        .foregroundStyle(.orange)
                    Text(message)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            // Scan bar
            HStack(spacing: 10) {
                Button {
                    startScan()
                } label: {
                    Label(config.compareTwoWay ? "2-Wege vergleichen" : "Vergleichen", systemImage: "magnifyingglass")
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canScan)

                if runner.isRunning {
                    Button(role: .destructive) {
                        runner.cancel()
                    } label: {
                        Label("Abbrechen", systemImage: "stop.fill")
                    }
                }

                Spacer()

                if let report, report.summary.cacheHits > 0 || report.summary.cacheMisses > 0 {
                    Text("Cache: \(report.summary.cacheHits) Treffer · \(report.summary.cacheMisses) neu")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(Color.secondary.opacity(0.12)))
                }

                Toggle("Protokoll zeigen", isOn: $showLogConsole)
                    .toggleStyle(.checkbox)
                    .font(.caption)
            }

            if runner.isRunning {
                TaskProgressBarView(
                    runner: runner,
                    fallbackPhase: lastAction == .scan ? "Vergleiche Inhalte …" : "Synchronisiere …"
                )
            }

            if let report {
                // Summary cards
                if report.mode == "two_way" {
                    HStack(spacing: 10) {
                        SummaryCard(
                            title: "Identisch",
                            value: report.summary.identicalSamePath,
                            color: .green,
                            systemImage: "checkmark.seal.fill"
                        )
                        SummaryCard(
                            title: "Struktur/Umbenannt",
                            value: report.summary.relocatedCount,
                            color: report.summary.relocatedCount > 0 ? .purple : .secondary,
                            systemImage: "arrow.triangle.swap"
                        )
                        SummaryCard(
                            title: "Nur Master (\(ByteFormatting.string(from: report.summary.newTotalBytes)))",
                            value: report.summary.newCount,
                            color: report.summary.newCount > 0 ? .blue : .secondary,
                            systemImage: "arrow.right.circle.fill"
                        )
                        SummaryCard(
                            title: "Nur Backup (\(ByteFormatting.string(from: report.summary.onlyInBackupBytes)))",
                            value: report.summary.onlyInBackupCount,
                            color: report.summary.onlyInBackupCount > 0 ? .orange : .secondary,
                            systemImage: "arrow.left.circle.fill"
                        )
                    }
                } else {
                    HStack(spacing: 10) {
                        SummaryCard(
                            title: "Geprüft",
                            value: report.summary.sourceTotal,
                            color: .primary,
                            systemImage: "doc.text.magnifyingglass"
                        )
                        SummaryCard(
                            title: "Bereits vorhanden",
                            value: report.summary.alreadyPresent,
                            color: .green,
                            systemImage: "checkmark.seal.fill"
                        )
                        SummaryCard(
                            title: "Neu (\(ByteFormatting.string(from: report.summary.newTotalBytes)))",
                            value: report.summary.newCount,
                            color: report.summary.newCount > 0 ? .blue : .secondary,
                            systemImage: "plus.circle.fill"
                        )
                        SummaryCard(
                            title: "Ausgewählt",
                            value: selectedMasterToBackup.count,
                            color: selectedMasterToBackup.isEmpty ? .secondary : .accentColor,
                            systemImage: "checklist"
                        )
                    }
                }

                // Differences lists
                let nothingToDo = report.relocatedFiles.isEmpty && report.newFiles.isEmpty && report.onlyInBackupFiles.isEmpty
                if nothingToDo {
                    GroupBox {
                        VStack(spacing: 6) {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.title)
                                .foregroundStyle(.green)
                            Text("Alles synchron — beide Verzeichnisse haben denselben Stand und dieselbe Struktur.")
                                .font(.subheadline)
                        }
                        .frame(maxWidth: .infinity, minHeight: 130)
                    }
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) {
                            if !report.relocatedFiles.isEmpty {
                                relocationsSection(report.relocatedFiles)
                            }
                            if !report.newFiles.isEmpty {
                                masterToBackupSection(report.newFiles, isTwoWay: report.mode == "two_way")
                            }
                            if !report.onlyInBackupFiles.isEmpty {
                                backupToMasterSection(report.onlyInBackupFiles)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)

                    // Apply bar
                    HStack(spacing: 10) {
                        Button {
                            startApply(dryRun: true)
                        } label: {
                            Label("Testlauf (Dry-Run)", systemImage: "eye")
                        }
                        .disabled(totalSelectedOps == 0 || runner.isRunning)

                        Button {
                            showConfirmAlert = true
                        } label: {
                            Label(
                                "Abgleich ausführen (\(totalSelectedOps)) …",
                                systemImage: "arrow.triangle.2.circlepath"
                            )
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(totalSelectedOps == 0 || runner.isRunning)

                        Spacer()

                        Text("Keine Löschungen · kein Überschreiben")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
            } else if !showLogConsole {
                VStack(spacing: 6) {
                    Image(systemName: "rectangle.on.rectangle.angled")
                        .font(.largeTitle)
                        .foregroundStyle(.tertiary)
                    Text("Wähle Master (SSD) und Backup (NAS) und klicke auf „2-Wege vergleichen“.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Text("Erkennt Umbenennungen/Verschiebungen per SHA-256 + Hash-Cache. Es wird nichts geändert, bevor du bestätigst.")
                        .font(.caption)
                        .foregroundStyle(.tertiary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            if showLogConsole || report == nil && !runner.logs.isEmpty {
                LogConsoleView(
                    runner: runner,
                    emptyMessage: "Noch keine Ausgabe."
                )
                .frame(minHeight: report == nil ? 170 : 110, maxHeight: report == nil ? .infinity : 150)
            }
        }
        .padding(18)
        .onChange(of: runner.isRunning) { _, isRunning in
            guard !isRunning else { return }
            handleProcessFinished()
        }
        .alert("Abgleich ausführen?", isPresented: $showConfirmAlert) {
            Button("Abbrechen", role: .cancel) {}
            Button("Jetzt ausführen") {
                startApply(dryRun: false)
            }
        } message: {
            Text(confirmMessageText)
        }
    }

    private var confirmMessageText: String {
        var lines: [String] = []
        if !selectedRelocations.isEmpty {
            lines.append("• \(selectedRelocations.count) Datei(en) auf Backup umbenennen/verschieben (an Master-Struktur angleichen)")
        }
        if !selectedMasterToBackup.isEmpty {
            lines.append("• \(selectedMasterToBackup.count) Datei(en) (\(ByteFormatting.string(from: selectedPushBytes))) Master → Backup kopieren")
        }
        if !selectedBackupToMaster.isEmpty {
            lines.append("• \(selectedBackupToMaster.count) Datei(en) (\(ByteFormatting.string(from: selectedPullBytes))) Backup → Master kopieren")
        }
        lines.append("\nEs werden keine Dateien gelöscht oder überschrieben.")
        return lines.joined(separator: "\n")
    }

    @ViewBuilder
    private func relocationsSection(_ items: [CompareRelocatedFile]) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 4) {
                sectionHeader(
                    selectedCount: selectedRelocations.count,
                    onSelectAll: { selectedRelocations = Set(items.map(\.masterRelPath)) },
                    onSelectNone: { selectedRelocations.removeAll() }
                )
                ForEach(items) { item in
                    let binding = Binding<Bool>(
                        get: { selectedRelocations.contains(item.masterRelPath) },
                        set: { checked in
                            if checked { selectedRelocations.insert(item.masterRelPath) }
                            else { selectedRelocations.remove(item.masterRelPath) }
                        }
                    )
                    HStack(spacing: 8) {
                        Toggle("", isOn: binding).labelsHidden().disabled(runner.isRunning)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Backup: \(item.backupRelPath)")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1).truncationMode(.middle)
                            HStack(spacing: 6) {
                                Text("→ \(item.targetBackupRelPath)")
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .lineLimit(1).truncationMode(.middle)
                                if item.targetOccupied {
                                    Text("Swap/Ziel belegt")
                                        .font(.caption2.weight(.medium))
                                        .foregroundStyle(.orange)
                                        .padding(.horizontal, 5).padding(.vertical, 1)
                                        .background(Capsule().fill(Color.orange.opacity(0.14)))
                                }
                            }
                        }
                        Spacer()
                        Text(ByteFormatting.string(from: item.sizeBytes))
                            .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                        revealButton(path: item.backupAbsPath)
                    }
                    .padding(.vertical, 2)
                }
            }
        } label: {
            Label("Ordnerstruktur auf Backup angleichen (\(items.count))", systemImage: "arrow.triangle.swap")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.purple)
        }
    }

    @ViewBuilder
    private func masterToBackupSection(_ items: [CompareNewFile], isTwoWay: Bool) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 4) {
                sectionHeader(
                    selectedCount: selectedMasterToBackup.count,
                    onSelectAll: { selectedMasterToBackup = Set(items.map(\.relPath)) },
                    onSelectNone: { selectedMasterToBackup.removeAll() }
                )
                ForEach(items) { item in
                    let binding = Binding<Bool>(
                        get: { selectedMasterToBackup.contains(item.relPath) },
                        set: { checked in
                            if checked { selectedMasterToBackup.insert(item.relPath) }
                            else { selectedMasterToBackup.remove(item.relPath) }
                        }
                    )
                    HStack(spacing: 8) {
                        Toggle("", isOn: binding).labelsHidden().disabled(runner.isRunning)
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text(item.relPath)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .lineLimit(1).truncationMode(.middle)
                                if item.nameCollision {
                                    Text("Kollision → umbenannt")
                                        .font(.caption2.weight(.medium))
                                        .foregroundStyle(.orange)
                                        .padding(.horizontal, 5).padding(.vertical, 1)
                                        .background(Capsule().fill(Color.orange.opacity(0.14)))
                                }
                            }
                            Text("→ \(item.proposedRelPath)")
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1).truncationMode(.middle)
                        }
                        Spacer()
                        Text(ByteFormatting.string(from: item.sizeBytes))
                            .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                        revealButton(path: item.absPath)
                    }
                    .padding(.vertical, 2)
                }
            }
        } label: {
            Label(
                isTwoWay ? "Master → Backup kopieren (\(items.count))" : "Neue Dateien kopieren (\(items.count))",
                systemImage: "arrow.right.circle.fill"
            )
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(.blue)
        }
    }

    @ViewBuilder
    private func backupToMasterSection(_ items: [CompareOnlyInBackupFile]) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 4) {
                sectionHeader(
                    selectedCount: selectedBackupToMaster.count,
                    onSelectAll: { selectedBackupToMaster = Set(items.map(\.relPath)) },
                    onSelectNone: { selectedBackupToMaster.removeAll() }
                )
                ForEach(items) { item in
                    let binding = Binding<Bool>(
                        get: { selectedBackupToMaster.contains(item.relPath) },
                        set: { checked in
                            if checked { selectedBackupToMaster.insert(item.relPath) }
                            else { selectedBackupToMaster.remove(item.relPath) }
                        }
                    )
                    HStack(spacing: 8) {
                        Toggle("", isOn: binding).labelsHidden().disabled(runner.isRunning)
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text(item.relPath)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .lineLimit(1).truncationMode(.middle)
                                if item.nameCollision {
                                    Text("Kollision → umbenannt")
                                        .font(.caption2.weight(.medium))
                                        .foregroundStyle(.orange)
                                        .padding(.horizontal, 5).padding(.vertical, 1)
                                        .background(Capsule().fill(Color.orange.opacity(0.14)))
                                }
                            }
                            Text("→ Master: \(item.proposedRelPath)")
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(1).truncationMode(.middle)
                        }
                        Spacer()
                        Text(ByteFormatting.string(from: item.sizeBytes))
                            .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                        revealButton(path: item.absPath)
                    }
                    .padding(.vertical, 2)
                }
            }
        } label: {
            Label("Nur auf Backup → optional nach Master kopieren (\(items.count))", systemImage: "arrow.left.circle.fill")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.orange)
        }
    }

    @ViewBuilder
    private func sectionHeader(
        selectedCount: Int,
        onSelectAll: @escaping () -> Void,
        onSelectNone: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 8) {
            Button("Alle", action: onSelectAll).controlSize(.mini)
            Button("Keine", action: onSelectNone).controlSize(.mini)
            Spacer()
            Text("\(selectedCount) ausgewählt")
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private func revealButton(path: String) -> some View {
        Button {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
        } label: {
            Image(systemName: "magnifyingglass.circle")
        }
        .buttonStyle(.borderless)
        .help("Im Finder zeigen")
    }

    private func isExistingDirectory(_ rawPath: String) -> Bool {
        let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private func writeTempList(_ lines: Set<String>, prefix: String) -> URL? {
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent("\(prefix)-\(UUID().uuidString).txt")
        let content = lines.sorted().joined(separator: "\n") + "\n"
        do {
            try content.write(to: url, atomically: true, encoding: .utf8)
            tempSelectionURLs.append(url)
            return url
        } catch {
            return nil
        }
    }

    private func startScan() {
        let src = (config.compareSourceDir as NSString).expandingTildeInPath
        let dest = (config.compareDestDir as NSString).expandingTildeInPath
        let tempURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("fotobackup-compare-\(UUID().uuidString).json")
        lastReportURL = tempURL
        lastAction = .scan
        report = nil
        selectedRelocations.removeAll()
        selectedMasterToBackup.removeAll()
        selectedBackupToMaster.removeAll()

        var args: [String] = [
            config.compareScriptPath,
            src,
            dest,
            "--progress",
            "--json-out",
            tempURL.path
        ]
        if config.compareTwoWay {
            args.append("--two-way")
        }
        if !config.compareUseCache {
            args.append("--no-cache")
        }

        runner.run(
            executable: config.resolvedPythonPath,
            arguments: args,
            workingDirectory: config.normalizedScriptsDir,
            isDryRun: true,
            playSound: config.playCompletionSound,
            soundName: config.completionSoundName
        )
    }

    private func startApply(dryRun: Bool) {
        let src = (config.compareSourceDir as NSString).expandingTildeInPath
        let dest = (config.compareDestDir as NSString).expandingTildeInPath
        tempSelectionURLs.removeAll()

        var args: [String] = [config.compareScriptPath, src, dest, "--progress"]
        if config.compareTwoWay {
            args.append("--two-way")
        }
        if !config.compareUseCache {
            args.append("--no-cache")
        }

        if let url = writeTempList(selectedMasterToBackup, prefix: "fotobackup-push") {
            args.append(contentsOf: ["--files-from", url.path])
        }
        if config.compareTwoWay {
            if let url = writeTempList(selectedRelocations, prefix: "fotobackup-reloc") {
                args.append(contentsOf: ["--relocate-from", url.path])
            }
            if let url = writeTempList(selectedBackupToMaster, prefix: "fotobackup-pull") {
                args.append(contentsOf: ["--pull-from", url.path])
            }
        }

        if dryRun {
            args.append("--dry-run")
        } else {
            args.append(contentsOf: ["--apply", "--yes"])
        }

        lastAction = dryRun ? .dryRunApply : .apply
        showLogConsole = true

        runner.run(
            executable: config.resolvedPythonPath,
            arguments: args,
            workingDirectory: config.normalizedScriptsDir,
            isDryRun: dryRun,
            playSound: config.playCompletionSound,
            soundName: config.completionSoundName
        )
    }

    private func handleProcessFinished() {
        defer {
            for url in tempSelectionURLs {
                try? FileManager.default.removeItem(at: url)
            }
            tempSelectionURLs.removeAll()
        }

        guard let action = lastAction else { return }

        switch action {
        case .scan:
            defer {
                if let url = lastReportURL {
                    try? FileManager.default.removeItem(at: url)
                    lastReportURL = nil
                }
            }
            guard runner.lastExitCode == 0,
                  let url = lastReportURL,
                  let data = try? Data(contentsOf: url),
                  let decoded = try? JSONDecoder().decode(CompareReport.self, from: data) else {
                showLogConsole = true
                return
            }
            report = decoded
            // Master principle defaults: align structure & push Master -> Backup selected;
            // Backup -> Master left unchecked by default so user chooses deliberately.
            selectedRelocations = Set(decoded.relocatedFiles.map(\.masterRelPath))
            selectedMasterToBackup = Set(decoded.newFiles.map(\.relPath))
            selectedBackupToMaster = []

        case .dryRunApply:
            showLogConsole = true

        case .apply:
            showLogConsole = true
            if runner.lastExitCode == 0, let current = report {
                let remainingReloc = current.relocatedFiles.filter { !selectedRelocations.contains($0.masterRelPath) }
                let remainingNew = current.newFiles.filter { !selectedMasterToBackup.contains($0.relPath) }
                let remainingPull = current.onlyInBackupFiles.filter { !selectedBackupToMaster.contains($0.relPath) }
                let completedCount = selectedRelocations.count + selectedMasterToBackup.count + selectedBackupToMaster.count
                report = CompareReport(
                    version: current.version,
                    mode: current.mode,
                    srcDir: current.srcDir,
                    destDir: current.destDir,
                    summary: CompareSummary(
                        sourceTotal: current.summary.sourceTotal + selectedBackupToMaster.count,
                        alreadyPresent: current.summary.alreadyPresent + completedCount,
                        newCount: remainingNew.count,
                        sourceDuplicates: current.summary.sourceDuplicates,
                        newTotalBytes: remainingNew.reduce(0) { $0 + $1.sizeBytes },
                        identicalSamePath: current.summary.identicalSamePath + completedCount,
                        relocatedCount: remainingReloc.count,
                        onlyInBackupCount: remainingPull.count,
                        onlyInBackupBytes: remainingPull.reduce(0) { $0 + $1.sizeBytes },
                        cacheHits: current.summary.cacheHits,
                        cacheMisses: current.summary.cacheMisses
                    ),
                    newFiles: remainingNew,
                    alreadyPresentFiles: current.alreadyPresentFiles,
                    sourceDuplicateFiles: current.sourceDuplicateFiles,
                    relocatedFiles: remainingReloc,
                    onlyInBackupFiles: remainingPull
                )
                selectedRelocations.removeAll()
                selectedMasterToBackup.removeAll()
                selectedBackupToMaster.removeAll()
            }
        }
    }
}
