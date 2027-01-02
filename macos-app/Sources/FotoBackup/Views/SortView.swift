import SwiftUI

struct SortView: View {
    @ObservedObject var config: AppConfig
    @ObservedObject var runner: ProcessRunner

    private var sourceExists: Bool {
        let trimmed = config.sortSourceDir.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private var destExists: Bool {
        let trimmed = config.effectiveSortDestDir.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private var scriptExists: Bool {
        FileManager.default.fileExists(atPath: config.sortScriptPath)
    }

    private var validationMessage: String? {
        if !scriptExists {
            return "sort-media.py nicht gefunden unter \(config.sortScriptPath). Bitte Skript-Ordner in den Einstellungen prüfen."
        }
        if config.sortSourceDir.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Bitte einen Quellordner auswählen oder per Drag & Drop ablegen."
        }
        if !sourceExists {
            return "Quellordner existiert nicht."
        }
        if !config.sortSameAsSource && !destExists {
            return "Zielordner existiert noch nicht. Bitte einen vorhandenen Ordner wählen."
        }
        return nil
    }

    private var canRun: Bool {
        validationMessage == nil && !runner.isRunning
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Folder selection card
            GroupBox {
                VStack(alignment: .leading, spacing: 8) {
                    FolderPickerRow(
                        title: "Quellordner (iCloud-Export)",
                        path: $config.sortSourceDir,
                        isDisabled: runner.isRunning
                    )

                    Toggle("In denselben Ordner einsortieren (Quelle = Ziel)", isOn: $config.sortSameAsSource)
                        .disabled(runner.isRunning)
                        .padding(.horizontal, 8)

                    if !config.sortSameAsSource {
                        FolderPickerRow(
                            title: "Zielordner (Sortiert)",
                            path: $config.sortDestDir,
                            isDisabled: runner.isRunning
                        )
                    }
                }
                .padding(.vertical, 4)
            } label: {
                Label("Ordner", systemImage: "folder.badge.gearshape")
                    .font(.headline)
            }

            // Options card
            GroupBox {
                VStack(alignment: .leading, spacing: 8) {
                    Toggle("Dateien kopieren statt verschieben (--copy, empfohlen)", isOn: $config.sortCopyMode)
                        .disabled(runner.isRunning)
                    Toggle("Jahresordner anlegen: JJJJ/JJJJ-MM-TT (--year-folders)", isOn: $config.sortYearFolders)
                        .disabled(runner.isRunning)
                    Text("Unterstützte Formate: JPG, JPEG, PNG, HEIC, HEIF, MOV, MP4")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(6)
            } label: {
                Label("Optionen", systemImage: "slider.horizontal.3")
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

            // Action bar
            HStack(spacing: 10) {
                Button {
                    startSort(dryRun: true)
                } label: {
                    Label("Testlauf (Dry-Run)", systemImage: "eye")
                }
                .disabled(!canRun)

                Button {
                    startSort(dryRun: false)
                } label: {
                    Label(
                        config.sortCopyMode ? "Sortieren & Kopieren" : "Sortieren & Verschieben",
                        systemImage: "play.fill"
                    )
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canRun)

                if runner.isRunning {
                    Button(role: .destructive) {
                        runner.cancel()
                    } label: {
                        Label("Abbrechen", systemImage: "stop.fill")
                    }
                }

                Spacer()
            }

            if runner.isRunning {
                TaskProgressBarView(runner: runner, fallbackPhase: "Sortiere Medien …")
            }

            // Summary cards after run
            if let summary = runner.sortSummary {
                HStack(spacing: 10) {
                    SummaryCard(
                        title: (summary.copied > summary.moved || (summary.copied == 0 && summary.moved == 0 && config.sortCopyMode))
                            ? "Kopiert"
                            : "Verschoben",
                        value: max(summary.copied, summary.moved),
                        color: .green,
                        systemImage: "checkmark.circle.fill"
                    )
                    SummaryCard(
                        title: "Duplikate übersprungen",
                        value: summary.duplicates,
                        color: .blue,
                        systemImage: "doc.on.doc.fill"
                    )
                    SummaryCard(
                        title: "Übersprungen",
                        value: summary.skipped,
                        color: .orange,
                        systemImage: "forward.fill"
                    )
                    SummaryCard(
                        title: "Fehler",
                        value: summary.failed,
                        color: summary.failed > 0 ? .red : .secondary,
                        systemImage: "exclamationmark.triangle.fill"
                    )
                }
            }

            LogConsoleView(
                runner: runner,
                emptyMessage: "Bereit. Empfehlung: Zuerst mit „Testlauf (Dry-Run)“ prüfen."
            )
        }
        .padding(18)
    }

    private func startSort(dryRun: Bool) {
        let src = (config.sortSourceDir as NSString).expandingTildeInPath
        let dest = (config.effectiveSortDestDir as NSString).expandingTildeInPath

        var args: [String] = [
            config.sortScriptPath,
            src,
            dest,
            "--progress",
            "--log-file",
            config.sortLogPath
        ]
        if config.sortCopyMode {
            args.append("--copy")
        }
        if config.sortYearFolders {
            args.append("--year-folders")
        }
        if dryRun {
            args.append("--dry-run")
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
}
