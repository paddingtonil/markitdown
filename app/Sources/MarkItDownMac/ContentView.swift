import SwiftUI
import UniformTypeIdentifiers
import AppKit

@MainActor
final class ConversionViewModel: ObservableObject {
    @Published var files: [DroppedFile] = []
    @Published var expandedID: DroppedFile.ID?
    @Published var isDropTargeted: Bool = false
    @Published var serviceUnavailableMessage: String?
    @Published var showSaveAllSheet: Bool = false
    @Published var showWebImportSheet: Bool = false

    private var service: ConversionService?

    /// Files waiting for their turn, oldest first. Conversions run one at a
    /// time: each is its own Python process, and a PDF routed to docling
    /// loads its layout and OCR models into that process, so starting one
    /// per dropped file at once multiplied both memory and CPU load.
    private var waitingIDs: [DroppedFile.ID] = []
    /// The conversion in progress, if any -- kept so removing its card can
    /// stop it instead of leaving the queue waiting on an unwanted result.
    private var current: (id: DroppedFile.ID, task: Task<Void, Never>)?

    init() {
        do {
            service = try ConversionService()
        } catch {
            serviceUnavailableMessage = error.localizedDescription
        }
    }

    /// Restores any previously persisted `.done` files (see
    /// `QueuePersistence`), when "Clear the queue on quit" is off. Called
    /// once at launch; a no-op if the queue already has files.
    func loadPersistedQueue() {
        guard files.isEmpty else { return }
        let restored = QueuePersistence.load()
        guard !restored.isEmpty else { return }
        files.append(contentsOf: restored)
    }

    func addFiles(_ urls: [URL]) {
        for url in Self.expandFolders(urls) {
            let file = DroppedFile(url: url)
            files.append(file)
            enqueue(file.id)
        }
    }

    /// Replaces every folder in `urls` with the files inside it, at any
    /// depth, so a dropped folder converts like its contents were dropped
    /// one by one. Plain files pass through untouched, even when
    /// `shouldConvert` would reject them: naming a file explicitly is the
    /// user's call, whereas a folder's contents are only guessed at.
    /// Within a folder the order is stable (Finder-style name order).
    static func expandFolders(_ urls: [URL]) -> [URL] {
        let fm = FileManager.default
        var result: [URL] = []
        for url in urls {
            var isDirectory: ObjCBool = false
            let exists = fm.fileExists(atPath: url.path, isDirectory: &isDirectory)
            // A package (e.g. a .pages bundle) is a folder on disk but a
            // single document to the user, so it is not opened up. Decided
            // by extension, not by the system's package flag: in the app
            // that flag was seen to treat an ordinary folder with an odd
            // extension (`name.gqet`) as a package, so it was never opened.
            let isPlainFolder = exists && isDirectory.boolValue
                && !packageExtensions.contains(url.pathExtension.lowercased())
            guard isPlainFolder else {
                result.append(url)
                continue
            }
            let enumerator = fm.enumerator(
                at: url,
                includingPropertiesForKeys: [.isRegularFileKey, .isPackageKey],
                options: [.skipsHiddenFiles, .skipsPackageDescendants]
            )
            var inside: [URL] = []
            while let child = enumerator?.nextObject() as? URL {
                let values = try? child.resourceValues(forKeys: [.isRegularFileKey, .isPackageKey])
                // A package (a .pages or .key bundle) counts as one document.
                let isDocument = values?.isRegularFile == true || values?.isPackage == true
                if isDocument && shouldConvert(child) {
                    inside.append(child)
                }
            }
            inside.sort { $0.path.localizedStandardCompare($1.path) == .orderedAscending }
            result.append(contentsOf: inside)
        }
        return result
    }

    /// Decides whether a file found *inside a dropped folder* gets queued.
    /// Hidden files (.DS_Store and the like) are already skipped before
    /// this is called.
    private static func shouldConvert(_ url: URL) -> Bool {
        folderExtensions.contains(url.pathExtension.lowercased())
    }

    /// Folder extensions that mark a single document, not a folder to open.
    private static let packageExtensions: Set<String> = [
        "pages", "key", "numbers", "rtfd", "app", "bundle", "framework", "xcodeproj"
    ]

    /// The document types a folder drop picks up: Word, PDF, HTML and
    /// PowerPoint. Anything else in the folder is left out; drop such a
    /// file by itself to convert it anyway. Pages and Keynote are not
    /// here because the engine cannot read them.
    private static let folderExtensions: Set<String> = [
        "docx", "pdf", "html", "htm", "pptx"
    ]

    private func index(of id: DroppedFile.ID) -> Int? {
        files.firstIndex { $0.id == id }
    }

