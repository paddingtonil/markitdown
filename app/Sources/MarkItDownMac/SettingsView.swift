import SwiftUI
import AppKit

/// The app's Settings scene content (Cmd+, / app menu "Settings…"): one row
/// per subject, with the same margin as a sheet. Changes apply at once.
struct SettingsView: View {
    @EnvironmentObject private var settings: AppSettings

    var body: some View {
        VStack(spacing: 0) {
            StrongLine()
            FormRow(label: "Save location") {
                FolderField(path: settings.defaultSaveLocationPath, choose: chooseDestination)
                Hint("This pre-fills the destination in the \u{201c}Save all\u{201d} sheet.")
            }
            FormRow(label: "File list") {
                Toggle("Clear the queue on quit", isOn: $settings.clearQueueOnQuit)
                Hint("Off keeps converted files between launches.")
            }
            FormRow(label: "Problem log") {
                Toggle("Keep a private problem log", isOn: $settings.diagnosticsEnabled)
                Hint("Notes which conversions went wrong (file type, size range, kind of problem, engines used) so the app can be improved without you sending files. Never file names or text. Stays on this Mac.")
                Button("Show log in Finder") { revealDiagnosticsLog() }
                    .buttonStyle(.margin())
            }
            FormRow(label: "Converter") {
                Hint(AppSettings.bundledExtrasDescription)
                    .frame(minHeight: DS.Size.control)
            }
        }
        .toggleStyle(MarginToggleStyle())
        .frame(width: DS.Size.settings)
        .fixedSize(horizontal: false, vertical: true)
    }

    private func revealDiagnosticsLog() {
        let log = AppSettings.diagnosticsLogURL
        if FileManager.default.fileExists(atPath: log.path) {
            NSWorkspace.shared.activateFileViewerSelecting([log])
        } else {
            let folder = log.deletingLastPathComponent()
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            NSWorkspace.shared.open(folder)
        }
    }

    private func chooseDestination() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose"
        panel.directoryURL = settings.defaultSaveLocationURL
        if panel.runModal() == .OK, let url = panel.url {
            settings.defaultSaveLocationPath = url.path
        }
    }
}
