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
        VStack(alignment: .leading, spacing: 20) {
            Text(title)
                .font(.caprasimo(22))
                .foregroundStyle(DS.Color.text)

            pathRow

            mergeOptions

            ScrollView {
                summary
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(SecondaryPillButtonStyle())
                Button("Save") { save() }
                    .buttonStyle(PrimaryPillButtonStyle())
                    .disabled(doneFiles.isEmpty)
            }
        }
        .padding(24)
        .frame(width: 480, height: 420)
        .background(Color.white)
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

    private var pathRow: some View {
        HStack(spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "folder.fill")
                    .foregroundStyle(DS.Color.accent)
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
        }
    }

    private var mergeOptions: some View {
        VStack(alignment: .leading, spacing: 10) {
            Toggle("Merge into one document", isOn: $mergeIntoOne)
                .toggleStyle(.checkbox)
                .font(.system(size: 13))
                .foregroundStyle(DS.Color.text)

            if mergeIntoOne {
                HStack(spacing: 8) {
                    Text("File name")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                    TextField("Merged", text: $mergedName)
                        .textFieldStyle(.roundedBorder)
                    Text(".md")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                }
            }
        }
    }

    @ViewBuilder
    private var summary: some View {
        VStack(alignment: .leading, spacing: 6) {
            if doneFiles.isEmpty {
                Text("No converted files are ready to save yet.")
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.neutral700)
            } else if mergeIntoOne {
                Text("Will save \(mergedFilename), in this order:")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(DS.Color.neutral700)
                ForEach(doneFiles) { file in
                    Text("• \(file.displayName)")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                }
            } else {
                Text("Will save:")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(DS.Color.neutral700)
                ForEach(doneFiles) { file in
                    Text("• \(filenames[file.id] ?? file.suggestedMarkdownFilename)")
                        .font(.system(size: 12))
                        .foregroundStyle(DS.Color.neutral700)
                }
            }

            ForEach(pendingOrFailedFiles) { file in
                Text(skipReasonText(for: file))
                    .font(.system(size: 12))
                    .foregroundStyle(DS.Color.accent700)
            }
        }
    }

    private func skipReasonText(for file: DroppedFile) -> String {
        switch file.status {
        case .converting, .pending:
            return "\(file.displayName) is still converting and will be skipped."
        case .failed:
            return "\(file.displayName) failed to convert and will be skipped."
        case .needsReview:
            return "\(file.displayName) needs review before it can be saved -- see its card."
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
