import AppKit
import SwiftUI

private enum AppTab: String, CaseIterable, Identifiable {
    case sort = "1. Sortieren"
    case backup = "2. Backup"
    case compare = "3. Vergleichen"
    case duplicates = "4. Duplikate"

    var id: String { rawValue }
}

struct ContentView: View {
    @StateObject private var config = AppConfig()
    @StateObject private var sortRunner = ProcessRunner()
    @StateObject private var backupRunner = ProcessRunner()
    @StateObject private var compareRunner = ProcessRunner()
    @StateObject private var duplicatesRunner = ProcessRunner()
    @StateObject private var mountMonitor = MountMonitor()

    @State private var selectedTab: AppTab = .sort
    @State private var showSettings = false

    var body: some View {
        Group {
            switch selectedTab {
            case .sort:
                SortView(config: config, runner: sortRunner)
            case .backup:
                BackupView(config: config, runner: backupRunner, mountMonitor: mountMonitor)
            case .compare:
                CompareView(config: config, runner: compareRunner)
            case .duplicates:
                DuplicatesView(config: config, runner: duplicatesRunner)
            }
        }
        .navigationTitle("FotoBackup")
        .navigationSubtitle("v\(AppConfig.appVersion)")
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("Modus", selection: $selectedTab) {
                    ForEach(AppTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 460)
            }

            ToolbarItem(placement: .primaryAction) {
                HStack(spacing: 8) {
                    Text("v\(AppConfig.appVersion)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Capsule().fill(Color.secondary.opacity(0.14)))
                        .help("Installierte Version von FotoBackup")

                    Button {
                        showSettings.toggle()
                    } label: {
                        Label("Einstellungen", systemImage: "gearshape")
                    }
                    .popover(isPresented: $showSettings, arrowEdge: .bottom) {
                        SettingsPopoverView(config: config)
                    }
                }
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            HStack {
                Spacer()
                Text("FotoBackup v\(AppConfig.appVersion)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 5)
            .background(Color(nsColor: .windowBackgroundColor))
            .overlay(alignment: .top) {
                Divider()
            }
        }
    }
}

struct SettingsPopoverView: View {
    @ObservedObject var config: AppConfig

    var body: some View {
        let checks = config.toolStatus()
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text("Einstellungen & Tool-Check")
                    .font(.headline)
                Spacer()
                Text("v\(AppConfig.appVersion)")
                    .font(.caption.weight(.medium).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(Color.secondary.opacity(0.14)))
            }

            FolderPickerRow(
                title: "Skript-Ordner (enthält sort-media.py & sync-backup.sh)",
                path: $config.scriptsDir
            )

            Divider()

            VStack(alignment: .leading, spacing: 8) {
                Toggle("Ton bei Abschluss abspielen (+ Dock-Hinweis im Hintergrund)", isOn: $config.playCompletionSound)
                HStack(spacing: 8) {
                    Picker("Ton:", selection: $config.completionSoundName) {
                        ForEach(AppConfig.availableSounds, id: \.self) { name in
                            Text(name).tag(name)
                        }
                    }
                    .frame(width: 180)
                    .disabled(!config.playCompletionSound)

                    Button("Test") {
                        NSSound(named: NSSound.Name(config.completionSoundName))?.play()
                    }
                    .controlSize(.small)
                    .disabled(!config.playCompletionSound)
                }
            }

            Divider()

            VStack(alignment: .leading, spacing: 8) {
                ForEach(checks) { item in
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: item.isAvailable ? "checkmark.circle.fill" : "xmark.circle.fill")
                            .foregroundStyle(item.isAvailable ? .green : .red)
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text(item.name)
                                    .font(.subheadline.weight(.medium))
                                if let note = item.note {
                                    Text("(\(note))")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            Text(item.path)
                                .font(.caption2.monospaced())
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                }
            }
        }
        .padding(16)
        .frame(width: 440)
    }
}
