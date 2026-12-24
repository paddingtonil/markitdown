import AppKit
import SwiftUI

// The controls and layouts the "Margin" screens share (tokens: DesignSystem.swift).

// MARK: - Buttons

/// Every button in the app: one shape, with a role and two sizes.
struct MarginButtonStyle: ButtonStyle {
    enum Role { case primary, secondary, toolbar, link }

    var role: Role = .secondary
    /// Buttons inside a file row
    var small = false
    /// Square, for a symbol without a title
    var iconOnly = false

    func makeBody(configuration: Configuration) -> some View {
        Chrome(configuration: configuration, style: self)
    }

    /// A separate view because only a view can hold hover state and read `isEnabled`.
    private struct Chrome: View {
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        @State private var isHovering = false
        let configuration: Configuration
        let style: MarginButtonStyle

        private var height: CGFloat { style.small ? DS.Size.controlSmall : DS.Size.control }
        private var padding: CGFloat {
            if style.iconOnly { return 0 }
            if style.role == .link { return DS.Space.xs }
            return style.small ? DS.Space.s : DS.Space.m
        }

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: DS.Radius.control)
            configuration.label
                .font(style.small ? DS.TextStyle.captionStrong : DS.TextStyle.bodyStrong)
                .underline(style.role == .link)
                .foregroundStyle(foreground)
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, padding)
                .frame(width: style.iconOnly ? height : nil, height: height)
                .background(shape.fill(background))
                .overlay(shape.strokeBorder(border, lineWidth: DS.Stroke.hairline))
                .contentShape(shape)
                .contentShape(.focusEffect, shape)
                .onHover { isHovering = $0 }
                .animation(DS.Motion.fast(reduceMotion: reduceMotion), value: isHovering)
        }

        private var foreground: Color {
            guard isEnabled else { return DS.Color.textDisabled }
            return style.role == .primary ? DS.Color.actionPrimaryForeground : DS.Color.textPrimary
        }

        private var background: Color {
            guard isEnabled else { return DS.Color.backgroundWindow }
            if style.role == .primary {
                if configuration.isPressed { return DS.Color.actionPrimaryPressed }
                return isHovering ? DS.Color.actionPrimaryHover : DS.Color.actionPrimaryBackground
            }
            if configuration.isPressed { return DS.Color.backgroundControlPressed }
            return isHovering ? DS.Color.backgroundControlHover : DS.Color.backgroundControl
        }

        private var border: Color {
            switch style.role {
            case .toolbar, .link: return .clear
            case .primary: return isEnabled ? .clear : DS.Color.borderDivider
            case .secondary: return isEnabled ? DS.Color.borderControl : DS.Color.borderDivider
            }
        }
    }
}

extension ButtonStyle where Self == MarginButtonStyle {
    static func margin(_ role: MarginButtonStyle.Role = .secondary, small: Bool = false) -> MarginButtonStyle {
        MarginButtonStyle(role: role, small: small)
    }
}

/// A button that is only a symbol; `label` is its tooltip and what VoiceOver reads.
struct IconButton: View {
    let label: String
    let symbol: String
    var small = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: small ? 12 : 14, weight: .medium))
        }
        .buttonStyle(MarginButtonStyle(role: small ? .secondary : .toolbar, small: small, iconOnly: true))
        .help(label)
        .accessibilityLabel(label)
    }
}

// MARK: - Toggle and radio

