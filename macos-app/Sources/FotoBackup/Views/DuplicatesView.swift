import AppKit
import SwiftUI

private enum DuplicateActionKind {
    case scan
    case dryRunRemove
    case applyRemove
}

struct DuplicatesView: View {
    @ObservedObject var config: AppConfig
    @ObservedObject var runner: ProcessRunner

    @State private var report: DuplicateReport?
    @State private var keepPathsByGroup: [Int: Set<String>] = [:]
    @State private var removalAction: DuplicateRemovalAction = .trash
    @State private var lastAction: DuplicateActionKind?
    @State private var lastReportURL: URL?
    @State private var lastSelectionURL: URL?
    @State private var lastRemovedPaths: Set<String> = []
    @State private var showConfirmAlert = false
    @State private var showLogConsole = false

    private var rootExists: Bool {
        let trimmed = config.duplicatesRootDir.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private var scriptExists: Bool {
        FileManager.default.fileExists(atPath: config.duplicatesScriptPath)
    }

    private var validationMessage: String? {
        if !scriptExists {
            return "find-duplicates.py nicht gefunden unter \(config.duplicatesScriptPath). Bitte Skript-Ordner in den Einstellungen prüfen."
        }
        if config.duplicatesRootDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte ein Verzeichnis zum Durchsuchen auswählen oder per Drag & Drop ablegen."
        }
        if !rootExists {
            return "Verzeichnis existiert nicht (oder Volume ist nicht gemountet)."
        }
        return nil
    }

    private var canScan: Bool {
        validationMessage == nil && !runner.isRunning
    }

    private var filesToRemove: [DuplicateFileEntry] {
        guard let report else { return [] }
        var list: [DuplicateFileEntry] = []
        for group in report.groups {
            let kept = keepPathsByGroup[group.groupId] ?? Set(group.files.map(\.relPath))
            // Safety guard: never allow removing every copy in a group
            guard !kept.isEmpty else { continue }
            for file in group.files where !kept.contains(file.relPath) {
                list.append(file)
            }
        }
        return list
    }

