import Foundation

/// How far a running conversion has come: one `@progress` line from the
/// driver's stderr (see engine/progress.py). Only PDFs report it; other
/// formats are converted in one step, usually within a second or two.
struct ConversionProgress: Decodable, Equatable {
    let stage: String?
    let page: Int
    let pages: Int
    /// 0 to 1, and never smaller than the one before it.
    let fraction: Double
    /// nil until enough pages were read to judge by.
    let secondsLeft: Double?

    private enum CodingKeys: String, CodingKey {
        case stage, page, pages, fraction
        case secondsLeft = "seconds_left"
    }

    /// Rounded down, so that it reads 100% never, rather than too early.
    var percentText: String { "\(Int(fraction * 100))%" }

    /// What is being done, with the page. The stage also explains why the time
    /// can grow: page images are read only when the PDF's own text is damaged.
    var stageText: String {
        let what: String
        switch stage {
        case "text": what = "Reading text"
        case "sample": what = "Checking sample pages"
        case "layout": what = "Reading page layout"
        case "ocr": what = "Reading page images"
        default: return "Final checks"
        }
        return "\(what) · page \(page) of \(pages)"
    }

    /// The time left in words, or nil when there is nothing worth saying.
    var timeLeftText: String? {
        guard let secondsLeft else { return nil }
        return Self.describe(secondsLeft: secondsLeft)
    }

    static func describe(secondsLeft seconds: Double) -> String? {
        // Whole minutes, rounded up, and "about": early estimates can be off by half.
        if seconds < 60 { return "Less than a minute left" }
        let minutes = Int((seconds / 60).rounded(.up))
        return "About \(minutes) minute\(minutes == 1 ? "" : "s") left"
    }
}

/// Takes the `@progress` lines out of the driver's stderr. What remains is the
/// error text, which the user sees when a conversion fails. Chunks from a pipe
/// can end in the middle of a line, or of a letter, so it works on bytes.
struct ProgressLineFilter {
    private static let prefix = Data("@progress ".utf8)
    private var unfinished = Data()

    /// The progress reports completed by `chunk`, and the other complete lines.
    mutating func feed(_ chunk: Data) -> (reports: [ConversionProgress], rest: Data) {
        unfinished.append(chunk)
        var reports: [ConversionProgress] = []
        var rest = Data()
        while let end = unfinished.firstIndex(of: UInt8(ascii: "\n")) {
            let line = Data(unfinished[unfinished.startIndex...end])
            unfinished = Data(unfinished[unfinished.index(after: end)...])
            if line.starts(with: Self.prefix) {
                let json = line.dropFirst(Self.prefix.count)
                if let report = try? JSONDecoder().decode(ConversionProgress.self, from: Data(json)) {
                    reports.append(report)
                }
            } else {
                rest.append(line)
            }
        }
        return (reports, rest)
    }

    /// The last line, if the process ended without closing it.
    var remainder: Data { unfinished.starts(with: Self.prefix) ? Data() : unfinished }
}
