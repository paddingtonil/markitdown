import Foundation

/// Result of a successful conversion: the Markdown itself, plus any
/// post-conversion validation warnings `convert_driver.py` attached (e.g.
/// visual content that couldn't be converted to text). Decoded directly
/// from the driver's JSON stdout.
struct ConversionOutput: Decodable {
    let markdown: String
    let warnings: [String]
    /// True when `convert_driver.py`'s validation pass judged the content
    /// unreliable enough (currently: a Hebrew orthography-violation rate far
    /// above this project's known-good baselines, with no automatic
    /// correction available) that the result shouldn't be treated as a
    /// normal successful conversion without the user confirming they still
    /// want it -- see `_validate` in convert_driver.py.
    let needsConfirmation: Bool
    /// One line saying whether the source's words were found in the result.
    let completeness: String?
    /// How many pictures of a PDF are content (not page decoration) and can be
    /// saved to a folder beside the Markdown; nil from an older driver.
    let imageCount: Int?

    private enum CodingKeys: String, CodingKey {
        case markdown, warnings, completeness
        case needsConfirmation = "needs_confirmation"
        case imageCount = "image_count"
    }
}

enum ConversionError: LocalizedError {
    case pythonRuntimeNotFound
    case driverScriptNotFound
    case processFailed(exitCode: Int32, stderr: String)
    case launchFailed(String)
    case malformedOutput(String)
    case timedOut(minutes: Int)

    var errorDescription: String? {
        switch self {
        case .pythonRuntimeNotFound:
            return "Could not locate the bundled Python runtime (python-runtime/bin/python3)."
        case .driverScriptNotFound:
            return "Could not locate convert_driver.py."
        case .processFailed(let exitCode, let stderr):
            let trimmed = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                return "Conversion failed (exit code \(exitCode))."
            }
            return "Conversion failed (exit code \(exitCode)):\n\(trimmed)"
        case .launchFailed(let message):
            return "Could not launch the conversion process: \(message)"
        case .malformedOutput(let message):
            return "Conversion process produced unreadable output: \(message)"
        case .timedOut(let minutes):
            return "Conversion was stopped after \(minutes) minutes without finishing. "
                + "The file may be too large or the converter may have stalled on it."
        }
    }
}

/// Runs the bundled Python interpreter + `convert_driver.py` as a subprocess
/// to convert a file to Markdown via the vendored `markitdown` package.
final class ConversionService {

    /// Absolute path to the bundled `python3` executable.
    private let pythonPath: URL
    /// Absolute path to `convert_driver.py`.
    private let driverPath: URL

    /// How long one conversion may run before its process is stopped. The
    /// slowest legitimate conversion measured so far (a 128-page illustrated
    /// guidebook through docling) took about 8.5 minutes on an idle machine,
    /// so this leaves several times that; it exists to end a stalled process,
    /// not to police slow ones. Without it a stall would hold up every file
    /// queued behind it (conversions run one at a time).
    static let conversionTimeout: TimeInterval = 30 * 60

    /// `-B`: Python must not write its bytecode caches, which land inside the
    /// signed app and break its signature. The build ships them ready-made.
    private static let pythonOptions = ["-B"]

    init() throws {
        let (python, driver) = try Self.locateRuntime()
        self.pythonPath = python
        self.driverPath = driver
    }

