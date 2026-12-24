import SwiftUI

/// The file count on the leading side of the title bar. Plain text with no
/// fill, so it doesn't read as one more button.
struct FileCountLabel: View {
    let files: [DroppedFile]

    var body: some View {
        Text(summary)
            .font(DS.TextStyle.bodyStrong)
            .foregroundStyle(DS.Color.textPrimary)
            .lineLimit(1)
            .fixedSize()
            .padding(.horizontal, 8)
    }

    /// The total, then only what keeps a file out of "Save all". A fully
    /// converted list reads just "5 files".
    var summary: String {
        if files.isEmpty { return "No files yet" }
        var inProgress = 0, toReview = 0, failed = 0
        for file in files {
            switch file.status {
            case .pending, .converting: inProgress += 1
            case .needsReview: toReview += 1
            case .failed: failed += 1
            case .done: break
            }
        }

        var parts = ["\(files.count) file\(files.count == 1 ? "" : "s")"]
        if inProgress > 0 { parts.append("\(inProgress) in progress") }
        if toReview > 0 { parts.append("\(toReview) to review") }
        if failed > 0 { parts.append("\(failed) failed") }
        return parts.joined(separator: " · ")
    }
}

/// Pushes what follows to the far end of the title bar. With the window title
/// hidden, nothing else holds that space and the buttons sit beside the count.
struct TitleBarSpacer: ToolbarContent {
    var body: some ToolbarContent {
        if #available(macOS 26.0, *) {
            ToolbarSpacer(.flexible, placement: .primaryAction)
        } else {
            ToolbarItem(placement: .primaryAction) { Spacer() }
        }
    }
}

extension ToolbarContent {
    /// macOS 26 and later draw a shared glass capsule behind toolbar items,
    /// which would put a second shape around our own buttons.
    @ToolbarContentBuilder
    func withoutSystemBackground() -> some ToolbarContent {
        if #available(macOS 26.0, *) {
            sharedBackgroundVisibility(.hidden)
        } else {
            self
        }
    }
}
