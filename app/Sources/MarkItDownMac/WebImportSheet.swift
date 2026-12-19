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
        VStack(alignment: .leading, spacing: 16) {
            Text("Import a website")
                .font(.caprasimo(22))
                .foregroundStyle(DS.Color.text)

            Text("Connects to the internet, only to the addresses you give here. Everything else in this app stays offline.")
                .font(.system(size: 12))
                .foregroundStyle(DS.Color.neutral700)

            VStack(alignment: .leading, spacing: 6) {
                Text("Page addresses (one per line)")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(DS.Color.neutral700)
                TextEditor(text: $addressText)
                    .font(.system(size: 12, design: .monospaced))
                    .scrollContentBackground(.hidden)
                    .padding(6)
                    .frame(height: 90)
                    .background(RoundedRectangle(cornerRadius: 8).fill(DS.Color.neutral100))
                    .disabled(isRunning)
            }

            sitemapRow

            layoutPicker

            destinationRow

            VStack(alignment: .leading, spacing: 4) {
                Toggle("Build pages that need JavaScript (uses Chrome or Edge if installed)", isOn: $renderScripts)
                    .font(.system(size: 12))
                    .disabled(isRunning)
                Text("Some sites fill in their content only after loading. Those pages are opened in a hidden browser with a temporary profile, so the site's own scripts run and may contact the site's other servers.")
                    .font(.system(size: 11))
                    .foregroundStyle(DS.Color.neutral700)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if isRunning {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Importing…")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                }
            }

            if let errorMessage {
                Text(errorMessage)
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.accent700)
                    .textSelection(.enabled)
            }

            if let result {
                resultView(result)
            }

            Spacer(minLength: 0)

            HStack {
                Spacer()
                if isRunning {
                    Button("Stop") { task?.cancel() }
                        .buttonStyle(SecondaryPillButtonStyle())
                } else {
                    Button(result == nil ? "Cancel" : "Close") { dismiss() }
                        .buttonStyle(SecondaryPillButtonStyle())
                    Button("Import") { start() }
                        .buttonStyle(PrimaryPillButtonStyle())
                        .disabled(!canStart)
                }
            }
        }
        .padding(24)
        .frame(width: 560, height: 700)
        .background(Color.white)
        .onAppear { destinationPath = settings.defaultSaveLocationPath }
        .onDisappear { task?.cancel() }
    }

    // MARK: Inputs

    private var sitemapRow: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Sitemap (XML) – optional")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(DS.Color.neutral700)
            HStack(spacing: 10) {
                TextField("https://example.com/sitemap.xml or a file", text: $sitemap)
                    .textFieldStyle(.roundedBorder)
                    .disabled(isRunning)
                Button("Choose file…") { chooseSitemap() }
                    .buttonStyle(SecondaryPillButtonStyle())
                    .disabled(isRunning)
            }
        }
    }

    private var layoutPicker: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Save as")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(DS.Color.neutral700)
            Picker("Save as", selection: $layoutChoice) {
                Text("A separate file for each page").tag(LayoutChoice.separate)
                Text("One file for all pages").tag(LayoutChoice.single)
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()
            .disabled(isRunning)
            if layoutChoice == .single {
                HStack {
                    Text("File name")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                    TextField("site", text: $singleName)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 200)
                        .disabled(isRunning)
                    Text(".md")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                }
            }
        }
    }

    private var destinationRow: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Save into")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(DS.Color.neutral700)
            HStack(spacing: 10) {
                HStack(spacing: 8) {
                    Image(systemName: "folder.fill").foregroundStyle(DS.Color.accent)
                    Text(destinationPath)
                        .font(.system(size: 13))
                        .foregroundStyle(DS.Color.text)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(Capsule().fill(DS.Color.neutral100))
                Button("Choose…") { chooseDestination() }
                    .buttonStyle(SecondaryPillButtonStyle())
                    .disabled(isRunning)
            }
        }
    }

    // MARK: Result

    @ViewBuilder
    private func resultView(_ result: WebImportResult) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                Text("Saved \(result.written) page\(result.written == 1 ? "" : "s")"
                     + (result.failed > 0 ? ", \(result.failed) failed" : "")
                     + (result.skipped > 0 ? ", \(result.skipped) skipped" : ""))
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(DS.Color.text)

                Button("Show in Finder") {
                    NSWorkspace.shared.open(URL(fileURLWithPath: result.outDir, isDirectory: true))
                }
                .buttonStyle(SecondaryPillButtonStyle())

                ForEach(result.notes, id: \.self) { note in
                    Text(note).font(.system(size: 12)).foregroundStyle(DS.Color.accent700)
                }
                ForEach(result.pages.filter { $0.status != "ok" || !$0.note.isEmpty }) { page in
                    Text("\(page.url) – \(page.status == "ok" ? "saved" : page.status): \(page.note)")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.accent700)
                        .textSelection(.enabled)
                }

                if !result.linkedFiles.isEmpty {
                    linkedFilesView(result.linkedFiles)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(maxHeight: 220)
    }

    @ViewBuilder
    private func linkedFilesView(_ files: [WebImportResult.LinkedFile]) -> some View {
        Divider()
        HStack {
            Text("\(files.count) linked file\(files.count == 1 ? "" : "s") found (PDF, Office…) – not converted here")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(DS.Color.neutral700)
            Spacer()
            Button("Copy all links") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(files.map(\.url).joined(separator: "\n"), forType: .string)
            }
            .buttonStyle(SecondaryPillButtonStyle())
        }
        Text("Open a link to download the file, then drop it into the app to convert it.")
            .font(.system(size: 12))
            .foregroundStyle(DS.Color.neutral700)
        ForEach(files.prefix(Self.maxLinkedFilesShown)) { file in
            if let destination = URL(string: file.url) {
                Link(destination: destination) {
                    Text(file.url)
                        .font(.system(size: 12))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
        }
        if files.count > Self.maxLinkedFilesShown {
            Text("…and \(files.count - Self.maxLinkedFilesShown) more (use “Copy all links”).")
                .font(.system(size: 12))
                .foregroundStyle(DS.Color.neutral700)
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