    private var reclaimableBytes: Int64 {
        filesToRemove.reduce(0) { $0 + $1.sizeBytes }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Folder selection
            GroupBox {
                VStack(alignment: .leading, spacing: 6) {
                    FolderPickerRow(
                        title: "Ordner durchsuchen (inkl. aller Unterordner, ignoriert _Duplikate_Archiv)",
                        path: $config.duplicatesRootDir,
                        isDisabled: runner.isRunning
                    )
                    HStack {
                        Spacer()
                        Button {
                            config.duplicatesRootDir = config.effectiveSortDestDir
                        } label: {
                            Label("Zielordner aus Schritt 1 übernehmen", systemImage: "arrow.uturn.backward")
                        }
                        .controlSize(.small)
                        .disabled(runner.isRunning || config.effectiveSortDestDir.isEmpty)
                    }
                    .padding(.horizontal, 8)
                }
                .padding(.vertical, 4)
            } label: {
                Label("Duplikate suchen (Inhalt / SHA-256)", systemImage: "doc.on.doc")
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
                    Label("Duplikate suchen", systemImage: "magnifyingglass")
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

                Toggle("Protokoll zeigen", isOn: $showLogConsole)
                    .toggleStyle(.checkbox)
                    .font(.caption)
            }

            if runner.isRunning {
                TaskProgressBarView(
                    runner: runner,
                    fallbackPhase: lastAction == .scan ? "Suche Duplikate …" : "Entferne Duplikate …"
                )
            }

            if let report {
                // Summary cards
                HStack(spacing: 10) {
                    SummaryCard(
                        title: "Geprüft",
                        value: report.summary.totalFiles,
                        color: .primary,
                        systemImage: "doc.text.magnifyingglass"
                    )
                    SummaryCard(
                        title: "Gruppen",
                        value: report.groups.count,
                        color: report.groups.isEmpty ? .green : .orange,
                        systemImage: "square.stack.3d.up.fill"
                    )
                    SummaryCard(
                        title: "Zum Entfernen",
                        value: filesToRemove.count,
                        color: filesToRemove.isEmpty ? .secondary : .red,
                        systemImage: "trash.fill"
                    )
                    SummaryCard(
                        title: "Einsparung (\(ByteFormatting.string(from: reclaimableBytes)))",
                        value: report.groups.reduce(0) { $0 + max(0, $1.files.count - 1) },
                        color: reclaimableBytes > 0 ? .blue : .secondary,
                        systemImage: "internaldrive.fill"
                    )
                }

                if report.groups.isEmpty {
                    GroupBox {
                        VStack(spacing: 6) {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.title)
                                .foregroundStyle(.green)
                            Text("Keine exakten Duplikate gefunden.")
                                .font(.subheadline)
                            Text("Es wurden \(report.summary.totalFiles) Datei(en) geprüft.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .frame(maxWidth: .infinity, minHeight: 140)
                    }
                } else {
                    // Controls bar above groups
                    HStack(spacing: 10) {
                        Picker("Aktion:", selection: $removalAction) {
                            ForEach(DuplicateRemovalAction.allCases) { action in
                                Text(action.label).tag(action)
                            }
                        }
                        .frame(maxWidth: 340)
                        .disabled(runner.isRunning)

                        Spacer()

                        Button("Empfehlung zurücksetzen") {
                            resetRecommendations(from: report)
                        }
                        .controlSize(.small)
                        .disabled(runner.isRunning)
                    }

                    // Group list
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) {
                            ForEach(report.groups) { group in
                                groupCard(group)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)

                    // Bottom action bar
                    HStack(spacing: 10) {
                        Button {
                            startRemoval(dryRun: true)
                        } label: {
                            Label("Testlauf (Dry-Run)", systemImage: "eye")
                        }
                        .disabled(filesToRemove.isEmpty || runner.isRunning)

                        Button {
                            showConfirmAlert = true
                        } label: {
                            Label(
                                "Ausgewählte entfernen (\(filesToRemove.count) · \(ByteFormatting.string(from: reclaimableBytes))) …",
                                systemImage: removalAction == .delete ? "trash.fill" : "archivebox.fill"
                            )
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(removalAction == .delete ? .red : .accentColor)
                        .disabled(filesToRemove.isEmpty || runner.isRunning)

                        Spacer()
                    }
                }
            } else if !showLogConsole {
                VStack(spacing: 6) {
                    Image(systemName: "doc.on.doc")
                        .font(.largeTitle)
                        .foregroundStyle(.tertiary)
                    Text("Wähle ein Verzeichnis und klicke auf „Duplikate suchen“.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Text("Mindestens 1 Kopie pro Gruppe bleibt immer geschützt. Standard: macOS-Papierkorb (auf NAS → _Duplikate_Archiv/).")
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
                .frame(minHeight: report == nil ? 180 : 110, maxHeight: report == nil ? .infinity : 150)
            }
        }
        .padding(18)
        .onChange(of: runner.isRunning) { _, isRunning in
            guard !isRunning else { return }
            handleProcessFinished()
        }
        .alert(
            removalAction == .delete ? "Duplikate endgültig löschen?" : "Duplikate entfernen?",
            isPresented: $showConfirmAlert
        ) {
            Button("Abbrechen", role: .cancel) {}
            Button(
                removalAction == .delete ? "Endgültig löschen" : "Jetzt entfernen",
                role: removalAction == .delete ? .destructive : nil
            ) {
                startRemoval(dryRun: false)
            }
        } message: {
            Text(
                "\(filesToRemove.count) Duplikat(e) (\(ByteFormatting.string(from: reclaimableBytes))) " +
                "\(removalAction.shortDescription) entfernen?\n\n" +
                "Aus jeder Gruppe bleibt mindestens 1 Datei erhalten."
            )
        }
    }

    @ViewBuilder
    private func groupCard(_ group: DuplicateGroup) -> some View {
        let keptSet = keepPathsByGroup[group.groupId] ?? Set(group.files.map(\.relPath))

        GroupBox {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(group.files) { file in
                    let isKept = keptSet.contains(file.relPath)
                    let isOnlyKept = isKept && keptSet.count == 1 && group.files.count > 2

                    HStack(spacing: 8) {
                        Button {
                            toggleFile(file, in: group)
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: isKept ? "checkmark.circle.fill" : "minus.circle")
                                    .foregroundStyle(isKept ? .green : .red)
                                Text(isKept ? "Behalten" : "Entfernen")
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(isKept ? .green : .red)
                            }
                            .frame(width: 92, alignment: .leading)
                        }
                        .buttonStyle(.borderless)
                        .disabled(runner.isRunning || isOnlyKept)
                        .help(
                            isOnlyKept
                                ? "Mindestens 1 Kopie muss behalten werden"
                                : (group.files.count == 2 && !isKept ? "Klicken, um stattdessen diese Kopie zu behalten" : "Behalten / Entfernen umschalten")
                        )

                        VStack(alignment: .leading, spacing: 2) {
                            Text(file.relPath)
                                .font(.system(size: 11.5, design: .monospaced))
                                .lineLimit(1)
                                .truncationMode(.middle)
                                .foregroundStyle(isKept ? .primary : .secondary)
                            HStack(spacing: 6) {
                                if file.recommendedKeep {
                                    badge("Empfohlen", color: .green)
                                }
                                if file.inExpectedDateFolder {
                                    badge("Richtiger Ordner", color: .blue)
                                }
                                if file.hasTimestampPrefix {
                                    badge("Zeitstempel-Präfix", color: .teal)
                                }
                                if file.hasCopySuffix {
                                    badge("Kopie-Suffix", color: .orange)
                                }
                            }
                        }

                        Spacer()

                        Button {
                            let url = URL(fileURLWithPath: file.absPath)
                            NSWorkspace.shared.activateFileViewerSelecting([url])
                        } label: {
                            Image(systemName: "magnifyingglass.circle")
                        }
                        .buttonStyle(.borderless)
                        .help("Im Finder zeigen")
                    }
                    .padding(.vertical, 3)
                    .padding(.horizontal, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 6)
                            .fill(isKept ? Color.green.opacity(0.06) : Color.red.opacity(0.05))
                    )
                }
            }
            .padding(.vertical, 2)
        } label: {
            HStack(spacing: 8) {
                Text("Gruppe #\(group.groupId)")
                    .font(.subheadline.weight(.semibold))
                Text("· \(ByteFormatting.string(from: group.sizeBytes))")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                if let expected = group.expectedDate {
                    Text("· Datum: \(expected)")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Text("· \(group.recommendationReason)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                Spacer()
                Button("Alle behalten") {
                    keepPathsByGroup[group.groupId] = Set(group.files.map(\.relPath))
                }
                .controlSize(.mini)
                .disabled(runner.isRunning)
            }
        }
    }

    @ViewBuilder
    private func badge(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.caption2.weight(.medium))
            .foregroundStyle(color)
            .padding(.horizontal, 5)
            .padding(.vertical, 1)
            .background(Capsule().fill(color.opacity(0.14)))
    }

