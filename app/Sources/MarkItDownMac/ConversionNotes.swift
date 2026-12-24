import Foundation

/// One of the engine's notes about a converted file.
struct ConversionNote: Equatable {
    let text: String

    /// A note about how the page was laid out (tables split in the wrong
    /// places, messy formatting) rather than about missing or wrong text: the
    /// words are there. Matches the engine's wording in `_validate`
    /// (convert_driver.py).
    var isLayout: Bool {
        text.contains("table rows are almost empty")
            || text.hasPrefix("The layout of the text is not clean")
    }

    /// Content warnings first, each kind in the engine's order.
    static func sorted(_ warnings: [String]) -> [ConversionNote] {
        let notes = warnings.map(ConversionNote.init)
        return notes.filter { !$0.isLayout } + notes.filter(\.isLayout)
    }

    /// The page ranges the note names ("3", "5–7"), and how many more it says
    /// it left out. The engine sends pages only inside the text, in the form
    /// `_format_pages` (convert_driver.py) gives them.
    var pageRanges: (shown: [String], hidden: Int) {
        // An example quoted from the document can itself say "page 5".
        let own = text.replacingOccurrences(of: #"\(for example: ".*?"\)"#, with: "", options: .regularExpression)
        let list = #"\bpages? (\d+(?:[-–]\d+)?(?:, \d+(?:[-–]\d+)?)*)(?: and (\d+) more ranges?)?"#
        guard let regex = try? NSRegularExpression(pattern: list),
              let match = regex.firstMatch(in: own, range: NSRange(own.startIndex..., in: own)),
              let pages = Range(match.range(at: 1), in: own)
        else { return ([], 0) }
        let hidden = Range(match.range(at: 2), in: own).flatMap { Int(own[$0]) } ?? 0
        return (own[pages].components(separatedBy: ", "), hidden)
    }
}

/// The pages a file's margin shows: the first range, and how many others there are.
struct MarginPages: Equatable {
    let first: String
    let others: Int

    /// Only content warnings put pages in the margin; nil when none names a page.
    init?(_ notes: [ConversionNote]) {
        var ranges: [String] = []
        var hidden = 0
        for note in notes where !note.isLayout {
            let pages = note.pageRanges
            let new = pages.shown.filter { !ranges.contains($0) }
            ranges += new
            hidden += pages.hidden
        }
        guard let first = ranges.first else { return nil }
        self.first = first
        others = ranges.count - 1 + hidden
    }

    var unit: String { Int(first) == nil || others > 0 ? "pages" : "page" }
}
