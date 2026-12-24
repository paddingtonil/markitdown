import SwiftUI
import AppKit
import UniformTypeIdentifiers

/// "Import website": turns web pages into Markdown, from addresses typed or
/// pasted here and/or an XML sitemap. This is the only feature that connects
/// to the internet, and only to the addresses given.
struct WebImportSheet: View {
    @EnvironmentObject private var settings: AppSettings
    @Environment(\.dismiss) private var dismiss

    private enum LayoutChoice: Hashable { case separate, single }

    @State private var addressText: String = ""
    @State private var sitemap: String = ""
    @State private var layoutChoice: LayoutChoice = .separate
    @State private var singleName: String = "site"
    @State private var destinationPath: String = ""
    @State private var renderScripts = true

    @State private var isRunning = false
    @State private var task: Task<Void, Never>?
    @State private var result: WebImportResult?
    @State private var errorMessage: String?

    private static let maxLinkedFilesShown = 50

    private var addresses: [String] {
        addressText
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
    }

    private var canStart: Bool {
        !isRunning && (!addresses.isEmpty || !sitemap.trimmingCharacters(in: .whitespaces).isEmpty)
    }

    var body: some View {
        SheetLayout(title: "Import a website", height: 640) {
            FormRow(label: "Addresses") {
                MarginTextEditor(text: $addressText, label: "Page addresses, one per line")
                    .frame(height: 90)
                    .disabled(isRunning)
                Hint("One page address per line. This connects to the internet, only to the addresses you give here. Everything else in this app stays offline.")
            }
            FormRow(label: "Sitemap (XML)") {
                HStack(spacing: DS.Space.s) {
                    MarginTextField(placeholder: "Optional: address or file", text: $sitemap, label: "Sitemap")
                    Button("Choose file…") { chooseSitemap() }
                        .buttonStyle(.margin())
                }
                .disabled(isRunning)
            }
            FormRow(label: "Save as") {
                RadioGroup(options: [(.separate, "A separate file for each page"),
                                     (.single, "One file for all pages")],
                           selection: $layoutChoice)
                    .disabled(isRunning)
                if layoutChoice == .single {
                    HStack(spacing: DS.Space.s) {
                        MarginTextField(placeholder: "site", text: $singleName, label: "File name")
                            .disabled(isRunning)
                        Text(".md").font(DS.TextStyle.body).foregroundStyle(DS.Color.textSecondary)
                    }
                }
            }
            FormRow(label: "Save to") {
                FolderField(path: destinationPath, choose: chooseDestination)
                    .disabled(isRunning)
            }
            FormRow(label: "Scripts") {
                Toggle("Build pages that need JavaScript (uses Chrome or Edge if installed)", isOn: $renderScripts)
                    .toggleStyle(MarginToggleStyle())
                    .disabled(isRunning)
                Hint("Some sites fill in their content only after loading. Those pages are opened in a hidden browser with a temporary profile, so the site's own scripts run and may contact the site's other servers.")
            }
            if let result {
                FormRow(label: "Result") { resultView(result) }
            }
        } buttons: {
            // Beside the buttons, where it shows however far the rows are scrolled.
            if isRunning {
                ProgressView().controlSize(.small)
                Text("Importing…").font(DS.TextStyle.body).foregroundStyle(DS.Color.textSecondary)
            } else if let errorMessage {
                HStack(alignment: .firstTextBaseline, spacing: DS.Space.s) {
                    Image(systemName: "exclamationmark.triangle").accessibilityHidden(true)
                    Text(errorMessage)
                        .lineLimit(4)
                        .fixedSize(horizontal: false, vertical: true)
                        .help(errorMessage)
                        .textSelection(.enabled)
                }
                .font(DS.TextStyle.body)
                .foregroundStyle(DS.Color.textDanger)
            }
            if isRunning {
                Button("Stop") { task?.cancel() }
                    .buttonStyle(.margin())
            } else {
                Button(result == nil ? "Cancel" : "Close") { dismiss() }
                    .buttonStyle(.margin())
                    .keyboardShortcut(.cancelAction)
                Button("Import") { start() }
                    .buttonStyle(.margin(.primary))
                    .keyboardShortcut(.defaultAction)
                    .disabled(!canStart)
            }
        }
        .onAppear { destinationPath = settings.defaultSaveLocationPath }
        .onDisappear { task?.cancel() }
    }

