import SwiftUI

struct BackupView: View {
    @ObservedObject var config: AppConfig
    @ObservedObject var runner: ProcessRunner
    @ObservedObject var mountMonitor: MountMonitor

    private var sourceExists: Bool {
        let trimmed = config.backupSourceDir.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        var isDir: ObjCBool = false
        let expanded = (trimmed as NSString).expandingTildeInPath
        return FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir) && isDir.boolValue
    }

    private var scriptExists: Bool {
        FileManager.default.isExecutableFile(atPath: config.syncScriptPath)
    }

    private var hasEnabledTarget: Bool {
        config.nasEnabled || config.hddEnabled
    }

    private var validationMessage: String? {
        if !scriptExists {
            return "sync-backup.sh fehlt oder ist nicht ausführbar: \(config.syncScriptPath)"
        }
        if !sourceExists {
            return "Quellordner existiert nicht. Bitte einen gültigen Ordner wählen."
        }
        if !hasEnabledTarget {
            return "Mindestens ein Backup-Ziel (NAS oder Festplatte) aktivieren."
        }
        return nil
    }

    private var canRun: Bool {
        validationMessage == nil && !runner.isRunning
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Source card
            GroupBox {
                VStack(alignment: .leading, spacing: 6) {
                    FolderPickerRow(
                        title: "Quellordner (Sortierte Fotos & Videos)",
                        path: $config.backupSourceDir,
                        isDisabled: runner.isRunning
                    )
                    HStack {
                        Spacer()
                        Button {
                            config.backupSourceDir = config.effectiveSortDestDir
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
                Label("Quelle", systemImage: "photo.on.rectangle.angled")
                    .font(.headline)
            }

            // Mount status cards
            HStack(spacing: 12) {
                targetCard(
                    title: "Synology NAS",
                    icon: "externaldrive.connected.to.line.below",
                    isEnabled: $config.nasEnabled,
                    path: $config.nasDestDir,
                    state: mountMonitor.nasState
                )
                targetCard(
                    title: "Externe Festplatte",
                    icon: "externaldrive",
                    isEnabled: $config.hddEnabled,
                    path: $config.hddDestDir,
                    state: mountMonitor.hddState
                )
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
                    startBackup(dryRun: true)
                } label: {
                    Label("Testlauf (Dry-Run)", systemImage: "eye")
                }
                .disabled(!canRun)

                Button {
                    startBackup(dryRun: false)
                } label: {
                    Label("Backup starten", systemImage: "arrow.triangle.2.circlepath")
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

                Button {
                    refreshMounts()
                } label: {
                    Label("Status aktualisieren", systemImage: "arrow.clockwise")
                }
            }

            if runner.isRunning {
                TaskProgressBarView(runner: runner, fallbackPhase: "Synchronisiere Backup (rsync) …")
            }

            LogConsoleView(
                runner: runner,
                emptyMessage: "Bereit. rsync nutzt --ignore-existing --checksum und überspringt .DS_Store."
            )
        }
        .padding(18)
        .onAppear {
            refreshMounts()
        }
        .onChange(of: config.nasDestDir) { _, _ in
            refreshMounts()
        }
        .onChange(of: config.hddDestDir) { _, _ in
            refreshMounts()
        }
    }

    @ViewBuilder
    private func targetCard(
        title: String,
        icon: String,
        isEnabled: Binding<Bool>,
        path: Binding<String>,
        state: MountState
    ) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Toggle(isOn: isEnabled) {
                        Label(title, systemImage: icon)
                            .font(.subheadline.weight(.semibold))
                    }
                    .disabled(runner.isRunning)
                    Spacer()
                    StatusBadge(state: state)
                }

                FolderPickerRow(
                    title: "Zielpfad",
                    path: path,
                    isDisabled: runner.isRunning || !isEnabled.wrappedValue
                )

                Text(state.detailText)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .padding(.horizontal, 8)
            }
            .padding(.vertical, 4)
        }
        .opacity(isEnabled.wrappedValue ? 1.0 : 0.65)
    }

    private func refreshMounts() {
        mountMonitor.refresh(nasPath: config.nasDestDir, hddPath: config.hddDestDir)
    }

    private func startBackup(dryRun: Bool) {
        let src = (config.backupSourceDir as NSString).expandingTildeInPath
        let nas = config.nasEnabled ? (config.nasDestDir as NSString).expandingTildeInPath : "none"
        let hdd = config.hddEnabled ? (config.hddDestDir as NSString).expandingTildeInPath : "none"

        var args: [String] = [
            config.syncScriptPath,
            "--source", src,
            "--nas", nas,
            "--hdd", hdd
        ]
        if dryRun {
            args.append("--dry-run")
        }

        runner.run(
            executable: "/usr/bin/env",
            arguments: ["bash"] + args,
            workingDirectory: config.normalizedScriptsDir,
            isDryRun: dryRun,
            playSound: config.playCompletionSound,
            soundName: config.completionSoundName
        )
    }
}
