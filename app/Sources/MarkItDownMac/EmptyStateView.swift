import SwiftUI

/// No files yet: the headline and the ways to start, beside a margin that says
/// whether the converter is ready.
struct EmptyStateView: View {
    let isReady: Bool
    let onChooseFile: () -> Void
    let onImportWebsite: () -> Void
    @State private var showsFormatsPopover = false

    var body: some View {
        HStack(alignment: .bottom, spacing: 0) {
            readiness
            content
                .padding(DS.Space.xxl)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        }
        .marginColumn()
    }

    private var readiness: some View {
        VStack(alignment: .leading, spacing: DS.Space.xxs) {
            if isReady {
                HStack(spacing: DS.Space.s) {
                    Image(systemName: "checkmark").accessibilityHidden(true)
                    Text("Converter ready")
                }
                .font(DS.TextStyle.bodyStrong)
                .foregroundStyle(DS.Color.textPrimary)
                Text("Works offline")
                    .font(DS.TextStyle.body)
                    .foregroundStyle(DS.Color.textSecondary)
            }
        }
        .padding(.vertical, DS.Space.l)
        .padding(.leading, DS.Space.l)
        .frame(width: DS.Size.margin, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: DS.Space.l) {
            Text("Anything in.\nMarkdown out.")
                .font(DS.TextStyle.display)
                .foregroundStyle(DS.Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)

            Hint("Drop a file or a whole folder anywhere in this window. Everything converts on your Mac; nothing is uploaded.")
                .frame(maxWidth: 420, alignment: .leading)
                .padding(.bottom, DS.Space.s)

            Button("Choose files or a folder", action: onChooseFile)
                .buttonStyle(.margin(.primary))

            Button("Import a website", action: onImportWebsite)
                .buttonStyle(.margin())

            Button("See supported formats") { showsFormatsPopover = true }
                .buttonStyle(.margin(.link))
                .popover(isPresented: $showsFormatsPopover, arrowEdge: .bottom) {
                    SupportedFormatsPopover()
                }
        }
    }
}

/// The formats the bundled converter reads (mirrors README.md's "Supported
/// formats" section).
private struct SupportedFormatsPopover: View {
    private let formats: [String] = [
        "Plain text, Markdown, HTML, XML, CSV, JSON, RSS/Atom feeds",
        "Jupyter notebooks (.ipynb), EPUB, ZIP archives",
        "PDF (.pdf), with its .txt, .html or .xml versions to check against",
        "Word (.docx), PowerPoint (.pptx), Excel (.xlsx, .xls)",
        "Outlook messages (.msg)",
        "Images — metadata/EXIF extraction only"
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.s) {
            Text("Supported formats")
                .font(DS.TextStyle.heading)

            ForEach(formats, id: \.self) { line in
                Text(line)
                    .font(DS.TextStyle.body)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .foregroundStyle(DS.Color.textPrimary)
        .padding(DS.Space.l)
        .frame(width: DS.Size.popover, alignment: .leading)
        .background(DS.Color.backgroundWindow)
    }
}