    private func toggleFile(_ file: DuplicateFileEntry, in group: DuplicateGroup) {
        var kept = keepPathsByGroup[group.groupId] ?? Set(group.files.map(\.relPath))

        // For 2-file groups, clicking the non-kept copy swaps the selection in 1 click
        if group.files.count == 2 {
            if !kept.contains(file.relPath) {
                kept = [file.relPath]
            } else if kept.count == 2 {
                kept.remove(file.relPath)
            }
            keepPathsByGroup[group.groupId] = kept
            return
        }

        // For 3+ file groups, toggle freely while guaranteeing at least 1 kept copy
        if kept.contains(file.relPath) {
            guard kept.count > 1 else { return }
            kept.remove(file.relPath)
        } else {
            kept.insert(file.relPath)
        }
        keepPathsByGroup[group.groupId] = kept
    }

    private func resetRecommendations(from report: DuplicateReport) {
        var mapping: [Int: Set<String>] = [:]
        for group in report.groups {
            mapping[group.groupId] = [group.recommendedKeepRelPath]
        }
        keepPathsByGroup = mapping
    }

    private func startScan() {
        let root = (config.duplicatesRootDir as NSString).expandingTildeInPath
        let tempURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("fotobackup-dups-\(UUID().uuidString).json")
        lastReportURL = tempURL
        lastAction = .scan
        report = nil
        keepPathsByGroup = [:]

        runner.run(
            executable: config.resolvedPythonPath,
            arguments: [
                config.duplicatesScriptPath,
                root,
                "--progress",
                "--json-out",
                tempURL.path
            ],
            workingDirectory: config.normalizedScriptsDir,
            isDryRun: true,
            playSound: config.playCompletionSound,
            soundName: config.completionSoundName
        )
    }

