import SwiftUI
import AppKit
import UniformTypeIdentifiers

/// A single card in the file stream. Renders one of four visual states
/// (converted/collapsed, converted/expanded, converting, failed) depending
/// on the file's `DroppedFile.Status`, matching the "Direction 1c" spec.
struct FileCardView: View {
    @EnvironmentObject private var viewModel: ConversionViewModel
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

    /// The card's notes as plain text for the clipboard: the file name,
    /// then each validation warning or the full error message (the card
    /// itself cuts a long one short). `nil` when the card has no notes.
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

    @ViewBuilder
    private var copyNotesButton: some View {
        if let notes = notesText {
            Button {
                copyToPasteboard(notes)
            } label: {
                Image(systemName: "text.bubble")
            }
            .buttonStyle(CircularIconButtonStyle())
            .help("Copy notes")
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            if isExpanded {
                switch file.status {
                case .done(let markdown, _), .needsReview(let markdown, _):
                    expandedPanel(markdown)
                default:
                    EmptyView()
                }
            }
        }
        .padding(.vertical, 14)
        .padding(.horizontal, 22)
        .background(
            RoundedRectangle(cornerRadius: DS.Radius.lg, style: .continuous)
                .fill(Color.white)
        )
        .overlay(
            RoundedRectangle(cornerRadius: DS.Radius.lg, style: .continuous)
                .strokeBorder((isFailed || isNeedsReview) ? DS.Color.accent300 : Color.clear, lineWidth: 1.5)
        )
        .shadow(color: Color.black.opacity(0.08), radius: 14, x: 0, y: 4)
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

    // MARK: - Header row (present in every state)

    @ViewBuilder
    private var header: some View {
        HStack(spacing: 14) {
            leadingIcon

            titleAndMeta
                .contentShape(Rectangle())
                .onTapGesture {
                    viewModel.toggleExpanded(file)
                }

            Spacer(minLength: 8)

            trailing
        }
    }

    @ViewBuilder
    private var titleAndMeta: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(file.displayName)
                .font(.system(size: 15, weight: .bold))
                .foregroundStyle(DS.Color.text)
                .lineLimit(1)
                .truncationMode(.middle)

            if !file.helpers.isEmpty {
                Text("Helper files: " + file.helpers.map(\.lastPathComponent).joined(separator: ", "))
                    .font(.system(size: 11))
                    .foregroundStyle(DS.Color.neutral700)
                    .lineLimit(2)
                    .truncationMode(.middle)
            }

            switch file.status {
            case .pending:
                Text("Waiting to convert…")
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.neutral700)
            case .converting:
                if let progress = file.progress {
                    progressLines(progress)
                } else {
                    IndeterminateBar()
                        .frame(height: 4)
                        .frame(maxWidth: 220)
                }
            case .done(let markdown, let warnings):
                Text(DroppedFile.metaLine(fileTypeLabel: file.fileTypeLabel, markdown: markdown))
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.neutral700)
                completenessLine
                warningList(warnings, color: DS.Color.accent700)
            case .needsReview(let markdown, let warnings):
                Text(DroppedFile.metaLine(fileTypeLabel: file.fileTypeLabel, markdown: markdown))
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.neutral700)
                completenessLine
                warningList(
                    warnings.isEmpty ? ["This conversion needs review before use."] : warnings,
                    color: DS.Color.accent900
                )
            case .failed(let message):
                Text(message)
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.accent900)
                    .lineLimit(2)
                    .textSelection(.enabled)
            }
        }
    }

    /// The bar, the percentage and the time left, over what is being done.
    private func progressLines(_ progress: ConversionProgress) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                ProgressBar(fraction: progress.fraction)
                    .frame(height: 6)
                    .frame(maxWidth: 220)
                Text(progress.percentText)
                    .font(.system(size: 12, weight: .semibold).monospacedDigit())
                    .foregroundStyle(DS.Color.accent700)
                    .fixedSize()
                if let timeLeft = progress.timeLeftText {
                    Text(timeLeft)
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                        .lineLimit(1)
                }
            }
            Text(progress.stageText)
                .font(.system(size: 11).monospacedDigit())
                .foregroundStyle(DS.Color.neutral700)
                .lineLimit(1)
        }
        .padding(.top, 2)
        .accessibilityElement(children: .combine)
    }

    /// Whether the source's words arrived. Shown on every converted card, so
    /// "not checked" is never mistaken for "checked and complete".
    @ViewBuilder
    private var completenessLine: some View {
        if let note = file.completeness {
            Text(note)
                .font(.system(size: 11))
                .foregroundStyle(DS.Color.neutral700)
                .textSelection(.enabled)
        }
    }

    /// A note about how the page was laid out (tables split in the wrong
    /// places, messy formatting) rather than about missing or wrong text: the
    /// words are there, so it gets a layout icon, not a warning triangle.
    /// Matches the engine's wording in `_validate` (convert_driver.py).
    private static func isLayoutNote(_ warning: String) -> Bool {
        warning.contains("table rows are almost empty")
            || warning.hasPrefix("The layout of the text is not clean")
    }

    /// Every validation note, one under another, so the pages a note names
    /// (e.g. "Found on pages 17-19") are on the card and not behind a
    /// tooltip. Each wraps to at most three lines; the full text is still
    /// the tooltip.
    @ViewBuilder
    private func warningList(_ warnings: [String], color: Color) -> some View {
        if !warnings.isEmpty {
            VStack(alignment: .leading, spacing: 3) {
                ForEach(Array(warnings.enumerated()), id: \.offset) { _, warning in
                    HStack(alignment: .firstTextBaseline, spacing: 4) {
                        Image(systemName: Self.isLayoutNote(warning)
                              ? "rectangle.split.3x3"
                              : "exclamationmark.triangle.fill")
                            .font(.system(size: 9))
                        Text(warning)
                            .lineLimit(3)
                            .truncationMode(.tail)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(color)
            .textSelection(.enabled)
            .help(warnings.joined(separator: "\n\n"))
        }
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

    // MARK: - Leading icon

    @ViewBuilder
    private var leadingIcon: some View {
        switch file.status {
        case .pending:
            circularIcon(background: DS.Color.accent100) {
                Image(systemName: "doc")
                    .foregroundStyle(DS.Color.accent600)
            }
        case .converting:
            circularIcon(background: DS.Color.accent100) {
                SpinningRing()
            }
        case .done(_, let warnings):
            circularIcon(background: DS.Color.accent100) {
                Image(systemName: warnings.isEmpty ? "doc.text" : "doc.text.magnifyingglass")
                    .foregroundStyle(DS.Color.accent600)
            }
        case .needsReview, .failed:
            circularIcon(background: DS.Color.accent200) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(DS.Color.accent900)
            }
        }
    }

    private func circularIcon<Content: View>(background: Color, @ViewBuilder content: () -> Content) -> some View {
        ZStack {
            Circle().fill(background)
            content()
        }
        .frame(width: 40, height: 40)
    }

    // MARK: - Trailing controls

    @ViewBuilder
    private var trailing: some View {
        switch file.status {
        case .pending:
            EmptyView()
        case .converting:
            PillTag(text: "Converting", background: DS.Color.accent100, foreground: DS.Color.accent700)
        case .done(let markdown, let warnings):
            HStack(spacing: 10) {
                if warnings.isEmpty {
                    PillTag(text: "Converted", background: DS.Color.accent2_100, foreground: DS.Color.accent2_700)
                } else {
                    PillTag(text: "Converted*", background: DS.Color.accent100, foreground: DS.Color.accent700)
                        .help(warnings.joined(separator: "\n\n"))
                }
                copyNotesButton
                Button {
                    copyToPasteboard(markdown)
                } label: {
                    Image(systemName: "doc.on.doc")
                }
                .buttonStyle(CircularIconButtonStyle())
                .help("Copy Markdown")

                Button {
                    save(markdown: markdown)
                } label: {
                    Image(systemName: "square.and.arrow.down")
                }
                .buttonStyle(CircularIconButtonStyle())
                .help("Save As…")
            }
        case .needsReview(let markdown, let warnings):
            HStack(spacing: 10) {
                PillTag(text: "Needs review", background: DS.Color.accent200, foreground: DS.Color.accent900)
                    .help(warnings.joined(separator: "\n\n"))

                Button {
                    viewModel.retry(file)
                } label: {
                    Text("Retry")
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .bold))
                .foregroundStyle(DS.Color.accent700)
                .padding(.horizontal, 12)
                .padding(.vertical, 5)
                .background(Capsule().fill(DS.Color.accent100))

                Button {
                    viewModel.acceptReview(file)
                } label: {
                    Text("Use Anyway")
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .bold))
                .foregroundStyle(Color.white)
                .padding(.horizontal, 12)
                .padding(.vertical, 5)
                .background(Capsule().fill(DS.Color.accent900))
                .help("The converted text is available in the panel below -- copy or save it directly if you'd rather not mark it as reviewed yet.")

                copyNotesButton

                Button {
                    copyToPasteboard(markdown)
                } label: {
                    Image(systemName: "doc.on.doc")
                }
                .buttonStyle(CircularIconButtonStyle())
                .help("Copy Markdown")
            }
        case .failed:
            HStack(spacing: 10) {
                copyNotesButton

                Button {
                    viewModel.retry(file)
                } label: {
                    Text("Retry")
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .bold))
                .foregroundStyle(DS.Color.accent700)
                .padding(.horizontal, 12)
                .padding(.vertical, 5)
                .background(Capsule().fill(DS.Color.accent100))
            }
        }
    }

    // MARK: - Expanded markdown panel

    private func expandedPanel(_ markdown: String) -> some View {
        ScrollView {
            Text(markdown)
                .font(.system(size: 12.5, design: .monospaced))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(16)
        }
        .frame(maxHeight: 360)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(DS.Color.neutral100)
        )
        .padding(.top, 14)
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

