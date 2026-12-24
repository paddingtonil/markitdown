// Run by tests/pipe_drain_test.sh. 1,500 processes that write 15 KB and exit at
// once: every byte must arrive. "old" is the reading that took the exit for the
// end of the output; it is here to show that the test can fail.
import Foundation

final class Received: @unchecked Sendable {
    private var bytes = 0
    private let lock = NSLock()
    func add(_ data: Data) { lock.lock(); bytes += data.count; lock.unlock() }
    var count: Int { lock.lock(); defer { lock.unlock() }; return bytes }
}

func start(_ path: String, _ arguments: [String], _ output: Pipe, exited: @escaping () -> Void) {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: path)
    process.arguments = arguments
    process.standardOutput = output
    process.terminationHandler = { _ in exited() }
    try! process.run()
}

func incomplete(runs: Int, draining: Bool) -> Int {
    let short = Received(), all = DispatchGroup(), atOnce = DispatchSemaphore(value: 8)
    for _ in 0..<runs {
        atOnce.wait()
        all.enter()
        let pipe = Pipe(), received = Received(), drain = PipeDrain()
        if draining {
            drain.read(pipe) { received.add($0) }
        } else {
            pipe.fileHandleForReading.readabilityHandler = { received.add($0.availableData) }
        }
        start("/usr/bin/head", ["-c", "15000", "/dev/zero"], pipe) {
            if draining { drain.finish() } else { pipe.fileHandleForReading.readabilityHandler = nil }
            if received.count != 15000 { short.add(Data([1])) }
            atOnce.signal()
            all.leave()
        }
    }
    all.wait()
    return short.count
}

print("old reading: \(incomplete(runs: 1500, draining: false)) of 1500 incomplete")
let lost = incomplete(runs: 1500, draining: true)
print(lost == 0 ? "PASS" : "FAIL", "new reading: \(lost) of 1500 incomplete")

// A child left behind keeps the pipe open; the wait has to end all the same.
let pipe = Pipe(), received = Received(), drain = PipeDrain(), ended = DispatchSemaphore(value: 0)
drain.read(pipe) { received.add($0) }
let began = Date()
start("/bin/sh", ["-c", "echo hi; sleep 5 &"], pipe) { drain.finish(within: 1); ended.signal() }
ended.wait()
let waited = Date().timeIntervalSince(began)
let bounded = waited < 3 && received.count == 3
print(bounded ? "PASS" : "FAIL", "a pipe kept open is given up after the limit")
exit(lost == 0 && bounded ? 0 : 1)
