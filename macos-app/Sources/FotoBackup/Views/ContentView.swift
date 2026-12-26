import SwiftUI

private enum AppTab: String, CaseIterable, Identifiable {
    case sort = "1. Sortieren"
    case backup = "2. Backup"

    var id: String { rawValue }
}

struct ContentView: View {
    @StateObject private var config = AppConfig()
    @StateObject private var sortRunner = ProcessRunner()
    @StateObject private var backupRunner = ProcessRunner()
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
            }
        }
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("Modus", selection: $selectedTab) {
                    ForEach(AppTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 260)
            }

            ToolbarItem(placement: .primaryAction) {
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
}

struct SettingsPopoverView: View {
    @ObservedObject var config: AppConfig

    var body: some View {
        let checks = config.toolStatus()
        VStack(alignment: .leading, spacing: 12) {
            Text("Einstellungen & Tool-Check")
                .font(.headline)

            FolderPickerRow(
                title: "Skript-Ordner (enthält sort-media.py & sync-backup.sh)",
                path: $config.scriptsDir
            )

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