/// A switch before its label. Clicking the label flips it too.
struct MarginToggleStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Switch(configuration: configuration)
    }

    private struct Switch: View {
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        let configuration: Configuration

        var body: some View {
            Button {
                configuration.isOn.toggle()
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: DS.Space.s) {
                    track.alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 5 }
                    configuration.label
                        .font(DS.TextStyle.body)
                        .foregroundStyle(isEnabled ? DS.Color.textPrimary : DS.Color.textDisabled)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(minHeight: DS.Size.controlSmall)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityRepresentation {
                Toggle(isOn: configuration.$isOn) { configuration.label }
            }
        }

        private var track: some View {
            let isOn = configuration.isOn
            return Capsule(style: .circular)
                .fill(fill)
                .overlay(Capsule(style: .circular).strokeBorder(edge, lineWidth: DS.Stroke.hairline))
                .overlay(alignment: isOn ? .trailing : .leading) {
                    Circle().fill(knob).padding(DS.Space.xxs + DS.Stroke.hairline)
                }
                .frame(width: DS.Size.toggleWidth, height: DS.Size.toggleHeight)
                .animation(DS.Motion.fast(reduceMotion: reduceMotion), value: isOn)
        }

        private var fill: Color {
            guard configuration.isOn else { return DS.Color.backgroundControl }
            return isEnabled ? DS.Color.actionPrimaryBackground : DS.Color.borderDivider
        }
        private var edge: Color {
            if !isEnabled { return DS.Color.borderDivider }
            return configuration.isOn ? DS.Color.actionPrimaryBackground : DS.Color.borderControl
        }
        private var knob: Color {
            if !isEnabled { return configuration.isOn ? DS.Color.textDisabled : DS.Color.borderDivider }
            return configuration.isOn ? DS.Color.actionPrimaryForeground : DS.Color.borderControl
        }
    }
}

/// One choice out of several, each on its own line.
struct RadioGroup<Value: Hashable>: View {
    @Environment(\.isEnabled) private var isEnabled
    let options: [(value: Value, title: String)]
    @Binding var selection: Value

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.xs) {
            ForEach(options, id: \.value) { option in
                let isOn = option.value == selection
                Button {
                    selection = option.value
                } label: {
                    HStack(spacing: DS.Space.s) {
                        mark(isOn)
                        Text(option.title)
                            .font(DS.TextStyle.body)
                            .foregroundStyle(isEnabled ? DS.Color.textPrimary : DS.Color.textDisabled)
                    }
                    .frame(minHeight: DS.Size.controlSmall)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isOn ? .isSelected : [])
            }
        }
    }

    private func mark(_ isOn: Bool) -> some View {
        let ink = isEnabled ? DS.Color.actionPrimaryBackground : DS.Color.borderDivider
        let edge = isEnabled ? DS.Color.borderControl : DS.Color.borderDivider
        return Circle()
            .fill(isOn ? ink : DS.Color.backgroundControl)
            .overlay(Circle().strokeBorder(isOn ? ink : edge, lineWidth: DS.Stroke.hairline))
            .overlay {
                if isOn {
                    Circle().fill(DS.Color.actionPrimaryForeground)
                        .frame(width: DS.Size.radio * 0.4, height: DS.Size.radio * 0.4)
                }
            }
            .frame(width: DS.Size.radio, height: DS.Size.radio)
    }
}

// MARK: - Fields

/// The box of a text or path field.
private struct FieldChrome: ViewModifier {
    @Environment(\.isEnabled) private var isEnabled
    var isFocused = false

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: DS.Radius.control)
        content
            .font(DS.TextStyle.body)
            .foregroundStyle(isEnabled ? DS.Color.textPrimary : DS.Color.textDisabled)
            .background(shape.fill(isEnabled ? DS.Color.backgroundField : DS.Color.backgroundWindow))
            .overlay(shape.strokeBorder(isEnabled ? DS.Color.borderControl : DS.Color.borderDivider,
                                        lineWidth: DS.Stroke.hairline))
            .overlay {
                if isFocused {
                    shape.inset(by: -DS.Stroke.focus / 2)
                        .stroke(Color(nsColor: .keyboardFocusIndicatorColor), lineWidth: DS.Stroke.focus)
                }
            }
    }
}

struct MarginTextField: View {
    let placeholder: String
    @Binding var text: String
    /// What VoiceOver reads; the visible label stands in the margin
    let label: String
    @FocusState private var isFocused: Bool

    var body: some View {
        TextField(label, text: $text, prompt: Text(placeholder).foregroundColor(DS.Color.textSecondary))
            .textFieldStyle(.plain)
            .labelsHidden()
            .focused($isFocused)
            .padding(.horizontal, DS.Space.s)
            .frame(height: DS.Size.control)
            .modifier(FieldChrome(isFocused: isFocused))
    }
}