    /// Locates the python runtime and driver script, first assuming we are
    /// running from inside a packaged `.app` bundle, then falling back to a
    /// development layout (running via `swift run` from the source tree).
    private static func locateRuntime() throws -> (python: URL, driver: URL) {
        let fileManager = FileManager.default

        // 1. Packaged app: Contents/Resources/python-runtime/bin/python3
        //                  Contents/Resources/convert_driver.py
        if let resourceURL = Bundle.main.resourceURL {
            let python = resourceURL
                .appendingPathComponent("python-runtime")
                .appendingPathComponent("bin")
                .appendingPathComponent("python3")
            let driver = resourceURL.appendingPathComponent("convert_driver.py")
            if fileManager.isExecutableFile(atPath: python.path),
               fileManager.fileExists(atPath: driver.path) {
                return (python, driver)
            }
        }

        // 2. Development layout: walk up from this source file to the
        //    project root, then look under build/python-runtime and engine/.
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<8 {
            let candidatePython = dir
                .appendingPathComponent("build")
                .appendingPathComponent("python-runtime")
                .appendingPathComponent("bin")
                .appendingPathComponent("python3")
            let candidateDriver = dir
                .appendingPathComponent("engine")
                .appendingPathComponent("convert_driver.py")
            if fileManager.isExecutableFile(atPath: candidatePython.path),
               fileManager.fileExists(atPath: candidateDriver.path) {
                return (candidatePython, candidateDriver)
            }
            dir = dir.deletingLastPathComponent()
        }

        // Distinguish which piece is missing for a clearer error, preferring
        // the project-root-relative dev layout for the final message.
        throw ConversionError.pythonRuntimeNotFound
    }

    /// Converts the file at `fileURL` to Markdown, running the bundled
    /// Python + markitdown as a subprocess. The driver validates its own
    /// output (e.g. flags visual content that couldn't be converted to
    /// text) and reports that alongside the Markdown; see
    /// `ConversionOutput`. Throws `ConversionError` with the captured
    /// stderr on failure. Cancelling the calling task stops the process, and
    /// so does running longer than `conversionTimeout`.
    /// Saves the content pictures of a PDF into `folder` and returns the
    /// "Images" section of Markdown that links to them (empty when there are none).
    /// Saves the pictures of `fileURL` into `folder` and returns `markdown` with
    /// links to them: in the text beside their neighbours where the engine can
    /// tell, the rest in an "Images" section at the end.
    func exportImages(fileURL: URL, folder: URL, markdown: String) async throws -> String {
        struct Exported: Decodable { let section: String; let markdown: String? }
        let markdownFile = FileManager.default.temporaryDirectory
            .appendingPathComponent("markitdown-\(UUID().uuidString).md")
        try markdown.write(to: markdownFile, atomically: true, encoding: .utf8)
        let process = Process()
        process.executableURL = pythonPath
        process.arguments = Self.pythonOptions + [driverPath.path, "--export-images", fileURL.path, folder.path, markdownFile.path]
        let stdout = Pipe()
        let stderr = Pipe()
        process.standardOutput = stdout
        process.standardError = stderr
        return try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global().async {
                do {
                    try process.run()
                } catch {
                    continuation.resume(throwing: ConversionError.launchFailed(error.localizedDescription))
                    return
                }
                let data = stdout.fileHandleForReading.readDataToEndOfFile()
                let errors = stderr.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                try? FileManager.default.removeItem(at: markdownFile)
                guard process.terminationStatus == 0 else {
                    continuation.resume(throwing: ConversionError.processFailed(
                        exitCode: process.terminationStatus,
                        stderr: String(data: errors, encoding: .utf8) ?? ""
                    ))
                    return
                }
                do {
                    let exported = try JSONDecoder().decode(Exported.self, from: data)
                    var text = exported.markdown ?? markdown
                    if !exported.section.isEmpty { text += "\n\n" + exported.section }
                    continuation.resume(returning: text)
                } catch {
                    continuation.resume(throwing: ConversionError.malformedOutput(error.localizedDescription))
                }
            }
        }
    }

    func convert(
        fileURL: URL,
        helpers: [URL] = [],
        timeout timeoutInterval: TimeInterval = ConversionService.conversionTimeout,
        onProgress: @escaping @Sendable (ConversionProgress) -> Void = { _ in }
    ) async throws -> ConversionOutput {
        let process = Process()
        let timedOut = SynchronizedFlag()

        return try await withTaskCancellationHandler {
          try await withCheckedThrowingContinuation { continuation in
            process.executableURL = pythonPath
            process.arguments = Self.pythonOptions + [driverPath.path, fileURL.path]
                + (helpers.isEmpty ? [] : ["--helpers"] + helpers.map(\.path))
            var environment = ProcessInfo.processInfo.environment
            environment["MARKITDOWN_PROGRESS"] = "1"
            // The local problem log is on unless the user turned it off in Settings.
            if UserDefaults.standard.object(forKey: "diagnosticsEnabled") as? Bool == false {
                environment["MARKITDOWN_DIAGNOSTICS"] = "0"
            }
            process.environment = environment

            let stdoutPipe = Pipe()
            let stderrPipe = Pipe()
            process.standardOutput = stdoutPipe
            process.standardError = stderrPipe

            let stdoutData = SynchronizedData()
            let stderrData = SynchronizedStderr()

            stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
                let data = handle.availableData
                if !data.isEmpty {
                    stdoutData.append(data)
                }
            }
            stderrPipe.fileHandleForReading.readabilityHandler = { handle in
                let data = handle.availableData
                if !data.isEmpty {
                    stderrData.append(data).forEach(onProgress)
                }
            }

            let timeout = DispatchWorkItem {
                if process.isRunning {
                    timedOut.set()
                    process.terminate()
                }
            }

            process.terminationHandler = { proc in
                timeout.cancel()
                stdoutPipe.fileHandleForReading.readabilityHandler = nil
                stderrPipe.fileHandleForReading.readabilityHandler = nil

                let stderrString = String(data: stderrData.value, encoding: .utf8) ?? ""

                if timedOut.isSet {
                    continuation.resume(throwing: ConversionError.timedOut(
                        minutes: Int(timeoutInterval / 60)
                    ))
                } else if proc.terminationStatus == 0 {
                    do {
                        let output = try JSONDecoder().decode(ConversionOutput.self, from: stdoutData.value)
                        continuation.resume(returning: output)
                    } catch {
                        continuation.resume(throwing: ConversionError.malformedOutput(error.localizedDescription))
                    }
                } else {
                    continuation.resume(throwing: ConversionError.processFailed(
                        exitCode: proc.terminationStatus,
                        stderr: stderrString
                    ))
                }
            }

            do {
                try process.run()
            } catch {
                continuation.resume(throwing: ConversionError.launchFailed(error.localizedDescription))
                return
            }
            DispatchQueue.global().asyncAfter(
                deadline: .now() + timeoutInterval, execute: timeout
            )
            // A cancellation that arrived before the process was running had
            // nothing to stop (see onCancel below), so honour it here.
            if Task.isCancelled {
                process.terminate()
            }
          }
        } onCancel: {
            // `terminate()` raises on a process that was never launched.
            if process.isRunning {
                process.terminate()
            }
        }
    }
}

