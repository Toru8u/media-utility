import AppKit
import SwiftUI

private enum CompareAction {
    case scan
    case dryRunCopy
    case applyCopy
}

struct CompareView: View {
    @ObservedObject var config: AppConfig
    @ObservedObject var runner: ProcessRunner

    @State private var report: CompareReport?
    @State private var selectedPaths: Set<String> = []
    @State private var lastAction: CompareAction?
    @State private var lastReportURL: URL?
    @State private var lastSelectionURL: URL?
    @State private var showConfirmAlert = false
    @State private var showAlreadyPresent = false
    @State private var showLogConsole = false

    private var sourceExists: Bool {
        isExistingDirectory(config.compareSourceDir)
    }

    private var destExists: Bool {
        isExistingDirectory(config.compareDestDir)
    }

    private var scriptExists: Bool {
        FileManager.default.fileExists(atPath: config.compareScriptPath)
    }

    private var validationMessage: String? {
        if !scriptExists {
            return "compare-media.py nicht gefunden unter \(config.compareScriptPath). Bitte Skript-Ordner in den Einstellungen prüfen."
        }
        if config.compareSourceDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte einen Quellordner auswählen oder per Drag & Drop ablegen."
        }
        if !sourceExists {
            return "Quellordner existiert nicht."
        }
        if config.compareDestDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte einen Ziel-/Archivordner auswählen."
        }
        if !destExists {
            return "Ziel-/Archivordner existiert nicht (oder Volume ist nicht gemountet)."
        }
        return nil
    }

    private var canScan: Bool {
        validationMessage == nil && !runner.isRunning
    }

    private var selectedItems: [CompareNewFile] {
        guard let report else { return [] }
        return report.newFiles.filter { selectedPaths.contains($0.relPath) }
    }

    private var selectedTotalBytes: Int64 {
        selectedItems.reduce(0) { $0 + $1.sizeBytes }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Folder selection
            GroupBox {
                VStack(alignment: .leading, spacing: 6) {
                    FolderPickerRow(
                        title: "Quelle (zu prüfende Dateien, z. B. neu sortiert)",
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
                        title: "Ziel / Archiv (Bestand, z. B. Backup 2022)",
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

            // Scan action bar
            HStack(spacing: 10) {
                Button {
                    startScan()
                } label: {
                    Label("Vergleichen", systemImage: "magnifyingglass")
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canScan)

                if runner.isRunning {
                    ProgressView()
                        .controlSize(.small)
                    Text(lastAction == .scan ? "Vergleiche Inhalte …" : "Kopiere Dateien …")
                        .font(.caption)
                        .foregroundStyle(.secondary)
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

            // Summary cards
            if let report {
                HStack(spacing: 10) {
                    SummaryCard(
                        title: "Geprüft (Quelle)",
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
                        value: selectedItems.count,
                        color: selectedItems.isEmpty ? .secondary : .accentColor,
                        systemImage: "checklist"
                    )
                }

                // Interactive list of new files
                GroupBox {
                    if report.newFiles.isEmpty {
                        VStack(spacing: 6) {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.title2)
                                .foregroundStyle(.green)
                            Text("Alle Dateien aus der Quelle sind bereits im Ziel vorhanden.")
                                .font(.subheadline)
                            if report.summary.sourceDuplicates > 0 {
                                Text("\(report.summary.sourceDuplicates) interne(s) Duplikat(e) in der Quelle übersprungen.")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .frame(maxWidth: .infinity, minHeight: 120)
                    } else {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 8) {
                                Button("Alle") {
                                    selectedPaths = Set(report.newFiles.map(\.relPath))
                                }
                                .controlSize(.small)
                                Button("Keine") {
                                    selectedPaths.removeAll()
                                }
                                .controlSize(.small)
                                Spacer()
                                if report.summary.sourceDuplicates > 0 {
                                    Text("\(report.summary.sourceDuplicates) Duplikat(e) in Quelle ausgeblendet")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Text("\(selectedItems.count) ausgewählt · \(ByteFormatting.string(from: selectedTotalBytes))")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }

                            List(report.newFiles) { item in
                                newFileRow(item)
                            }
                            .listStyle(.bordered(alternatesRowBackgrounds: true))
                            .frame(minHeight: 150)
                        }
                    }
                } label: {
                    Label("Neue Dateien (Vorschlag: Variante A – Ordnerstruktur behalten)", systemImage: "list.bullet.rectangle")
                        .font(.subheadline.weight(.semibold))
                }

                // Confirmation / Apply action bar
                if !report.newFiles.isEmpty {
                    HStack(spacing: 10) {
                        Button {
                            startCopy(dryRun: true)
                        } label: {
                            Label("Testlauf (Dry-Run)", systemImage: "eye")
                        }
                        .disabled(selectedItems.isEmpty || runner.isRunning)

                        Button {
                            showConfirmAlert = true
                        } label: {
                            Label(
                                "Ausgewählte übernehmen (\(selectedItems.count)) …",
                                systemImage: "square.and.arrow.down"
                            )
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(selectedItems.isEmpty || runner.isRunning)

                        Spacer()

                        if !report.alreadyPresentFiles.isEmpty {
                            DisclosureGroup("Vorhandene (\(report.alreadyPresentFiles.count))", isExpanded: $showAlreadyPresent) {
                                EmptyView()
                            }
                            .frame(width: 170)
                            .font(.caption)
                        }
                    }
                }

                if showAlreadyPresent && !report.alreadyPresentFiles.isEmpty {
                    List(report.alreadyPresentFiles) { item in
                        HStack {
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                                .font(.caption)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(item.relPath)
                                    .font(.system(size: 11.5, design: .monospaced))
                                Text("= \(item.matchedDestRelPath)")
                                    .font(.system(size: 10.5, design: .monospaced))
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Text(ByteFormatting.string(from: item.sizeBytes))
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                    .listStyle(.bordered(alternatesRowBackgrounds: true))
                    .frame(height: 110)
                }
            } else if !showLogConsole {
                VStack(spacing: 6) {
                    Image(systemName: "rectangle.on.rectangle.angled")
                        .font(.largeTitle)
                        .foregroundStyle(.tertiary)
                    Text("Wähle Quelle und Archiv und klicke auf „Vergleichen“.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Text("Vergleicht per Dateigröße + SHA-256 (unabhängig vom Dateinamen). Es wird nichts kopiert, bevor du bestätigst.")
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
                .frame(minHeight: report == nil ? 180 : 120, maxHeight: report == nil ? .infinity : 170)
            }
        }
        .padding(18)
        .onChange(of: runner.isRunning) { _, isRunning in
            guard !isRunning else { return }
            handleProcessFinished()
        }
        .alert(
            "Dateien übernehmen?",
            isPresented: $showConfirmAlert
        ) {
            Button("Abbrechen", role: .cancel) {}
            Button("Jetzt kopieren") {
                startCopy(dryRun: false)
            }
        } message: {
            Text(
                "\(selectedItems.count) ausgewählte Datei(en) (\(ByteFormatting.string(from: selectedTotalBytes))) " +
                "in '\(config.compareDestDir)' kopieren?\n\n" +
                "Bestehende Dateien werden niemals überschrieben (Variante A: Ordnerstruktur bleibt erhalten, Originale bleiben unverändert)."
            )
        }
    }

    @ViewBuilder
    private func newFileRow(_ item: CompareNewFile) -> some View {
        let isSelected = Binding<Bool>(
            get: { selectedPaths.contains(item.relPath) },
            set: { checked in
                if checked {
                    selectedPaths.insert(item.relPath)
                } else {
                    selectedPaths.remove(item.relPath)
                }
            }
        )

        HStack(spacing: 8) {
            Toggle("", isOn: isSelected)
                .labelsHidden()
                .disabled(runner.isRunning)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(item.relPath)
                        .font(.system(size: 11.5, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if item.nameCollision {
                        Text("Kollision → umbenannt")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(.orange)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(Color.orange.opacity(0.14)))
                    }
                }
                Text("→ \(item.proposedRelPath)")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }

            Spacer()

            Text(ByteFormatting.string(from: item.sizeBytes))
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)

            Button {
                let url = URL(fileURLWithPath: item.absPath)
                NSWorkspace.shared.activateFileViewerSelecting([url])
            } label: {
                Image(systemName: "magnifyingglass.circle")
            }
            .buttonStyle(.borderless)
            .help("Im Finder zeigen")
        }
        .padding(.vertical, 2)
    }

    private func isExistingDirectory(_ rawPath: String) -> Bool {
        let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private func startScan() {
        let src = (config.compareSourceDir as NSString).expandingTildeInPath
        let dest = (config.compareDestDir as NSString).expandingTildeInPath

        let tempURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("fotobackup-compare-\(UUID().uuidString).json")
        lastReportURL = tempURL
        lastAction = .scan
        report = nil
        selectedPaths.removeAll()
        showAlreadyPresent = false

        runner.run(
            executable: config.resolvedPythonPath,
            arguments: [
                config.compareScriptPath,
                src,
                dest,
                "--json-out",
                tempURL.path
            ],
            workingDirectory: config.normalizedScriptsDir,
            isDryRun: true
        )
    }

    private func startCopy(dryRun: Bool) {
        let src = (config.compareSourceDir as NSString).expandingTildeInPath
        let dest = (config.compareDestDir as NSString).expandingTildeInPath

        let selectionURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("fotobackup-selection-\(UUID().uuidString).txt")
        let content = selectedItems.map(\.relPath).joined(separator: "\n") + "\n"
        do {
            try content.write(to: selectionURL, atomically: true, encoding: .utf8)
        } catch {
            showLogConsole = true
            return
        }

        lastSelectionURL = selectionURL
        lastAction = dryRun ? .dryRunCopy : .applyCopy
        showLogConsole = true

        var args: [String] = [
            config.compareScriptPath,
            src,
            dest,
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
            isDryRun: dryRun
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
                  let decoded = try? JSONDecoder().decode(CompareReport.self, from: data) else {
                showLogConsole = true
                return
            }
            report = decoded
            selectedPaths = Set(decoded.newFiles.map(\.relPath))

        case .dryRunCopy:
            showLogConsole = true

        case .applyCopy:
            showLogConsole = true
            if runner.lastExitCode == 0 {
                // Clear copied entries from the UI so user can immediately see remaining uncopied files
                let copiedSet = selectedPaths
                if let current = report {
                    let remaining = current.newFiles.filter { !copiedSet.contains($0.relPath) }
                    let remainingBytes = remaining.reduce(0) { $0 + $1.sizeBytes }
                    let newSummary = CompareSummary(
                        sourceTotal: current.summary.sourceTotal,
                        alreadyPresent: current.summary.alreadyPresent + copiedSet.count,
                        newCount: remaining.count,
                        sourceDuplicates: current.summary.sourceDuplicates,
                        newTotalBytes: remainingBytes
                    )
                    report = CompareReport(
                        version: current.version,
                        srcDir: current.srcDir,
                        destDir: current.destDir,
                        summary: newSummary,
                        newFiles: remaining,
                        alreadyPresentFiles: current.alreadyPresentFiles,
                        sourceDuplicateFiles: current.sourceDuplicateFiles
                    )
                }
                selectedPaths.removeAll()
            }
        }
    }
}
