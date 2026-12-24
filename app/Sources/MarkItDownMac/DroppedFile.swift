import Foundation

/// A single file that has been dropped (or chosen) for conversion, and its
/// current place in the conversion pipeline.
struct DroppedFile: Identifiable, Equatable {
    enum Status: Equatable {
        case pending
        case converting
        case done(markdown: String, warnings: [String])
        /// Conversion succeeded, but the driver's validation pass judged
        /// the content unreliable enough (see `ConversionOutput.needsConfirmation`)
        /// that it shouldn't be treated as a normal successful conversion --
        /// the user must explicitly accept it (see `ConversionViewModel.acceptReview`)
        /// before it counts toward "Save all" or gets persisted across launches.
        case needsReview(markdown: String, warnings: [String])
        case failed(String)    // error message (stderr, or a description)
    }

    let id: UUID
    let url: URL
    var status: Status
    /// How far the running conversion has come; nil when it does not report it.
    var progress: ConversionProgress?
    /// The driver's completeness line, once the file has been converted.
    var completeness: String?
    /// Content pictures of a PDF that can be saved beside the Markdown (see `ConversionOutput.imageCount`).
    var imageCount: Int?
    /// Other versions of this PDF (txt, html, xml) to compare the result with.
    var helpers: [URL]

    init(url: URL, status: Status = .pending, helpers: [URL] = []) {
        self.id = UUID()
        self.url = url
        self.helpers = helpers
        self.status = status
    }

    var displayName: String {
        url.lastPathComponent
    }

    /// `name` for use inside an English sentence. Without the marks, a Hebrew
    /// name at the start turns the whole sentence right to left, and one in the
    /// middle pulls the punctuation beside it out of place.
    static func isolated(_ name: String) -> String {
        "\u{200E}\u{2068}\(name)\u{2069}"
    }

    /// Suggested filename for "Save As…": <original-basename>.md
    var suggestedMarkdownFilename: String {
        url.deletingPathExtension().lastPathComponent + ".md"
    }

    /// Markdown file names for saving a batch, with a number added to any
    /// name that an earlier file in the batch already took (`report.md`,
    /// `report 2.md`, `report 3.md`). Two sources collide whenever they
    /// share a base name, even with different extensions (`a.pdf`,
    /// `a.docx`) or different folders. Compared ignoring case, because
    /// the Mac's disk does.
    static func uniqueMarkdownFilenames(for files: [DroppedFile]) -> [DroppedFile.ID: String] {
        var taken = Set<String>()
        var names: [DroppedFile.ID: String] = [:]
        for file in files {
            let base = file.url.deletingPathExtension().lastPathComponent
            var candidate = base + ".md"
            var number = 2
            while taken.contains(candidate.lowercased()) {
                candidate = "\(base) \(number).md"
                number += 1
            }
            taken.insert(candidate.lowercased())
            names[file.id] = candidate
        }
        return names
    }

    /// Uppercased file extension, used as a lightweight "file type" label
    /// on the card (e.g. "PDF", "DOCX") since we don't have real
    /// page/slide counts available from the conversion pipeline.
    var fileTypeLabel: String {
        let ext = url.pathExtension
        return ext.isEmpty ? "FILE" : ext.uppercased()
    }

    /// A short, honest meta line for a converted card. We don't have
    /// slide/page counts from the conversion pipeline, so this uses the
    /// file type plus the converted Markdown's character count rather
    /// than fabricating precision we don't have.
    static func metaLine(fileTypeLabel: String, markdown: String) -> String {
        let count = markdown.count
        let formatted = NumberFormatter.localizedString(from: NSNumber(value: count), number: .decimal)
        return "\(fileTypeLabel) · \(formatted) character\(count == 1 ? "" : "s")"
    }
}