/// Small thread-safe flag: set from the timeout's queue, read from the
/// process's termination handler.
private final class SynchronizedFlag: @unchecked Sendable {
    private var value = false
    private let lock = NSLock()

    func set() {
        lock.lock()
        value = true
        lock.unlock()
    }

    var isSet: Bool {
        lock.lock()
        defer { lock.unlock() }
        return value
    }
}

/// Small thread-safe byte buffer used to accumulate pipe output from the
/// readabilityHandler callbacks, which fire on a background queue.
private final class SynchronizedData: @unchecked Sendable {
    private var data = Data()
    private let lock = NSLock()

    func append(_ chunk: Data) {
        lock.lock()
        data.append(chunk)
        lock.unlock()
    }

    var value: Data {
        lock.lock()
        defer { lock.unlock() }
        return data
    }
}

/// The driver's stderr with the progress lines taken out as they arrive.
private final class SynchronizedStderr: @unchecked Sendable {
    private var errors = Data()
    private var filter = ProgressLineFilter()
    private let lock = NSLock()

    func append(_ chunk: Data) -> [ConversionProgress] {
        lock.lock()
        defer { lock.unlock() }
        let (reports, rest) = filter.feed(chunk)
        errors.append(rest)
        return reports
    }

    /// The error text alone.
    var value: Data {
        lock.lock()
        defer { lock.unlock() }
        return errors + filter.remainder
    }
}

// MARK: - Website import

/// How a website import writes its pages.
enum WebImportLayout {
    /// One `.md` file per page, plus an `index.md`.
    case separateFiles
    /// Every page in a single `<name>.md`.
    case singleFile(name: String)
}