// MARK: - Converting-state decorations

/// A looping rotating arc used inside the leading icon while a file is
/// converting. SwiftUI-native (Circle trim + rotation animation) rather
/// than matching any specific CSS keyframe mechanics.
private struct SpinningRing: View {
    @State private var isSpinning = false

    var body: some View {
        ZStack {
            Circle()
                .stroke(DS.Color.accent200, lineWidth: 3)
            Circle()
                .trim(from: 0, to: 0.28)
                .stroke(DS.Color.accent, style: StrokeStyle(lineWidth: 3, lineCap: .round))
                .rotationEffect(.degrees(isSpinning ? 360 : 0))
                .animation(.linear(duration: 0.9).repeatForever(autoreverses: false), value: isSpinning)
        }
        .frame(width: 22, height: 22)
        .onAppear { isSpinning = true }
    }
}

/// The share of a conversion that is done.
private struct ProgressBar: View {
    let fraction: Double

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .leading) {
                Capsule().fill(DS.Color.neutral200)
                Capsule()
                    .fill(DS.Color.accent)
                    .frame(width: max(proxy.size.height, proxy.size.width * fraction))
            }
        }
        .animation(.easeOut(duration: 0.4), value: fraction)
        .accessibilityHidden(true)
    }
}

/// An indeterminate progress bar (a sliding highlight segment), until the
/// first progress report and for formats that send none: it loops rather
/// than showing a fabricated fraction.
private struct IndeterminateBar: View {
    @State private var animate = false

    var body: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            let segmentWidth = max(width * 0.35, 24)

            ZStack(alignment: .leading) {
                Capsule().fill(DS.Color.neutral200)
                Capsule()
                    .fill(DS.Color.accent)
                    .frame(width: segmentWidth)
                    .offset(x: animate ? width - segmentWidth : 0)
                    .animation(.easeInOut(duration: 1.1).repeatForever(autoreverses: true), value: animate)
            }
        }
        .clipShape(Capsule())
        .onAppear { animate = true }
    }
}
