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

    /// Queues `urls`. A txt, html or xml file named like a PDF that comes with
    /// it, or that is already in the list, joins that PDF's card instead of
    /// getting its own (see `HelperFiles`).
    func addFiles(_ urls: [URL]) {
        let all = Self.expandFolders(urls)
        let newPDFs = all.filter(HelperFiles.isPDF)
        var helpers: [URL: [URL]] = [:]
        var documents: [URL] = []
        for url in all {
            if let pdf = HelperFiles.pdf(for: url, among: newPDFs) {
                helpers[pdf, default: []].append(url)
            } else if let pdf = HelperFiles.pdf(for: url, among: files.map(\.url)),
                      let idx = files.firstIndex(where: { $0.url == pdf }) {
                addHelpers([url], to: files[idx].id)
            } else {
                documents.append(url)
            }
        }
        for url in documents {
            let file = DroppedFile(url: url, helpers: helpers[url] ?? [])
            files.append(file)
            enqueue(file.id)
        }
    }

    /// Adds helper files to a PDF's card and converts it again with them.
    func addHelpers(_ urls: [URL], to id: DroppedFile.ID) {
        guard let idx = index(of: id) else { return }
        let new = urls.filter { !files[idx].helpers.contains($0) }
        guard !new.isEmpty else { return }
        files[idx].helpers += new
        convertAgain(id)
    }

    /// Takes the helper files off a PDF's card and queues each as its own document.
    func separateHelpers(_ file: DroppedFile) {
        guard let idx = index(of: file.id), !files[idx].helpers.isEmpty else { return }
        let helpers = files[idx].helpers
        files[idx].helpers = []
        convertAgain(file.id)
        for url in helpers {
            let document = DroppedFile(url: url)
            files.append(document)
            enqueue(document.id)
        }
    }

    /// A conversion that is running with the old helper files is stopped; its
    /// task sees that they changed and queues the file again.
    private func convertAgain(_ id: DroppedFile.ID) {
        if let current, current.id == id {
            current.task.cancel()
        } else {
            enqueue(id)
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
            var helpers: [URL] = []
            while let child = enumerator?.nextObject() as? URL {
                let values = try? child.resourceValues(forKeys: [.isRegularFileKey, .isPackageKey])
                // A package (a .pages or .key bundle) counts as one document.
                let isDocument = values?.isRegularFile == true || values?.isPackage == true
                if isDocument && shouldConvert(child) {
                    inside.append(child)
                } else if isDocument && HelperFiles.isHelper(child) {
                    helpers.append(child)
                }
            }
            // Text and XML files in a folder count only beside their PDF.
            let pdfs = inside.filter(HelperFiles.isPDF)
            inside += helpers.filter { HelperFiles.pdf(for: $0, among: pdfs) != nil }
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
            let helpers = files[idx].helpers
            update(id, status: .converting)
            let task = Task {
                do {
                    let output = try await service.convert(fileURL: url, helpers: helpers) { progress in
                        Task { @MainActor in self.setProgress(id, progress) }
                    }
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
                if let idx = index(of: id), files[idx].helpers != helpers {
                    enqueue(id)
                }
                startNextIfIdle()
            }
            current = (id, task)
            return
        }
    }

    private func update(_ id: DroppedFile.ID, status: DroppedFile.Status) {
        guard let idx = index(of: id) else { return }
        files[idx].status = status
        files[idx].progress = nil
    }

    /// Reports hop threads one by one, so one can arrive after a newer one or
    /// after the result: only a running conversion moves, and only forwards.
    private func setProgress(_ id: DroppedFile.ID, _ progress: ConversionProgress) {
        guard let idx = index(of: id), files[idx].status == .converting,
              progress.fraction >= files[idx].progress?.fraction ?? 0
        else { return }
        files[idx].progress = progress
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
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showClearConfirmation = false
    @State private var isErrorDismissed = false

    var body: some View {
        ZStack {
            DS.Color.backgroundWindow

            VStack(spacing: 0) {
                StrongLine()

                if let message = viewModel.serviceUnavailableMessage, !isErrorDismissed {
                    ErrorBanner(message: message) {
                        withAnimation(DS.Motion.standard(reduceMotion: reduceMotion)) {
                            isErrorDismissed = true
                        }
                    }
                }

                Group {
                    if viewModel.files.isEmpty {
                        EmptyStateView(
                            isReady: viewModel.serviceUnavailableMessage == nil,
                            onChooseFile: chooseFile,
                            onImportWebsite: { viewModel.showWebImportSheet = true }
                        )
                    } else {
                        FileStreamView()
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            // The whole window accepts drops, so the cue covers all of it.
            if viewModel.isDropTargeted {
                DropHighlight()
                    .transition(.opacity)
            }
        }
        .animation(DS.Motion.fast(reduceMotion: reduceMotion), value: viewModel.isDropTargeted)
        .frame(minWidth: 760, minHeight: 560)
        // The whole window is the drop target, per the design principle
        // ("no dedicated drop zone rectangle") — attached at the root,
        // not on a small sub-view.
        .onDrop(of: [UTType.fileURL], isTargeted: $viewModel.isDropTargeted) { providers in
            handleDrop(providers: providers)
        }
        .toolbarBackground(DS.Color.backgroundWindow, for: .windowToolbar)
        .toolbarBackground(.visible, for: .windowToolbar)
        .toolbar {
            ToolbarItem(placement: .navigation) {
                FileCountLabel(files: viewModel.files)
            }
            .withoutSystemBackground()

            TitleBarSpacer()

            // One item holding all the buttons, so their order and spacing are ours.
            ToolbarItem(placement: .primaryAction) {
                HStack(spacing: DS.Space.s) {
                    Button {
                        viewModel.showSaveAllSheet = true
                    } label: {
                        Label("Save all", systemImage: "square.and.arrow.down")
                            .labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(.margin(.primary))
                    .disabled(viewModel.doneFiles.isEmpty)
                    .help("Save all converted files")

                    IconButton(label: "Clear history", symbol: "trash") {
                        showClearConfirmation = true
                    }
                    .disabled(viewModel.files.isEmpty)

                    IconButton(label: "Settings", symbol: "gearshape") { openSettings() }
                }
                .padding(.trailing, DS.Space.s)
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
        // The files are added together, once all of them have arrived, so a PDF
        // and its helper files find each other whatever order they load in.
        let group = DispatchGroup()
        let dropped = DroppedURLs(count: providers.count)
        for (position, provider) in providers.enumerated() {
            group.enter()
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                dropped.set(url, at: position)
                group.leave()
            }
        }
        group.notify(queue: .main) {
            viewModel.addFiles(dropped.urls)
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

/// The addresses of one drop, in the order of the drop; each arrives on a
/// background queue.
private final class DroppedURLs: @unchecked Sendable {
    private var values: [URL?]
    private let lock = NSLock()

    init(count: Int) {
        values = Array(repeating: nil, count: count)
    }

    func set(_ url: URL?, at position: Int) {
        lock.lock()
        values[position] = url
        lock.unlock()
    }

    var urls: [URL] {
        lock.lock()
        defer { lock.unlock() }
        return values.compactMap { $0 }
    }
}

/// The files, one row each, on a single sheet with the margin running down it.
private struct FileStreamView: View {
    @EnvironmentObject private var viewModel: ConversionViewModel

    var body: some View {
        ScrollView {
            VStack(spacing: 0) {
                ForEach(viewModel.files) { file in
                    FileCardView(file: file)
                }

                Text("+ Drop more files anywhere")
                    .font(DS.TextStyle.bodyStrong)
                    .foregroundStyle(DS.Color.textSecondary)
                    .padding(.vertical, DS.Space.m)
                    .padding(.leading, DS.Size.margin + DS.Space.l)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .marginColumn()
    }
}

/// Covers the window while files are dragged over it.
private struct DropHighlight: View {
    var body: some View {
        ZStack {
            DS.Color.backgroundControlHover
            RoundedRectangle(cornerRadius: DS.Radius.panel)
                .strokeBorder(DS.Color.borderStrong,
                              style: StrokeStyle(lineWidth: DS.Stroke.focus, dash: [DS.Space.s, DS.Space.s]))
                .padding(DS.Space.l)
            VStack(spacing: DS.Space.m) {
                Image(systemName: "square.and.arrow.down").font(.system(size: 22, weight: .medium))
                Text("Drop to convert").font(DS.TextStyle.title)
            }
            .foregroundStyle(DS.Color.textPrimary)
        }
        .allowsHitTesting(false)
        .onAppear { announce("Drop to convert") }
    }
}

/// A problem with the app itself, above the files.
private struct ErrorBanner: View {
    let message: String
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            MarginCell(style: DS.Status.failed, label: "Error") { EmptyView() }
            HStack(alignment: .top, spacing: DS.Space.m) {
                Text(message)
                    .font(DS.TextStyle.body)
                    .foregroundStyle(DS.Color.textPrimary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, minHeight: DS.Size.controlSmall, alignment: .leading)
                IconButton(label: "Dismiss error", symbol: "xmark", small: true, action: dismiss)
            }
            .padding(.vertical, DS.Space.m)
            .padding(.horizontal, DS.Space.l)
        }
        .marginColumn(DS.Status.failed.background)
        .bottomDivider()
        .onAppear { announce(message) }
    }
}