/// Several lines of text, such as a list of addresses.
struct MarginTextEditor: View {
    @Binding var text: String
    let label: String
    @FocusState private var isFocused: Bool

    var body: some View {
        TextEditor(text: $text)
            .focused($isFocused)
            .scrollContentBackground(.hidden)
            .padding(.vertical, DS.Space.xs)
            .padding(.horizontal, DS.Space.xxs)
            .modifier(FieldChrome(isFocused: isFocused))
            .font(DS.TextStyle.code)
            .accessibilityLabel(label)
    }
}

/// A folder, with the button that changes it.
struct FolderField: View {
    let path: String
    let choose: () -> Void

    /// A path reads left to right even through Hebrew folder names: without
    /// the marks, two of them in a row would change places on screen.
    private var displayPath: String {
        "\u{200E}" + path.replacingOccurrences(of: "/", with: "/\u{200E}")
    }

    var body: some View {
        HStack(spacing: DS.Space.s) {
            HStack(spacing: DS.Space.s) {
                Image(systemName: "folder").accessibilityHidden(true)
                Text(displayPath)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.horizontal, DS.Space.s)
            .frame(height: DS.Size.control)
            .modifier(FieldChrome())
            .help(path)

            Button("Choose…", action: choose).buttonStyle(.margin())
        }
    }
}

// MARK: - The margin

extension View {
    /// Paints the margin column behind a row whose first `Size.margin` points
    /// are its margin cell.
    func marginColumn(_ color: Color = DS.Color.backgroundMargin) -> some View {
        background(alignment: .leading) {
            color
                .frame(width: DS.Size.margin)
                .overlay(alignment: .trailing) {
                    DS.Color.borderDivider.frame(width: DS.Stroke.hairline)
                }
        }
        .background(DS.Color.backgroundWindow)
    }

    func bottomDivider() -> some View {
        overlay(alignment: .bottom) {
            DS.Color.borderDivider.frame(height: DS.Stroke.hairline)
        }
    }
}

/// The strong line under a title bar or a sheet's title.
struct StrongLine: View {
    var body: some View {
        DS.Color.borderStrong.frame(height: DS.Stroke.hairline)
    }
}

/// A margin cell: symbol and label, with an optional figure below.
struct MarginCell<Figure: View>: View {
    let style: DS.StatusStyle
    let label: String
    @ViewBuilder var figure: Figure

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: DS.Space.s) {
                Image(systemName: style.symbol)
                    .font(.system(size: 13, weight: .medium))
                    .frame(width: DS.Size.icon)
                    .accessibilityHidden(true)
                Text(label).font(DS.TextStyle.bodyStrong).lineLimit(1)
            }
            .frame(minHeight: DS.Size.controlSmall)
            figure
        }
        .foregroundStyle(style.foreground)
        .padding(.vertical, DS.Space.m)
        .padding(.leading, DS.Space.l)
        .padding(.trailing, DS.Space.s)
        .frame(width: DS.Size.margin, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }
}

/// One line of a sheet or of Settings: its label in the margin, its controls beside it.
struct FormRow<Content: View>: View {
    let label: String
    @ViewBuilder var content: Content

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            Text(label)
                .font(DS.TextStyle.bodyStrong)
                .foregroundStyle(DS.Color.textPrimary)
                .frame(minHeight: DS.Size.control)
                .padding(.leading, DS.Space.l)
                .padding(.trailing, DS.Space.s)
                .frame(width: DS.Size.margin, alignment: .leading)
            VStack(alignment: .leading, spacing: DS.Space.s) { content }
                .padding(.horizontal, DS.Space.l)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, DS.Space.l)
        .marginColumn()
        .bottomDivider()
    }
}