    private func enqueue(_ id: DroppedFile.ID) {
        guard service != nil else {
            update(id, status: .failed(serviceUnavailableMessage ?? "Python runtime unavailable."))
            return
        }
        guard current?.id != id, !waitingIDs.contains(id) else { return }
        // A folder that reaches here is a document package (.pages, .key,
        // .rtfd...), since plain folders were already opened by
        // `expandFolders`. The converter reads files only and would fail
        // with the opaque "Is a directory"; say what it is instead.
        if let idx = index(of: id),
           (try? files[idx].url.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true {
            update(id, status: .failed("\"\(files[idx].displayName)\" is a document package (like a Pages or Keynote file), not a single file, and can't be converted. Export it to .docx, .pptx or .pdf first."))
            return
        }
        update(id, status: .pending)
        waitingIDs.append(id)
        startNextIfIdle()
    }

    private func startNextIfIdle() {
        guard current == nil, let service else { return }
        while !waitingIDs.isEmpty {
            let id = waitingIDs.removeFirst()
            // Skips a file whose card was removed while it waited.
            guard let idx = index(of: id) else { continue }
            let url = files[idx].url
            update(id, status: .converting)
            let task = Task {
                do {
                    let output = try await service.convert(fileURL: url)
                    setCompleteness(id, output.completeness)
                    setImageCount(id, output.imageCount)
                    if output.needsConfirmation {
                        update(id, status: .needsReview(markdown: output.markdown, warnings: output.warnings))
                    } else {
                        update(id, status: .done(markdown: output.markdown, warnings: output.warnings))
                    }
                } catch {
                    update(id, status: .failed(error.localizedDescription))
                }
                current = nil
                startNextIfIdle()
            }
            current = (id, task)
            return
        }
    }

    private func update(_ id: DroppedFile.ID, status: DroppedFile.Status) {
        guard let idx = index(of: id) else { return }
        files[idx].status = status
    }

    private func setCompleteness(_ id: DroppedFile.ID, _ note: String?) {
        guard let idx = index(of: id) else { return }
        files[idx].completeness = note
    }

    /// Saves the pictures of `source` into `folder`; returns `markdown` with links to them.
    func exportImages(of source: URL, to folder: URL, markdown: String) async throws -> String {
        guard let service else {
            throw ConversionError.launchFailed(serviceUnavailableMessage ?? "Python runtime unavailable.")
        }
        return try await service.exportImages(fileURL: source, folder: folder, markdown: markdown)
    }

    private func setImageCount(_ id: DroppedFile.ID, _ count: Int?) {
        guard let idx = index(of: id) else { return }
        files[idx].imageCount = count
    }

    func retry(_ file: DroppedFile) {
        enqueue(file.id)
    }

    /// The user has reviewed a `.needsReview` file's content and wants to
    /// treat it as a normal conversion (make it eligible for "Save all",
    /// have it persist across launches, etc.) despite the validation
    /// warning. Promotes it to `.done` in place.
    func acceptReview(_ file: DroppedFile) {
        guard case .needsReview(let markdown, let warnings) = file.status else { return }
        update(file.id, status: .done(markdown: markdown, warnings: warnings))
    }

    func remove(_ file: DroppedFile) {
        files.removeAll { $0.id == file.id }
        waitingIDs.removeAll { $0 == file.id }
        if current?.id == file.id {
            // Stops the Python process; the task then clears `current` and
            // starts the next file.
            current?.task.cancel()
        }
        if expandedID == file.id {
            expandedID = nil
        }
    }

    /// Empties the whole queue: stops the running conversion, drops the
    /// waiting ones, and deletes the saved snapshot so the files don't come
    /// back at the next launch or window reopen.
    func clearAll() {
        waitingIDs.removeAll()
        current?.task.cancel()
        files.removeAll()
        expandedID = nil
        QueuePersistence.clear()
    }

    /// Tapping a collapsed converted card expands it in place; tapping the
    /// open one collapses it back. Only one card is expanded at a time.
    /// Works for `.needsReview` too, since the user needs to see the
    /// content to decide whether to accept it.
    func toggleExpanded(_ file: DroppedFile) {
        switch file.status {
        case .done, .needsReview:
            expandedID = (expandedID == file.id) ? nil : file.id
        default:
            return
        }
    }

    var doneFiles: [DroppedFile] {
        files.filter {
            if case .done = $0.status { return true }
            return false
        }
    }
}

struct ContentView: View {
    @EnvironmentObject private var viewModel: ConversionViewModel
    @EnvironmentObject private var settings: AppSettings
    @State private var showClearConfirmation = false

