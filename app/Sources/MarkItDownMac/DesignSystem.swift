import AppKit
import SwiftUI

/// Tokens of the "Margin" design system: every file is one row, whose margin
/// says what happened and which pages to check. Yellow always means review; red
/// always means a failure, an error or an irreversible action; everything else
/// is ink on paper. Views use the semantic names, never `Primitive` or raw hex.
enum DS {

    // MARK: - Primitive values (do not use in views)

    enum Primitive {
        static let white: UInt32 = 0xFFFFFF
        static let ink25: UInt32 = 0xFCFCFB
        static let ink50: UInt32 = 0xF0F2F0
        static let ink100: UInt32 = 0xE9ECEA
        static let ink200: UInt32 = 0xD8DCDA
        static let ink400: UInt32 = 0xA9B1B0
        static let ink500: UInt32 = 0x788080
        static let ink600: UInt32 = 0x545B5C
        static let ink700: UInt32 = 0x363D3E
        static let ink750: UInt32 = 0x333A3C
        static let ink800: UInt32 = 0x2A3133
        static let ink850: UInt32 = 0x1E2324
        static let ink950: UInt32 = 0x141718
        static let yellow300: UInt32 = 0xFFDC57
        static let yellow400: UInt32 = 0xEBC64A
        static let red400: UInt32 = 0xEE857C
        static let red700: UInt32 = 0xA8261E
        static let red950: UInt32 = 0x210604
    }