    private func startRemoval(dryRun: Bool) {
        let root = (config.duplicatesRootDir as NSString).expandingTildeInPath
        let removeList = filesToRemove
        guard !removeList.isEmpty else { return }

        let selectionURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("fotobackup-remove-\(UUID().uuidString).txt")
        let content = removeList.map(\.relPath).joined(separator: "\n") + "\n"
        do {
            try content.write(to: selectionURL, atomically: true, encoding: .utf8)
        } catch {
            showLogConsole = true
            return
        }

        lastSelectionURL = selectionURL
        lastRemovedPaths = Set(removeList.map(\.relPath))
        lastAction = dryRun ? .dryRunRemove : .applyRemove
        showLogConsole = true

        var args: [String] = [
            config.duplicatesScriptPath,
            root,
            "--progress",
            "--action",
            removalAction.rawValue,
            "--files-from",
            selectionURL.path
        ]
        if dryRun {
            args.append("--dry-run")
        } else {
            args.append(contentsOf: ["--apply", "--yes"])
        }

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
            if let selectionURL = lastSelectionURL {
                try? FileManager.default.removeItem(at: selectionURL)
                lastSelectionURL = nil
            }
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
                  let decoded = try? JSONDecoder().decode(DuplicateReport.self, from: data) else {
                showLogConsole = true
                return
            }
            report = decoded
            resetRecommendations(from: decoded)

        case .dryRunRemove:
            showLogConsole = true

        case .applyRemove:
            showLogConsole = true
            if runner.lastExitCode == 0, let current = report {
                let removed = lastRemovedPaths
                var updatedGroups: [DuplicateGroup] = []
                for group in current.groups {
                    let remainingFiles = group.files.filter { !removed.contains($0.relPath) }
                    if remainingFiles.count >= 2 {
                        updatedGroups.append(
                            DuplicateGroup(
                                groupId: group.groupId,
                                sha256: group.sha256,
                                sizeBytes: group.sizeBytes,
                                expectedDate: group.expectedDate,
                                recommendedKeepRelPath: group.recommendedKeepRelPath,
                                recommendationReason: group.recommendationReason,
                                files: remainingFiles
                            )
                        )
                        keepPathsByGroup[group.groupId] = (keepPathsByGroup[group.groupId] ?? []).intersection(Set(remainingFiles.map(\.relPath)))
                    } else {
                        keepPathsByGroup.removeValue(forKey: group.groupId)
                    }
                }
                let removable = updatedGroups.reduce(0) { $0 + max(0, $1.files.count - 1) }
                let reclaimable = updatedGroups.reduce(Int64(0)) { $0 + Int64(max(0, $1.files.count - 1)) * $1.sizeBytes }
                report = DuplicateReport(
                    version: current.version,
                    rootDir: current.rootDir,
                    summary: DuplicateSummary(
                        totalFiles: max(0, current.summary.totalFiles - removed.count),
                        duplicateGroups: updatedGroups.count,
                        removableFiles: removable,
                        reclaimableBytes: reclaimable
                    ),
                    groups: updatedGroups
                )
            }
            lastRemovedPaths.removeAll()
        }
    }
}