    var body: some View {
        ZStack {
            DS.Color.bg

            VStack(spacing: 0) {
                if let message = viewModel.serviceUnavailableMessage {
                    Text(message)
                        .font(.system(size: 12))
                        .foregroundStyle(.white)
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(DS.Color.accent900)
                }

                Group {
                    if viewModel.files.isEmpty {
                        EmptyStateView(
                            onChooseFile: chooseFile,
                            onImportWebsite: { viewModel.showWebImportSheet = true }
                        )
                    } else {
                        FileStreamView(onChooseFile: chooseFile)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            // Whole-window drop feedback: a subtle accent-tinted border/
            // overlay while a drag is over the window. The design doesn't
            // specify an exact hover treatment, so this is a light,
            // unobtrusive cue rather than a dedicated drop-zone rectangle.
            if viewModel.isDropTargeted {
                RoundedRectangle(cornerRadius: 0)
                    .fill(DS.Color.accent.opacity(0.05))
                    .overlay(
                        RoundedRectangle(cornerRadius: 0)
                            .strokeBorder(DS.Color.accent, lineWidth: 3)
                    )
                    .allowsHitTesting(false)
                    .ignoresSafeArea()
            }
        }
        .frame(minWidth: 760, minHeight: 560)
        // The whole window is the drop target, per the design principle
        // ("no dedicated drop zone rectangle") — attached at the root,
        // not on a small sub-view.
        .onDrop(of: [UTType.fileURL], isTargeted: $viewModel.isDropTargeted) { providers in
            handleDrop(providers: providers)
        }
        .toolbarBackground(DS.Color.neutral200, for: .windowToolbar)
        .toolbarBackground(.visible, for: .windowToolbar)
        .toolbar {
            ToolbarItem(placement: .navigation) {
                if !viewModel.files.isEmpty {
                    FileCountLabel(files: viewModel.files)
                }
            }
            .withoutSystemBackground()

            // One item holding all the buttons, so their order and spacing
            // are ours. Settings is last so it stays put when the other two
            // appear.
            ToolbarItem(placement: .primaryAction) {
                HStack(spacing: 8) {
                    if !viewModel.files.isEmpty {
                        Button {
                            viewModel.showSaveAllSheet = true
                        } label: {
                            Label("Save all", systemImage: "square.and.arrow.down")
                        }
                        .buttonStyle(ToolbarPillButtonStyle(prominent: true))
                        .disabled(viewModel.doneFiles.isEmpty)
                        .help("Save all converted files")

                        Button {
                            showClearConfirmation = true
                        } label: {
                            Label("Clear history", systemImage: "trash")
                        }
                        .buttonStyle(ToolbarPillButtonStyle())
                        .help("Remove all files from the list")
                    }

                    Button {
                        openSettings()
                    } label: {
                        Label("Settings", systemImage: "gearshape")
                    }
                    .buttonStyle(ToolbarPillButtonStyle())
                    .help("Open Settings")
                }
            }
            .withoutSystemBackground()
        }
        .confirmationDialog(
            "Clear all files from the list?",
            isPresented: $showClearConfirmation,
            titleVisibility: .visible
        ) {
            Button("Clear history", role: .destructive) { viewModel.clearAll() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Converted Markdown that you haven't saved will be lost.")
        }
        .sheet(isPresented: $viewModel.showSaveAllSheet) {
            SaveAllSheet()
        }
        .sheet(isPresented: $viewModel.showWebImportSheet) {
            WebImportSheet()
        }
    }

    private func handleDrop(providers: [NSItemProvider]) -> Bool {
        guard !providers.isEmpty else { return false }
        for provider in providers {
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                guard let url else { return }
                DispatchQueue.main.async {
                    viewModel.addFiles([url])
                }
            }
        }
        return true
    }

    private func chooseFile() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.prompt = "Convert"
        if panel.runModal() == .OK {
            viewModel.addFiles(panel.urls)
        }
    }

    /// Opens the app's Settings scene. `SettingsLink` requires macOS 14+
    /// and this project targets macOS 13, so this triggers the same
    /// target/action pair already wired up on the app menu's "Settings…"
    /// item (which SwiftUI's `Settings { }` scene installs automatically) —
    /// more robust than guessing the private `showSettingsWindow:`
    /// selector directly, which was unreliable in testing.
    private func openSettings() {
        NSApp.activate(ignoringOtherApps: true)
        if let settingsItem = NSApp.mainMenu?.items.first?.submenu?.items.first(where: {
            $0.title.contains("Settings") || $0.title.contains("Preferences")
        }), let action = settingsItem.action {
            NSApp.sendAction(action, to: settingsItem.target, from: settingsItem)
        } else {
            // Fallback for the unlikely case the menu item can't be found.
            NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
        }
    }
}

/// The file-queue state: a scrollable single column of cards, generous
/// padding, plus a "drop more files" strip reinforcing that the whole
/// window (not just this strip) accepts drops.
private struct FileStreamView: View {
    @EnvironmentObject private var viewModel: ConversionViewModel
    let onChooseFile: () -> Void

    var body: some View {
        GeometryReader { proxy in
            let horizontalPadding = min(max(proxy.size.width * 0.08, 24), 64)

            ScrollView {
                VStack(spacing: 16) {
                    ForEach(viewModel.files) { file in
                        FileCardView(file: file)
                    }

                    dropMoreStrip
                }
                .padding(.horizontal, horizontalPadding)
                .padding(.top, 28)
                .padding(.bottom, 40)
            }
        }
    }

    private var dropMoreStrip: some View {
        Text("+ Drop more files anywhere")
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(DS.Color.accent700)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 14)
            .background(
                Capsule()
                    .strokeBorder(DS.Color.neutral300, style: StrokeStyle(lineWidth: 1.5, dash: [5, 4]))
            )
            .padding(.top, 4)
    }
}
