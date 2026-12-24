import SwiftUI
import AppKit
import UniformTypeIdentifiers

/// One file: its margin says what happened and which pages to check, and the
/// row beside it holds the name, the actions and every note in full.
struct FileCardView: View {
    @EnvironmentObject private var viewModel: ConversionViewModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let file: DroppedFile

    private var isExpanded: Bool {
        viewModel.expandedID == file.id
    }

    private var isFailed: Bool {
        if case .failed = file.status { return true }
        return false
    }

    private var isNeedsReview: Bool {
        if case .needsReview = file.status { return true }
        return false
    }

    /// The row's notes as plain text for the clipboard: the file name,
    /// then each validation warning or the full error message (the row
    /// itself cuts a long one short). `nil` when there are no notes.
    private var notesText: String? {
        let notes: [String]
        switch file.status {
        case .done(_, let warnings):
            notes = warnings
        case .needsReview(_, let warnings):
            notes = warnings.isEmpty ? ["This conversion needs review before use."] : warnings
        case .failed(let message):
            notes = [message]
        case .pending, .converting:
            notes = []
        }
        guard !notes.isEmpty else { return nil }
        return ([file.displayName] + notes).joined(separator: "\n\n")
    }

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            margin
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: DS.Space.m) {
                    fileName
                    actions
                }
                .frame(minHeight: DS.Size.controlSmall)
                details
                if isExpanded, let markdown {
                    preview(markdown)
                }
            }
            .padding(.vertical, DS.Space.m)
            .padding(.horizontal, DS.Space.l)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .marginColumn(status.background)
        .bottomDivider()
        .contextMenu {
            if let notes = notesText {
                Button("Copy notes") { copyToPasteboard(notes) }
            }
            if isFailed {
                Button("Retry") { viewModel.retry(file) }
            }
            if isNeedsReview {
                Button("Use Anyway") { viewModel.acceptReview(file) }
                Button("Retry") { viewModel.retry(file) }
            }
            if HelperFiles.isPDF(file.url) {
                Button("Add helper files (txt, html, xml)…") { chooseHelpers() }
                if !file.helpers.isEmpty {
                    Button("Convert helper files separately") { viewModel.separateHelpers(file) }
                }
            }
            Button("Remove", role: .destructive) { viewModel.remove(file) }
        }
    }

    /// The converted text, once there is one.
    private var markdown: String? {
        switch file.status {
        case .done(let markdown, _), .needsReview(let markdown, _): return markdown
        case .pending, .converting, .failed: return nil
        }
    }

    private var notes: [ConversionNote] {
        switch file.status {
        case .done(_, let warnings), .needsReview(_, let warnings): return ConversionNote.sorted(warnings)
        case .pending, .converting, .failed: return []
        }
    }

    // MARK: - Margin

    private var status: DS.StatusStyle {
        switch file.status {
        case .pending: return DS.Status.waiting
        case .converting: return DS.Status.converting
        case .done(_, let warnings): return warnings.isEmpty ? DS.Status.converted : DS.Status.notes
        case .needsReview: return DS.Status.review
        case .failed: return DS.Status.failed
        }
    }

    private var statusLabel: String {
        switch file.status {
        case .pending: return "Waiting"
        case .converting: return "Converting"
        case .done: return "Converted"
        case .needsReview: return "Needs review"
        case .failed: return "Failed"
        }
    }

    private var margin: some View {
        MarginCell(style: status, label: statusLabel) {
            if case .converting = file.status, let progress = file.progress {
                Text(progress.percentText).font(DS.TextStyle.figure)
            } else if let pages = MarginPages(notes) {
                Text(pages.unit).font(DS.TextStyle.caption)
                Text(pages.first)
                    .font(pages.first.count > 5 ? DS.TextStyle.figureCompact : DS.TextStyle.figure)
                    .lineLimit(1)
                if pages.others > 0 {
                    Text("+\(pages.others) more").font(DS.TextStyle.caption)
                }
            } else if !notes.isEmpty {
                Text("\(notes.count) note\(notes.count == 1 ? "" : "s")").font(DS.TextStyle.caption)
            }
        }
    }

    // MARK: - Row

    /// One `Text` for the whole name: shortening in the middle then keeps the
    /// extension, and Hebrew and English stay in the right order.
    private var fileName: some View {
        Text(file.displayName)
            .font(DS.TextStyle.heading)
            .foregroundStyle(DS.Color.textPrimary)
            .lineLimit(1)
            .truncationMode(.middle)
            .frame(maxWidth: .infinity, alignment: .leading)
            .help(file.displayName)
    }

    @ViewBuilder
    private var details: some View {
        VStack(alignment: .leading, spacing: DS.Space.xxs) {
            if !file.helpers.isEmpty {
                secondary("Helper files: " + file.helpers.map { DroppedFile.isolated($0.lastPathComponent) }.joined(separator: ", "))
            }

            switch file.status {
            case .pending:
                EmptyView()
            case .converting:
                if let progress = file.progress {
                    secondary([progress.stageText, progress.timeLeftText].compactMap { $0 }.joined(separator: " · "))
                        .monospacedDigit()
                }
                ProgressLine(fraction: file.progress?.fraction)
                    .padding(.top, DS.Space.s - DS.Space.xxs)
            case .done(let markdown, _), .needsReview(let markdown, _):
                secondary(DroppedFile.metaLine(fileTypeLabel: file.fileTypeLabel, markdown: markdown))
                // Shown on every converted file, so "not checked" is never
                // mistaken for "checked and complete".
                if let completeness = file.completeness {
                    secondary(completeness)
                }
                noteList
            case .failed(let message):
                Text(message)
                    .font(DS.TextStyle.body)
                    .foregroundStyle(DS.Color.textPrimary)
                    .lineLimit(4)
                    .help(message)
                    .textSelection(.enabled)
            }
        }
        .padding(.top, DS.Space.xxs)
    }

    private func secondary(_ text: String) -> some View {
        Text(text)
            .font(DS.TextStyle.body)
            .foregroundStyle(DS.Color.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }

    /// Every note in full, so nothing worth checking hides behind a tooltip.
    @ViewBuilder
    private var noteList: some View {
        if isNeedsReview && notes.isEmpty {
            noteView(symbol: "exclamationmark.triangle", heading: "Content warning",
                     text: "This conversion needs review before use.")
        }
        ForEach(Array(notes.enumerated()), id: \.offset) { _, note in
            noteView(symbol: note.isLayout ? "text.alignleft" : "exclamationmark.triangle",
                     heading: note.isLayout ? "Layout note" : "Content warning",
                     text: note.text)
        }
    }

    private func noteView(symbol: String, heading: String, text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: DS.Space.s) {
            Image(systemName: symbol)
                .font(.system(size: 13, weight: .medium))
                .frame(width: DS.Size.icon)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 0) {
                Text(heading).font(DS.TextStyle.bodyStrong)
                Text(text)
                    .font(DS.TextStyle.body)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .foregroundStyle(DS.Color.textPrimary)
        .padding(.top, DS.Space.s - DS.Space.xxs)
    }

    /// For helper files whose name does not show which PDF they belong to.
    private func chooseHelpers() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.plainText, .html, .xml]
        panel.prompt = "Add"
        panel.message = "Choose text, HTML or XML versions of this PDF"
        if panel.runModal() == .OK {
            viewModel.addHelpers(panel.urls.filter(HelperFiles.isHelper), to: file.id)
        }
    }

    // MARK: - Buttons

    private var actions: some View {
        HStack(spacing: DS.Space.s) {
            if isNeedsReview || isFailed {
                Button("Retry") { viewModel.retry(file) }
                    .buttonStyle(.margin(small: true))
            }
            if isNeedsReview {
                Button("Use Anyway") { viewModel.acceptReview(file) }
                    .buttonStyle(.margin(small: true))
                    .help("Treat this file as converted. Its warnings stay visible.")
            }
            if let notes = notesText {
                IconButton(label: "Copy notes", symbol: "text.bubble", small: true) {
                    copyToPasteboard(notes)
                }
            }
            if let markdown {
                IconButton(label: "Copy Markdown", symbol: "doc.on.doc", small: true) {
                    copyToPasteboard(markdown)
                }
                if !isNeedsReview {
                    IconButton(label: "Save As…", symbol: "square.and.arrow.down", small: true) {
                        save(markdown: markdown)
                    }
                }
                IconButton(label: isExpanded ? "Hide Markdown preview" : "Show Markdown preview",
                           symbol: isExpanded ? "chevron.up" : "chevron.down", small: true) {
                    withAnimation(DS.Motion.standard(reduceMotion: reduceMotion)) {
                        viewModel.toggleExpanded(file)
                    }
                }
            }
        }
    }

    private func preview(_ markdown: String) -> some View {
        MarkdownPreview(markdown: markdown)
            .frame(height: DS.Size.preview)
            .background(DS.Color.backgroundCode)
            .clipShape(RoundedRectangle(cornerRadius: DS.Radius.panel))
            .padding(.top, DS.Space.m)
    }

    // MARK: - Actions

    private func copyToPasteboard(_ markdown: String) {
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(markdown, forType: .string)
    }

    /// "Save As…": for a document with pictures the user is asked first whether
    /// to save the Markdown alone or with its pictures in a folder beside it.
    private func save(markdown: String) {
        let pictures = file.imageCount ?? 0
        guard pictures > 0 else {
            saveAs(markdown: markdown, suggestedName: file.suggestedMarkdownFilename)
            return
        }
        let alert = NSAlert()
        alert.messageText = "This document has \(pictures) picture\(pictures == 1 ? "" : "s")"
        alert.informativeText = "Save the Markdown alone, or with the pictures in a folder beside it? The Markdown links to each picture."
        alert.addButton(withTitle: "With pictures")
        alert.addButton(withTitle: "Markdown only")
        alert.addButton(withTitle: "Cancel")
        switch alert.runModal() {
        case .alertFirstButtonReturn:
            saveWithPictures(markdown: markdown)
        case .alertSecondButtonReturn:
            saveAs(markdown: markdown, suggestedName: file.suggestedMarkdownFilename)
        default:
            break
        }
    }

    private func saveWithPictures(markdown: String) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = file.suggestedMarkdownFilename
        panel.allowedContentTypes = [.text]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        let folderName = url.deletingPathExtension().lastPathComponent + "_images"
        let folder = url.deletingLastPathComponent().appendingPathComponent(folderName)
        let source = file.url
        Task {
            do {
                let text = try await viewModel.exportImages(of: source, to: folder, markdown: markdown)
                try text.write(to: url, atomically: true, encoding: .utf8)
            } catch {
                let failure = NSAlert()
                failure.messageText = "The pictures could not be saved"
                failure.informativeText = error.localizedDescription
                failure.runModal()
            }
        }
    }

    private func saveAs(markdown: String, suggestedName: String) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedName
        panel.allowedContentTypes = [.text]
        if panel.runModal() == .OK, let url = panel.url {
            try? markdown.write(to: url, atomically: true, encoding: .utf8)
        }
    }
}
