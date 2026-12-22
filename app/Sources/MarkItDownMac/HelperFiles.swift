import Foundation

/// Text, HTML and XML versions of a PDF, made by another program and loaded
/// together with it. They are not converted: the engine compares the PDF's
/// result with them (see `engine/helper_files.py`).
enum HelperFiles {
    static let extensions: Set<String> = ["txt", "html", "htm", "xml"]

    /// What converters add to the name of the file they write (`book conv.txt`).
    /// Kept to known words: `report 2.html` is not an export of `report.pdf`.
    private static let addedWords: Set<String> = [
        "", "conv", "converted", "convert", "export", "exported", "text", "txt", "html", "xml", "ocr"
    ]

    static func isHelper(_ url: URL) -> Bool {
        extensions.contains(url.pathExtension.lowercased())
    }

    static func isPDF(_ url: URL) -> Bool {
        url.pathExtension.lowercased() == "pdf"
    }

    /// Whether `helper` is named as a version of `pdf`.
    static func belongs(_ helper: URL, to pdf: URL) -> Bool {
        guard isHelper(helper), isPDF(pdf) else { return false }
        let name = baseName(helper), base = baseName(pdf)
        guard name.hasPrefix(base) else { return false }
        let rest = String(name.dropFirst(base.count))
        let added = rest.trimmingCharacters(in: CharacterSet(charactersIn: " -_.()"))
        // `reporttext.txt` is another name, `report text.txt` is an addition.
        return addedWords.contains(added) && (added.isEmpty || !rest.hasPrefix(added))
    }

    /// The PDF among `pdfs` that `helper` belongs to; one in the same folder first.
    static func pdf(for helper: URL, among pdfs: [URL]) -> URL? {
        let matches = pdfs.filter { belongs(helper, to: $0) }
        let folder = helper.deletingLastPathComponent().standardizedFileURL
        return matches.first { $0.deletingLastPathComponent().standardizedFileURL == folder } ?? matches.first
    }

    private static func baseName(_ url: URL) -> String {
        url.deletingPathExtension().lastPathComponent.precomposedStringWithCanonicalMapping.lowercased()
    }
}
