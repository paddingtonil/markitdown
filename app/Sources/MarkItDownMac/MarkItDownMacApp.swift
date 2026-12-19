import SwiftUI
import AppKit

/// Handles queue persistence around app termination: when "Clear the queue
/// on quit" is off, the current `.done` files are written to disk so they
/// can be restored on the next launch; when it's on, any previously
/// persisted snapshot is discarded.
final class AppDelegate: NSObject, NSApplicationDelegate {
    var viewModel: ConversionViewModel?
    var settings: AppSettings?
    /// SwiftUI's `openWindow` for the main window, handed over by
    /// `MainWindowCommands` when the menu bar is built, so it is available
    /// even when no window exists.
    var openMainWindow: (() -> Void)?

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Guarantees a Dock icon and menu bar even when launched from
        // `swift run` (no app bundle), so the window can always be brought
        // back by clicking the Dock icon or using Cmd+Tab.
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        // macOS can restore the app with no window at all; open one then.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            self?.showMainWindow()
        }
    }

    /// Clicking the Dock icon brings the main window to the front, or opens
    /// a new one if it was closed. `false`: AppKit has nothing left to do.
    /// (Leaving the new window to AppKit did not work: the app activated but
    /// stayed without a window.)
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return false
    }

    func showMainWindow() {
        NSApp.activate(ignoringOtherApps: true)
        // The Settings window does not count: only the main scene's windows,
        // which SwiftUI names after the scene's id.
        let existing = NSApp.windows.filter {
            ($0.identifier?.rawValue.hasPrefix(MarkItDownMacApp.mainWindowID) ?? false)
                && ($0.isVisible || $0.isMiniaturized)
        }
        guard !existing.isEmpty else {
            openMainWindow?()
            return
        }
        for window in existing {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        guard let viewModel, let settings else { return }
        if settings.clearQueueOnQuit {
            QueuePersistence.clear()
        } else {
            QueuePersistence.save(viewModel.files)
        }
    }
}

@main
struct MarkItDownMacApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var settings = AppSettings()
    @StateObject private var viewModel = ConversionViewModel()

    static let mainWindowID = "main"

    init() {
        DS.registerFonts()
    }

    var body: some Scene {
        WindowGroup(id: Self.mainWindowID) {
            ContentView()
                .environmentObject(viewModel)
                .environmentObject(settings)
                .frame(minWidth: 760, minHeight: 560)
                .onAppear {
                    appDelegate.viewModel = viewModel
                    appDelegate.settings = settings
                    if !settings.clearQueueOnQuit {
                        viewModel.loadPersistedQueue()
                    }
                }
        }
        .windowResizability(.contentSize)
        .windowToolbarStyle(.unified(showsTitle: false))
        .commands {
            MainWindowCommands(appDelegate: appDelegate)
        }

        Settings {
            SettingsView()
                .environmentObject(settings)
        }
    }
}

/// Adds "Show Main Window" to the Window menu (a way back that does not
/// depend on the Dock) and gives the app delegate the means to open one.
private struct MainWindowCommands: Commands {
    @Environment(\.openWindow) private var openWindow
    let appDelegate: AppDelegate

    var body: some Commands {
        let open = openWindow
        appDelegate.openMainWindow = { open(id: MarkItDownMacApp.mainWindowID) }
        return CommandGroup(after: .windowArrangement) {
            Button("Show Main Window") { appDelegate.showMainWindow() }
                .keyboardShortcut("0")
        }
    }
}