    /// A colour that follows the light or dark appearance of the view it is drawn in.
    static func adaptive(light: UInt32, dark: UInt32) -> SwiftUI.Color {
        SwiftUI.Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            let hex = isDark ? dark : light
            return NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
                           green: CGFloat((hex >> 8) & 0xFF) / 255,
                           blue: CGFloat(hex & 0xFF) / 255,
                           alpha: 1)
        })
    }

    // MARK: - Semantic colours

    enum Color {
        /// Window, rows, sheets
        static let backgroundWindow = adaptive(light: Primitive.ink25, dark: Primitive.ink950)
        static let backgroundMargin = adaptive(light: Primitive.ink50, dark: Primitive.ink850)
        /// Markdown preview
        static let backgroundCode = adaptive(light: Primitive.ink50, dark: Primitive.ink850)
        static let backgroundField = adaptive(light: Primitive.white, dark: Primitive.ink850)
        static let backgroundControl = adaptive(light: Primitive.ink25, dark: Primitive.ink950)
        /// Hover; also the whole-window drop highlight
        static let backgroundControlHover = adaptive(light: Primitive.ink100, dark: Primitive.ink800)
        static let backgroundControlPressed = adaptive(light: Primitive.ink200, dark: Primitive.ink750)

        static let textPrimary = adaptive(light: Primitive.ink950, dark: Primitive.ink50)
        /// Stage, time left, hints
        static let textSecondary = adaptive(light: Primitive.ink600, dark: Primitive.ink400)
        static let textDisabled = adaptive(light: Primitive.ink500, dark: Primitive.ink500)
        static let textDanger = adaptive(light: Primitive.red700, dark: Primitive.red400)

        /// Lines between rows
        static let borderDivider = adaptive(light: Primitive.ink200, dark: Primitive.ink800)
        /// Edges of buttons, fields and toggles
        static let borderControl = adaptive(light: Primitive.ink500, dark: Primitive.ink500)
        /// Line under the title bar and under sheet titles
        static let borderStrong = adaptive(light: Primitive.ink950, dark: Primitive.ink500)

        static let actionPrimaryBackground = adaptive(light: Primitive.ink950, dark: Primitive.ink50)
        static let actionPrimaryHover = adaptive(light: Primitive.ink700, dark: Primitive.white)
        static let actionPrimaryPressed = adaptive(light: Primitive.ink600, dark: Primitive.ink200)
        static let actionPrimaryForeground = adaptive(light: Primitive.white, dark: Primitive.ink950)

        static let progressFill = adaptive(light: Primitive.ink950, dark: Primitive.ink50)
        static let progressTrack = adaptive(light: Primitive.ink200, dark: Primitive.ink700)
    }

    /// How a state looks in the margin. States differ by symbol and label too,
    /// so they still separate without colour.
    struct StatusStyle {
        let symbol: String
        let foreground: SwiftUI.Color
        let background: SwiftUI.Color
    }

    enum Status {
        static let waiting = StatusStyle(
            symbol: "clock",
            foreground: Color.textSecondary,
            background: Color.backgroundWindow)
        static let converting = StatusStyle(
            symbol: "arrow.triangle.2.circlepath",
            foreground: Color.textPrimary,
            background: Color.backgroundMargin)
        static let converted = StatusStyle(
            symbol: "checkmark",
            foreground: Color.textSecondary,
            background: Color.backgroundMargin)
        /// Converted, with something to read about it
        static let notes = StatusStyle(
            symbol: "checkmark",
            foreground: Color.textPrimary,
            background: Color.backgroundMargin)
        static let review = StatusStyle(
            symbol: "exclamationmark.triangle",
            foreground: adaptive(light: Primitive.ink950, dark: Primitive.ink950),
            background: adaptive(light: Primitive.yellow300, dark: Primitive.yellow400))
        static let failed = StatusStyle(
            symbol: "xmark.octagon",
            foreground: adaptive(light: Primitive.white, dark: Primitive.red950),
            background: adaptive(light: Primitive.red700, dark: Primitive.red400))
    }

    // MARK: - Spacing, radius, stroke, size

    enum Space {
        static let xxs: CGFloat = 2
        static let xs: CGFloat = 4
        static let s: CGFloat = 8
        static let m: CGFloat = 12
        static let l: CGFloat = 16
        static let xl: CGFloat = 24
        static let xxl: CGFloat = 32
    }

    enum Radius {
        static let control: CGFloat = 4
        static let panel: CGFloat = 8
    }

    enum Stroke {
        static let hairline: CGFloat = 1
        static let focus: CGFloat = 3
    }

    enum Size {
        /// The column that holds states, page numbers and form labels
        static let margin: CGFloat = 148
        static let control: CGFloat = 28
        static let controlSmall: CGFloat = 24
        static let icon: CGFloat = 16
        static let progress: CGFloat = 6
        static let toggleWidth: CGFloat = 38
        static let toggleHeight: CGFloat = 22
        static let radio: CGFloat = 16
        static let sheet: CGFloat = 520
        static let settings: CGFloat = 600
        static let popover: CGFloat = 280
        static let preview: CGFloat = 132
    }

    // MARK: - Type

    enum TextStyle {
        /// Fixed English headings only, never file names or document text: the
        /// serif has no Hebrew.
        static let display = Font.system(size: 64, weight: .medium, design: .serif)
        static let title = Font.system(size: 22, weight: .medium, design: .serif)

        /// Percentage and page numbers in the margin
        static let figure = Font.system(size: 28, weight: .semibold).monospacedDigit()
        /// The same, over five characters
        static let figureCompact = Font.system(size: 22, weight: .semibold).monospacedDigit()
        static let heading = Font.system(size: 15, weight: .semibold)
        static let bodyStrong = Font.system(size: 13, weight: .semibold)
        static let body = Font.system(size: 13)
        static let captionStrong = Font.system(size: 12, weight: .semibold)
        static let caption = Font.system(size: 12)
        static let code = Font.system(size: 12, design: .monospaced)
    }

    // MARK: - Motion

    /// Read `accessibilityReduceMotion` in the view and pass it in; a nil
    /// animation applies the change at once.
    enum Motion {
        static func fast(reduceMotion: Bool) -> Animation? {
            reduceMotion ? nil : .easeOut(duration: 0.12)
        }
        static func standard(reduceMotion: Bool) -> Animation? {
            reduceMotion ? nil : .easeInOut(duration: 0.2)
        }
        static let loop = Animation.linear(duration: 1.4).repeatForever(autoreverses: false)
    }
}
