import Foundation
import Testing
@testable import CantataClient
@testable import CantataCore

/// The client half of scripts/bench_focus_wait.py: the real client session on a fake app, against
/// real brains on loopback ports. It posts no input and reads no app and no screen. The script
/// sets CANTATA_FOCUS_BENCH to its plan, runs this once, and reads one JSON line per run.
@Suite(.serialized) @MainActor struct FocusWaitBench {
    struct Plan: Codable {
        struct Run: Codable {
            var url: String
            var givesProof: Bool
            /// Seconds after the click at which focus goes to the clicked field, and then to a Delete button.
            var focus: Double
            var thenDelete: Double?
        }
        var out: String
        var runs: [Run]
    }
    nonisolated static let plan = ProcessInfo.processInfo.environment["CANTATA_FOCUS_BENCH"]

    @Test(.enabled(if: FocusWaitBench.plan != nil)) func run() async throws {
        let plan = try JSONDecoder().decode(Plan.self, from: Data(contentsOf: URL(fileURLWithPath: #require(Self.plan))))
        for run in plan.runs {
            let app = FakeApp(focus: FakeApp.search)
            app.givesProof = run.givesProof
            app.clickMoves = [(run.focus, FakeApp.message)] + (run.thenDelete.map { [($0, FakeApp.deleteButton)] } ?? [])
            var config = SessionConfig()
            config.brainURL = try #require(URL(string: run.url))
            config.mode = .drive
            config.driveConsent = true
            config.captureEnabled = false
            config.blankFrames = true
            let s = ClientSession(config: config, poster: app)
            s.focusSource = { app }
            var states = 0, over = false
            var closed: String?
            s.connection.sentTap = { if $0.type == EventType.clientState { states += 1 } }
            s.events.say = { if $0 == "bench done" { over = true } }
            // Not s.start(): in Drive it listens to the real mouse and keyboard.
            s.connection.onOpen = { [weak s] in s?.opened() }
            s.connection.onEvent = { [weak s] in s?.handle($0) }
            s.connection.onClose = { closed = $0 }
            s.connection.connect()
            let end = Date().addingTimeInterval(30)
            while !over, closed == nil, Date() < end { try await Task.sleep(nanoseconds: 5_000_000) }
            s.close()
            var row: [String: Any] = ["states": states, "arrived": app.arrived.map { [$0.at, $0.what] as [Any] }]
            if let closed { row["error"] = closed } else if !over { row["error"] = "timeout" }
            let line = try JSONSerialization.data(withJSONObject: row) + Data("\n".utf8)
            let out = try FileHandle(forWritingTo: URL(fileURLWithPath: plan.out))
            try out.seekToEnd()
            try out.write(contentsOf: line)
            try out.close()
        }
    }
}