/// Result of `web_import.py`, decoded from its JSON stdout
/// (`convertFromSnakeCase`: `out_dir` -> `outDir`, `linked_files` -> `linkedFiles`).
struct WebImportResult: Decodable {
    struct Page: Decodable, Identifiable {
        let url: String
        let file: String?
        let title: String?
        /// "ok", "failed" or "skipped".
        let status: String
        let note: String
        var id: String { url }
    }

    /// A document (PDF, Office file, ...) linked from an imported page. It is
    /// not converted by the import; the user can open or download it.
    struct LinkedFile: Decodable, Identifiable {
        let url: String
        let fromPage: String?
        var id: String { url }
    }

    let outDir: String
    let written: Int
    let failed: Int
    let skipped: Int
    let notes: [String]
    let linkedFiles: [LinkedFile]
    let pages: [Page]
}

extension ConversionService {

    /// Fetches the given pages and writes them as Markdown into `outputFolder`
    /// by running `web_import.py` (next to `convert_driver.py`). This is the
    /// one operation that uses the network, and only for addresses the user
    /// supplied. `addresses` go through a temporary file rather than the
    /// command line so a pasted line can never be read as an option.
    func importWebsite(
        addresses: [String],
        sitemap: String?,
        outputFolder: URL,
        layout: WebImportLayout,
        renderScripts: Bool = true
    ) async throws -> WebImportResult {
        let script = driverPath.deletingLastPathComponent().appendingPathComponent("web_import.py")
        guard FileManager.default.fileExists(atPath: script.path) else {
            throw ConversionError.driverScriptNotFound
        }

        var arguments = [script.path, "--out", outputFolder.path]
        var listFile: URL?
        if !addresses.isEmpty {
            let file = FileManager.default.temporaryDirectory
                .appendingPathComponent("web-import-\(UUID().uuidString).txt")
            try addresses.joined(separator: "\n").write(to: file, atomically: true, encoding: .utf8)
            listFile = file
            arguments += ["--urls", file.path]
        }
        if let sitemap, !sitemap.isEmpty {
            arguments.append("--sitemap=\(sitemap)")
        }
        if !renderScripts {
            arguments.append("--render=never")
        }
        if case .singleFile(let name) = layout {
            arguments.append("--single=\(name)")
        }
        defer { if let listFile { try? FileManager.default.removeItem(at: listFile) } }

        let process = Process()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                process.executableURL = pythonPath
                process.arguments = Self.pythonOptions + arguments

                let stdoutPipe = Pipe()
                let stderrPipe = Pipe()
                process.standardOutput = stdoutPipe
                process.standardError = stderrPipe
                let stdoutData = SynchronizedData()
                let stderrData = SynchronizedData()
                stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
                    let data = handle.availableData
                    if !data.isEmpty { stdoutData.append(data) }
                }
                stderrPipe.fileHandleForReading.readabilityHandler = { handle in
                    let data = handle.availableData
                    if !data.isEmpty { stderrData.append(data) }
                }

                process.terminationHandler = { proc in
                    stdoutPipe.fileHandleForReading.readabilityHandler = nil
                    stderrPipe.fileHandleForReading.readabilityHandler = nil
                    // The script exits 1 when nothing could be imported but
                    // still prints its report, which explains why; so a
                    // readable report wins over the exit code.
                    let decoder = JSONDecoder()
                    decoder.keyDecodingStrategy = .convertFromSnakeCase
                    if let result = try? decoder.decode(WebImportResult.self, from: stdoutData.value) {
                        continuation.resume(returning: result)
                    } else if proc.terminationStatus == 0 {
                        continuation.resume(throwing: ConversionError.malformedOutput("the import report could not be read"))
                    } else {
                        continuation.resume(throwing: ConversionError.processFailed(
                            exitCode: proc.terminationStatus,
                            stderr: String(data: stderrData.value, encoding: .utf8) ?? ""
                        ))
                    }
                }

                do {
                    try process.run()
                } catch {
                    continuation.resume(throwing: ConversionError.launchFailed(error.localizedDescription))
                    return
                }
                if Task.isCancelled { process.terminate() }
            }
        } onCancel: {
            if process.isRunning { process.terminate() }
        }
    }
}
