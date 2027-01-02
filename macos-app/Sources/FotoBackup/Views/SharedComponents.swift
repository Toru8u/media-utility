import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct FolderPickerRow: View {
    let title: String
    @Binding var path: String
    var placeholder: String = "Ordner hierher ziehen oder auswählen …"
    var isDisabled: Bool = false

    @State private var isDropTargeted = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                TextField(placeholder, text: $path)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.body, design: .monospaced))
                    .disabled(isDisabled)
                Button {
                    chooseFolder()
                } label: {
                    Label("Wählen …", systemImage: "folder")
                }
                .disabled(isDisabled)
            }
        }
        .padding(8)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(isDropTargeted ? Color.accentColor.opacity(0.12) : Color.clear)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(
                    isDropTargeted ? Color.accentColor : Color.clear,
                    style: StrokeStyle(lineWidth: 1.5, dash: [5])
                )
        )
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            guard !isDisabled, let provider = providers.first else { return false }
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                guard let data = item as? Data,
                      let url = URL(dataRepresentation: data, relativeTo: nil) else {
                    return
                }
                var isDir: ObjCBool = false
                if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue {
                    Task { @MainActor in
                        self.path = url.path
                    }
                }
            }
            return true
        }
    }

    @MainActor
    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = "Auswählen"
        if !path.isEmpty {
            let expanded = (path as NSString).expandingTildeInPath
            if FileManager.default.fileExists(atPath: expanded) {
                panel.directoryURL = URL(fileURLWithPath: expanded)
            }
        }
        if panel.runModal() == .OK, let url = panel.url {
            path = url.path
        }
    }
}

struct StatusBadge: View {
    let state: MountState

    private var color: Color {
        switch state {
        case .mountedReady:
            return .green
        case .mountedMissingSubdir:
            return .orange
        case .notMounted:
            return .red
        case .empty:
            return .secondary
        }
    }

    var body: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(color)
                .frame(width: 9, height: 9)
            Text(state.shortLabel)
                .font(.caption.weight(.medium))
                .foregroundStyle(color)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(
            Capsule().fill(color.opacity(0.14))
        )
    }
}

struct SummaryCard: View {
    let title: String
    let value: Int
    let color: Color
    let systemImage: String

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: systemImage)
                .font(.title3)
                .foregroundStyle(color)
            VStack(alignment: .leading, spacing: 1) {
                Text("\(value)")
                    .font(.title3.weight(.semibold).monospacedDigit())
                Text(title)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }
}

struct TaskProgressBarView: View {
    @ObservedObject var runner: ProcessRunner
    var fallbackPhase: String = "Vorgang läuft …"

    var body: some View {
        let prog = runner.progress
        let phaseTitle = prog?.phase ?? fallbackPhase
        let fraction = prog?.fraction

        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(phaseTitle)
                    .font(.subheadline.weight(.semibold))

                Spacer()

                if let prog {
                    if prog.total > 0 {
                        if let fraction {
                            Text("\(Int((fraction * 100).rounded())) %")
                                .font(.caption.weight(.semibold).monospacedDigit())
                                .foregroundStyle(Color.accentColor)
                        }
                        Text("\(prog.current) / \(prog.total)")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    } else if prog.current > 0 {
                        Text("\(prog.current) Dateien gefunden")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }

                    if let done = prog.bytesDone, let total = prog.bytesTotal, total > 0 {
                        Text("· \(ByteFormatting.string(from: done)) / \(ByteFormatting.string(from: total))")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }

                    if let hits = prog.cacheHits, hits > 0 {
                        Text("· Cache: \(hits)")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }

                    if let eta = runner.etaText {
                        Text("· Restzeit: \(eta)")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }
            }

            if let fraction {
                ProgressView(value: fraction, total: 1.0)
                    .progressViewStyle(.linear)
            } else {
                ProgressView()
                    .progressViewStyle(.linear)
            }

            if let detail = prog?.detail, !detail.isEmpty {
                Text(detail)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }
}

struct LogConsoleView: View {
    @ObservedObject var runner: ProcessRunner
    var emptyMessage: String = "Noch keine Ausgabe. Starte zuerst einen Testlauf (Dry-Run)."

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Label("Live-Protokoll", systemImage: "terminal")
                    .font(.headline)
                if runner.isRunning {
                    ProgressView()
                        .controlSize(.small)
                        .padding(.leading, 4)
                    Text("Läuft …")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if let exitCode = runner.lastExitCode {
                    exitBadge(exitCode)
                }
                Spacer()
                Button {
                    runner.copyLogsToPasteboard()
                } label: {
                    Label("Kopieren", systemImage: "doc.on.doc")
                }
                .controlSize(.small)
                .disabled(runner.logs.isEmpty)

                Button {
                    runner.clearLogs()
                } label: {
                    Label("Leeren", systemImage: "trash")
                }
                .controlSize(.small)
                .disabled(runner.logs.isEmpty || runner.isRunning)
            }

            Group {
                if runner.logs.isEmpty {
                    VStack(spacing: 6) {
                        Image(systemName: "text.alignleft")
                            .font(.title2)
                            .foregroundStyle(.tertiary)
                        Text(emptyMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollViewReader { proxy in
                        ScrollView {
                            LazyVStack(alignment: .leading, spacing: 2) {
                                ForEach(runner.logs) { entry in
                                    Text(entry.text)
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundStyle(color(for: entry.level))
                                        .textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .id(entry.id)
                                }
                            }
                            .padding(10)
                        }
                        .onChange(of: runner.logs.count) { _, _ in
                            if let lastID = runner.logs.last?.id {
                                proxy.scrollTo(lastID, anchor: .bottom)
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color(nsColor: .textBackgroundColor))
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(Color.primary.opacity(0.12), lineWidth: 1)
            )
        }
    }

    @ViewBuilder
    private func exitBadge(_ code: Int32) -> some View {
        let isOK = code == 0
        let label = runner.wasCancelled
            ? "Abgebrochen"
            : (isOK ? (runner.lastWasDryRun ? "Testlauf OK" : "Erfolgreich") : "Exit \(code)")
        let color: Color = runner.wasCancelled
            ? .orange
            : (isOK ? (runner.lastWasDryRun ? .blue : .green) : .red)

        Text(label)
            .font(.caption.weight(.medium))
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(color.opacity(0.14)))
    }

    private func color(for level: LogLevel) -> Color {
        switch level {
        case .error:
            return .red
        case .warning:
            return .orange
        case .dryRun:
            return .blue
        case .success:
            return .green
        case .info:
            return .primary
        }
    }
}
