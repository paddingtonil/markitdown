import Foundation

/// Reads a process's pipes while it runs, and to their end once it has exited.
///
/// The exit of a process and the reading of its output are reported on
/// different queues, in either order. Taking the exit as the end of the output
/// lost whatever was still in the pipe: 9 of 20 finished conversions were shown
/// as failed with "unreadable output". Only an empty read is the end.
final class PipeDrain: @unchecked Sendable {
    private let open = DispatchGroup()
    private var handles: [FileHandle] = []

    /// Passes each piece of the pipe's output to `receive`, in order.
    func read(_ pipe: Pipe, receive: @escaping @Sendable (Data) -> Void) {
        let handle = pipe.fileHandleForReading
        handles.append(handle)
        open.enter()
        handle.readabilityHandler = { [open] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                open.leave()
            } else {
                receive(data)
            }
        }
    }

    /// Call after the process has exited: returns when everything it wrote has
    /// been received. The limit is for a process that left a child of its own
    /// behind, which keeps the pipe open.
    func finish(within limit: TimeInterval = 10) {
        if open.wait(timeout: .now() + limit) == .timedOut {
            handles.forEach { $0.readabilityHandler = nil }
        }
    }
}
