import SwiftUI

/// The one look every title-bar button shares: icon plus title, same font,
/// same height. `prominent` marks the single main action (accent fill);
/// everything else gets the quiet neutral fill.
struct ToolbarPillButtonStyle: ButtonStyle {
    var prominent = false

    func makeBody(configuration: Configuration) -> some View {
        Pill(configuration: configuration, prominent: prominent)
    }

    /// A separate view because only a view can read `isEnabled`.
    private struct Pill: View {
        @Environment(\.isEnabled) private var isEnabled
        let configuration: Configuration
        let prominent: Bool

        var body: some View {
            configuration.label
                .labelStyle(.titleAndIcon)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(prominent ? Color.white : DS.Color.neutral800)
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 12)
                .frame(height: 28)
                .background(Capsule().fill(prominent ? DS.Color.accent700 : DS.Color.neutral100))
                .opacity(isEnabled ? (configuration.isPressed ? 0.75 : 1) : 0.4)
                .contentShape(Capsule())
        }
    }
}

/// The file count on the leading side of the title bar. Plain text with no
/// fill, so it doesn't read as one more button.
struct FileCountLabel: View {
    let files: [DroppedFile]

    var body: some View {
        Label(summary, systemImage: "doc.on.doc")
            .labelStyle(.titleAndIcon)
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(DS.Color.text)
            .lineLimit(1)
            .fixedSize()
            .padding(.horizontal, 8)
    }

    /// The words shown next to the icon: the total, then only what keeps a
    /// file out of "Save all". A fully converted list reads just "5 files".
    var summary: String {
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

extension ToolbarContent {
    /// macOS 26 and later draw a shared glass capsule behind toolbar items,
    /// which would put a second shape around our own pills.
    @ToolbarContentBuilder
    func withoutSystemBackground() -> some ToolbarContent {
        if #available(macOS 26.0, *) {
            sharedBackgroundVisibility(.hidden)
        } else {
            self
        }
    }
}