    // MARK: Result

    @ViewBuilder
    private func resultView(_ result: WebImportResult) -> some View {
        Text("Saved \(result.written) page\(result.written == 1 ? "" : "s")"
             + (result.failed > 0 ? ", \(result.failed) failed" : "")
             + (result.skipped > 0 ? ", \(result.skipped) skipped" : ""))
            .font(DS.TextStyle.bodyStrong)
            .foregroundStyle(DS.Color.textPrimary)
            .frame(minHeight: DS.Size.control)

        Button("Show in Finder") {
            NSWorkspace.shared.open(URL(fileURLWithPath: result.outDir, isDirectory: true))
        }
        .buttonStyle(.margin())

        ForEach(result.notes, id: \.self) { note in
            resultNote(note)
        }
        ForEach(result.pages.filter { $0.status != "ok" || !$0.note.isEmpty }) { page in
            resultNote("\(page.url) – \(page.status == "ok" ? "saved" : page.status): \(page.note)")
        }

        if !result.linkedFiles.isEmpty {
            linkedFilesView(result.linkedFiles)
        }
    }

    private func resultNote(_ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: DS.Space.s) {
            Image(systemName: "exclamationmark.triangle")
                .frame(width: DS.Size.icon)
                .accessibilityHidden(true)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
        }
        .font(DS.TextStyle.body)
        .foregroundStyle(DS.Color.textPrimary)
    }

    @ViewBuilder
    private func linkedFilesView(_ files: [WebImportResult.LinkedFile]) -> some View {
        Text("\(files.count) linked file\(files.count == 1 ? "" : "s") found (PDF, Office…) – not converted here")
            .font(DS.TextStyle.bodyStrong)
            .foregroundStyle(DS.Color.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.top, DS.Space.s)
        Hint("Open a link to download the file, then drop it into the app to convert it.")
        Button("Copy all links") {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(files.map(\.url).joined(separator: "\n"), forType: .string)
        }
        .buttonStyle(.margin())
        ForEach(files.prefix(Self.maxLinkedFilesShown)) { file in
            if let destination = URL(string: file.url) {
                Link(destination: destination) {
                    Text(file.url)
                        .underline()
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .font(DS.TextStyle.body)
                .foregroundStyle(DS.Color.textPrimary)
                .help(file.url)
            }
        }
        if files.count > Self.maxLinkedFilesShown {
            Hint("…and \(files.count - Self.maxLinkedFilesShown) more (use “Copy all links”).")
        }
    }

    // MARK: Actions

    private func chooseSitemap() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.xml, .gzip]
        panel.prompt = "Choose"
        if panel.runModal() == .OK, let url = panel.url {
            sitemap = url.path
        }
    }

    private func chooseDestination() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose"
        panel.directoryURL = URL(fileURLWithPath: destinationPath, isDirectory: true)
        if panel.runModal() == .OK, let url = panel.url {
            destinationPath = url.path
        }
    }

    private func start() {
        errorMessage = nil
        result = nil
        isRunning = true
        let layout: WebImportLayout = layoutChoice == .single
            ? .singleFile(name: singleName.trimmingCharacters(in: .whitespaces))
            : .separateFiles
        let addresses = self.addresses
        let sitemap = self.sitemap.trimmingCharacters(in: .whitespaces)
        let renderScripts = self.renderScripts
        let destination = URL(fileURLWithPath: destinationPath, isDirectory: true)

        task = Task {
            do {
                let service = try ConversionService()
                let output = try await service.importWebsite(
                    addresses: addresses,
                    sitemap: sitemap.isEmpty ? nil : sitemap,
                    outputFolder: destination,
                    layout: layout,
                    renderScripts: renderScripts
                )
                await MainActor.run { result = output; isRunning = false }
            } catch is CancellationError {
                await MainActor.run { errorMessage = "Stopped."; isRunning = false }
            } catch {
                let stopped = Task.isCancelled
                await MainActor.run {
                    errorMessage = stopped ? "Stopped." : error.localizedDescription
                    isRunning = false
                }
            }
        }
    }
}