/// Secondary text under a control.
struct Hint: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(DS.TextStyle.body)
            .foregroundStyle(DS.Color.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// A sheet: title, rows that scroll when they do not fit, and its buttons.
struct SheetLayout<Rows: View, Buttons: View>: View {
    let title: String
    let height: CGFloat
    @ViewBuilder var rows: Rows
    @ViewBuilder var buttons: Buttons

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(title)
                .font(DS.TextStyle.title)
                .foregroundStyle(DS.Color.textPrimary)
                .padding(DS.Space.l)
                .accessibilityAddTraits(.isHeader)
            StrongLine()
            ScrollView {
                VStack(spacing: 0) { rows }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .marginColumn()
            DS.Color.borderDivider.frame(height: DS.Stroke.hairline)
            HStack(spacing: DS.Space.s) {
                Spacer()
                buttons
            }
            .padding(.horizontal, DS.Space.l)
            .padding(.vertical, DS.Space.m)
        }
        .frame(width: DS.Size.sheet, height: height)
        .background(DS.Color.backgroundWindow)
    }
}

// MARK: - Progress

/// The share that is done, or a looping bar while `fraction` is nil.
struct ProgressLine: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let fraction: Double?

    var body: some View {
        GeometryReader { proxy in
            if let fraction {
                Capsule()
                    .fill(DS.Color.progressFill)
                    .frame(width: max(proxy.size.height, proxy.size.width * fraction))
                    .animation(DS.Motion.standard(reduceMotion: reduceMotion), value: fraction)
            } else if reduceMotion {
                Path { path in
                    path.move(to: CGPoint(x: 0, y: proxy.size.height / 2))
                    path.addLine(to: CGPoint(x: proxy.size.width, y: proxy.size.height / 2))
                }
                .stroke(DS.Color.progressFill,
                        style: StrokeStyle(lineWidth: proxy.size.height, dash: [DS.Space.s, DS.Space.s]))
            } else {
                LoopingSegment(width: proxy.size.width)
            }
        }
        .background(DS.Color.progressTrack)
        .clipShape(Capsule())
        .frame(height: DS.Size.progress)
        .accessibilityElement()
        .accessibilityLabel("Conversion progress")
        .accessibilityValue(fraction.map { "\(Int($0 * 100)) percent" } ?? "Converting")
    }

    private struct LoopingSegment: View {
        @State private var isMoving = false
        let width: CGFloat

        var body: some View {
            Capsule()
                .fill(DS.Color.progressFill)
                .frame(width: width * 0.3)
                .offset(x: isMoving ? width : -width * 0.3)
                .animation(DS.Motion.loop, value: isMoving)
                .onAppear { isMoving = true }
        }
    }
}

// MARK: - Markdown preview

/// The converted text, selectable. An AppKit text view because each paragraph
/// has to follow its own direction: SwiftUI's `Text` aligns all of them to one
/// side, which puts Hebrew against the wrong edge in a mixed document.
struct MarkdownPreview: NSViewRepresentable {
    let markdown: String

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        scroll.drawsBackground = false
        scroll.autohidesScrollers = true
        if let view = scroll.documentView as? NSTextView {
            view.isEditable = false
            view.isRichText = false
            view.drawsBackground = false
            view.textContainerInset = NSSize(width: DS.Space.s, height: DS.Space.m)
            view.setAccessibilityLabel("Markdown preview")
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let view = scroll.documentView as? NSTextView, view.string != markdown else { return }
        let paragraph = NSMutableParagraphStyle()
        paragraph.baseWritingDirection = .natural
        paragraph.alignment = .natural
        paragraph.lineSpacing = 3
        view.textStorage?.setAttributedString(NSAttributedString(string: markdown, attributes: [
            .font: NSFont.monospacedSystemFont(ofSize: 12, weight: .regular),
            .foregroundColor: NSColor(DS.Color.textPrimary),
            .paragraphStyle: paragraph
        ]))
    }
}

/// Speaks `message` to VoiceOver, for something that appears without focus moving to it.
func announce(_ message: String) {
    NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested, userInfo: [
        .announcement: message,
        .priority: NSAccessibilityPriorityLevel.high.rawValue
    ])
}
