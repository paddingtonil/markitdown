import SwiftUI
import AppKit

/// The "Save all" sheet: pick a destination folder and write every
/// `.done` file's Markdown there, either as one `<basename>.md` per file
/// (a number is added to a name that is already taken) or merged into a
/// single document.
struct SaveAllSheet: View {
    @EnvironmentObject private var viewModel: ConversionViewModel
    @EnvironmentObject private var settings: AppSettings
    @Environment(\.dismiss) private var dismiss

    @State private var destinationPath: String = ""
    @State private var mergeIntoOne: Bool = false
    @State private var mergedName: String = "Merged"

    private var doneFiles: [DroppedFile] {
        viewModel.doneFiles
    }

    private var pendingOrFailedFiles: [DroppedFile] {
        viewModel.files.filter {
            switch $0.status {
            case .done: return false
            default: return true
            }
        }
    }

    /// The name each file will be saved under in separate-files mode.
    private var filenames: [DroppedFile.ID: String] {
        DroppedFile.uniqueMarkdownFilenames(for: doneFiles)
    }

    /// The merged file's name: what the user typed, with path separators
    /// removed and `.md` ensured.
    private var mergedFilename: String {
        var name = mergedName
            .replacingOccurrences(of: "/", with: "-")
            .replacingOccurrences(of: ":", with: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if name.lowercased().hasSuffix(".md") { name = String(name.dropLast(3)) }
        if name.isEmpty { name = "Merged" }
        return name + ".md"
    }

    var body: some View {
        SheetLayout(title: title, height: 460) {
            FormRow(label: "Save to") {
                FolderField(path: destinationPath, choose: chooseDestination)
            }
            FormRow(label: "Files") {
                Toggle("Merge into one document", isOn: $mergeIntoOne)
                    .toggleStyle(MarginToggleStyle())
                if mergeIntoOne {
                    HStack(spacing: DS.Space.s) {
                        MarginTextField(placeholder: "Merged", text: $mergedName, label: "File name")
                        Text(".md").font(DS.TextStyle.body).foregroundStyle(DS.Color.textSecondary)
                    }
                }
            }
            FormRow(label: "Will save") { summary }
            if !pendingOrFailedFiles.isEmpty {
                FormRow(label: "Skipped") { skipped }
            }
        } buttons: {
            Button("Cancel") { dismiss() }
                .buttonStyle(.margin())
                .keyboardShortcut(.cancelAction)
            Button("Save") { save() }
                .buttonStyle(.margin(.primary))
                .keyboardShortcut(.defaultAction)
                .disabled(doneFiles.isEmpty)
        }
        .onAppear {
            destinationPath = settings.defaultSaveLocationPath
        }
    }

    private var title: String {
        if mergeIntoOne {
            return "Save \(doneFiles.count) file\(doneFiles.count == 1 ? "" : "s") as one document"
        }
        return "Save \(doneFiles.count) Markdown file\(doneFiles.count == 1 ? "" : "s")"
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: DS.Space.xs) {
            if doneFiles.isEmpty {
                Hint("No converted files are ready to save yet.")
            } else {
                if mergeIntoOne {
                    Text("\(DroppedFile.isolated(mergedFilename)), in this order:").font(DS.TextStyle.bodyStrong)
                }
                ForEach(doneFiles) { file in
                    Text(mergeIntoOne ? file.displayName : filenames[file.id] ?? file.suggestedMarkdownFilename)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .font(DS.TextStyle.body)
        .foregroundStyle(DS.Color.textPrimary)
        .frame(minHeight: DS.Size.control)
    }

    private var skipped: some View {
        VStack(alignment: .leading, spacing: DS.Space.s) {
            ForEach(pendingOrFailedFiles) { file in
                HStack(alignment: .firstTextBaseline, spacing: DS.Space.s) {
                    Image(systemName: "exclamationmark.triangle")
                        .frame(width: DS.Size.icon)
                        .accessibilityHidden(true)
                    Text(skipReasonText(for: file)).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .font(DS.TextStyle.body)
        .foregroundStyle(DS.Color.textPrimary)
        .frame(minHeight: DS.Size.control)
    }

    private func skipReasonText(for file: DroppedFile) -> String {
        let name = DroppedFile.isolated(file.displayName)
        switch file.status {
        case .converting, .pending:
            return "\(name) is still converting and will be skipped."
        case .failed:
            return "\(name) failed to convert and will be skipped."
        case .needsReview:
            return "\(name) needs review before it can be saved. See its row."
        case .done:
            return ""
        }
    }

    private func chooseDestination() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose"
        panel.directoryURL = URL(fileURLWithPath: destinationPath, isDirectory: true)
        if panel.runModal() == .OK, let url = panel.url {
            destinationPath = url.path
        }
    }

    /// Every file's Markdown under a heading with its file name, in queue
    /// order, separated by a horizontal rule. The heading keeps the source
    /// visible, which matters when the result is fed to an LLM.
    private func mergedMarkdown() -> String {
        doneFiles.compactMap { file -> String? in
            guard case .done(let markdown, _) = file.status else { return nil }
            let body = markdown.trimmingCharacters(in: .whitespacesAndNewlines)
            return "# \(file.displayName)\n\n\(body)"
        }
        .joined(separator: "\n\n---\n\n") + "\n"
    }

    private func save() {
        let destination = URL(fileURLWithPath: destinationPath, isDirectory: true)
        if mergeIntoOne {
            let target = destination.appendingPathComponent(mergedFilename)
            try? mergedMarkdown().write(to: target, atomically: true, encoding: .utf8)
        } else {
            let names = filenames
            for file in doneFiles {
                guard case .done(let markdown, _) = file.status else { continue }
                let name = names[file.id] ?? file.suggestedMarkdownFilename
                let target = destination.appendingPathComponent(name)
                try? markdown.write(to: target, atomically: true, encoding: .utf8)
            }
        }
        dismiss()
    }
}
