import CantataClient
import CantataCore
import Foundation

/// One run of a `cantata` subcommand with the installed brain's Python. It
/// reads the output and writes the input off the main thread. `line` and `end`
/// come on the main thread, and not at all once cancelled.
final class ToolRun {
    private let process = Process()
    private var cancelled = false

    /// Throws when this Mac has no brain to run it with.
    static func start(_ arguments: [String], input: Data? = nil, line: @escaping (String) -> Void,
                      end: @escaping (Bool) -> Void) throws -> ToolRun {
        ToolRun(try BrainProcess.tool(arguments), input: input, line: line, end: end)
    }

    init(_ command: BrainLaunch.Command, input: Data? = nil, line: @escaping (String) -> Void, end: @escaping (Bool) -> Void) {
        let out = Pipe()
        process.executableURL = URL(fileURLWithPath: command.executable)
        process.arguments = command.arguments
        process.standardOutput = out
        process.standardError = FileHandle.nullDevice
        let stdin = input.map { _ in Pipe() }
        process.standardInput = stdin ?? FileHandle.nullDevice
        guard (try? process.run()) != nil else {
            onMain { end(false) }
            return
        }
        if let input, let h = stdin?.fileHandleForWriting {
            // A tool that exits before it read everything must not end the app with SIGPIPE.
            _ = fcntl(h.fileDescriptor, F_SETNOSIGPIPE, 1)
            DispatchQueue.global().async {
                try? h.write(contentsOf: input)
                try? h.close()
            }
        }
        DispatchQueue.global().async { [self] in
            var buffer = Data()
            while case let d = out.fileHandleForReading.availableData, !d.isEmpty {
                buffer.append(d)
                while let nl = buffer.firstIndex(of: 10) {
                    let text = String(decoding: buffer[..<nl], as: UTF8.self)
                    buffer.removeSubrange(...nl)
                    onMain { line(text) }
                }
            }
            process.waitUntilExit()
            let ok = process.terminationStatus == 0
            onMain { end(ok) }
        }
    }

    func cancel() {
        cancelled = true
        if process.isRunning { process.terminate() }
    }

    private func onMain(_ f: @escaping () -> Void) {
        DispatchQueue.main.async { [self] in if !cancelled { f() } }
    }
}
