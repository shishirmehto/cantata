import Foundation
import Testing
@testable import CantataClient
@testable import CantataCore

/// When the client may tell the brain that keyboard focus has settled after a command. A report of
/// the focus from before the command would let Return press something the safety gate did not judge.
@Suite struct FocusWatchTests {
    final class Clock { var t = 0.0 }

    /// Runs `line` in the fake app on a clock of its own, looking every 25 ms as the client does.
    /// Returns the field that settled and how long after the command.
    func settle(_ line: String, focus: AXNode, done: AXNode? = nil, _ set: (FakeApp) -> Void = { _ in }) throws -> (field: AXNode, after: Double)? {
        let clock = Clock()
        let app = FakeApp(focus: focus, clock: { clock.t })
        set(app)
        let cmd = try #require(CommandParser.parse(line, width: 1280, height: 800)?.command)
        guard var watch = FocusWatch(cmd, at: .zero, before: app.focused(), in: app) else { return nil }
        watch.done = done
        if case .type(let text) = cmd { app.type(text, 0) } else { try app.post(OSEvent(.mouseDown), to: .system) }
        while clock.t < FocusWatch.giveUp {
            if let field = watch.look(app, now: { clock.t }) { return (field, clock.t) }
            clock.t += 0.025
        }
        return nil
    }

    @Test(arguments: [0.02, 0.1, 0.25, 0.5, 1.0]) func aClickSettlesOnceTheClickedFieldHasTakenFocus(delay: Double) throws {
        let s = try #require(try settle("click 20 20", focus: FakeApp.search) { $0.clickMoves = [(delay, FakeApp.message)] })
        #expect(s.field == FakeApp.message)
        #expect(s.after >= delay + 0.1 && s.after <= delay + 0.16)
    }

    @Test func theFocusFromBeforeTheClickNeverSettles() throws {
        // The click may still move focus: nothing yet, or later than anyone waits.
        #expect(try settle("click 20 20", focus: FakeApp.search) == nil)
        #expect(try settle("click 20 20", focus: FakeApp.search) { $0.clickMoves = [(2, FakeApp.deleteButton)] } == nil)
        // The clicked field had focus already: that focus is no sign that the click was handled.
        #expect(try settle("click 20 20", focus: FakeApp.message) == nil)
    }

    @Test func aFieldThatFocusOnlyPassesThroughNeverSettles() throws {
        #expect(try settle("click 20 20", focus: FakeApp.search) { $0.clickMoves = [(0.02, FakeApp.message), (0.1, FakeApp.deleteButton)] } == nil)
        // A menu closes and focus goes back to a field nobody clicked, before a dialog opens.
        #expect(try settle("click 20 20", focus: FakeApp.search) {
            $0.clicked = FakeApp.menuItem
            $0.clickMoves = [(0.02, FakeApp.message), (0.6, FakeApp.deleteButton)]
        } == nil)
    }

    @Test(arguments: [0.0, 0.1, 0.5, 1.0]) func typedTextSettlesOnceAllOfItIsInTheField(delay: Double) throws {
        let s = try #require(try settle("type \"hello world\"", focus: FakeApp.message) { $0.typingTakes = delay })
        #expect(s.field == FakeApp.message)
        #expect(s.after >= delay + 0.1 && s.after <= delay + 0.16)
    }

    @Test func typedTextThatHasNotAllArrivedOrMovesFocusNeverSettles() throws {
        #expect(try settle("type \"hello world\"", focus: FakeApp.message) { $0.typingTakes = 2 } == nil)
        #expect(try settle("type \"hello world\"", focus: FakeApp.message) { $0.type("hel", 0.05); $0.typingTakes = 2 } == nil)
        // Text of the line before, as long as this one, is still arriving.
        #expect(try settle("type \"hello\"", focus: FakeApp.message) { $0.type("there", 0.05); $0.typingTakes = 0.12 } == nil)
        // A code field that jumps to the next one when it is full.
        #expect(try settle("type \"1234\"", focus: FakeApp.message) { $0.typeMoves = [(0.02, FakeApp.search)] } == nil)
    }

    @Test func aFieldThatAccessibilityFilledOrFocusedNeedsNoOtherProof() throws {
        let quiet: (FakeApp) -> Void = { $0.givesProof = false }
        #expect(try settle("click 20 20", focus: FakeApp.message, done: FakeApp.message, quiet)?.field == FakeApp.message)
        #expect(try settle("type \"hello world\"", focus: FakeApp.message, done: FakeApp.message, quiet)?.field == FakeApp.message)
        #expect(try settle("click 20 20", focus: FakeApp.search, done: FakeApp.message, quiet) == nil)  // focus went elsewhere
    }

    @Test func buttonsPasswordsAndSilentAppsNeverSettle() throws {
        for node in [FakeApp.deleteButton, FakeApp.password] {
            #expect(try settle("click 20 20", focus: FakeApp.search, done: node) { $0.clicked = node; $0.clickMoves = [(0.02, node)] } == nil)
        }
        #expect(try settle("click 20 20", focus: FakeApp.search) { $0.clickMoves = [(0.02, FakeApp.message)]; $0.givesProof = false } == nil)
    }

    @Test(arguments: ["press return", "press tab", "press cmd+l", "type \"a\\tb\"", "type \"send it\\n\"", "drag 1 1 40 40", "open \"Notes\"", "click 20 20 right"])
    func linesWithNoProofAreLeftToTheOrdinaryReports(line: String) throws {
        let cmd = try #require(CommandParser.parse(line, width: 1280, height: 800)?.command)
        #expect(!FocusWatch.covers(cmd))
    }
}

/// The same through the client session: what the brain is told, and which lines run.
@Suite(.serialized) @MainActor struct FocusReportTests {
    /// A Drive session on a fake app, with no brain, no screen and no real input.
    final class Rig {
        let app: FakeApp
        let session: ClientSession
        var sent: [Envelope] = []
        var states: [JSONValue] { sent.filter { $0.type == EventType.clientState }.map(\.data) }
        var settled: [JSONValue] { states.compactMap { $0["ax_focus"] }.filter { $0["settled"]?.bool == true } }
        var results: [JSONValue] { sent.filter { $0.type == EventType.commandResults }.compactMap { $0.data["results"]?.array?.first } }

        init(_ app: FakeApp) {
            self.app = app
            var config = SessionConfig()
            config.mode = .drive
            config.driveConsent = true
            session = ClientSession(config: config, poster: app)
            session.latest = Mapping(shotW: 1280, shotH: 800, display: DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 1280, heightPt: 800, scale: 1))
            session.focusSource = { app }
            session.connection.sentTap = { [unowned self] in self.sent.append($0) }
        }

        func run(_ n: Int, _ line: String, focusAfter: String? = nil) {
            session.queue.append(WireCommand(cmdID: "c_\(n)", line: line, mode: "drive", focusAfter: focusAfter))
            session.pump()
        }

        /// Lets the session's half-second timer run for `seconds`, or until `done`.
        func wait(_ seconds: Double, until done: () -> Bool = { false }) async throws {
            var tick = 0.5
            for i in 0..<Int(seconds / 0.01) where !done() {
                if Double(i) * 0.01 >= tick { session.publishState(); tick += 0.5 }
                try await Task.sleep(nanoseconds: 10_000_000)
            }
        }
    }

    func app(_ set: (FakeApp) -> Void = { _ in }) -> FakeApp {
        let app = FakeApp(focus: FakeApp.search)
        app.clickMoves = [(0.05, FakeApp.message)]
        set(app)
        return app
    }

    @Test func aSettledFieldIsReportedOnceAndNamesTheCommand() async throws {
        let on = Rig(app()), off = Rig(app { $0.givesProof = false })
        for rig in [on, off] {
            rig.run(1, "click 20 20")
            try await rig.wait(2.2)
        }
        let first = try #require(on.settled.first)
        #expect(first["role"]?.string == "AXTextArea" && first["title"]?.string == "Message" && first["after_cmd"]?.string == "c_1")
        #expect(off.settled.isEmpty)
        #expect(on.states.count <= off.states.count + 1)
    }

    @Test func aLineJudgedByASettledFocusRunsOnlyWhileThatFieldHasFocus() async throws {
        let rig = Rig(app())
        rig.run(1, "click 20 20")
        try await rig.wait(5) { !rig.settled.isEmpty }
        rig.run(2, "press return", focusAfter: "c_1")
        try await rig.wait(5) { rig.results.count == 2 }
        #expect(rig.results.last?["ok"]?.bool == true && rig.app.arrived.last?.what == "return on Message")

        // A dialog takes focus after the report, before the Return.
        let late = Rig(app { $0.clickMoves = [(0.05, FakeApp.message), (0.9, FakeApp.deleteButton)] })
        late.run(1, "click 20 20")
        try await late.wait(5) { late.app.focused() == FakeApp.deleteButton }
        late.run(2, "press return", focusAfter: "c_1")
        try await late.wait(5) { late.results.count == 2 }
        #expect(late.results.last?["error"]?.string == "stale_target" && late.app.arrived.map(\.what) == ["click"])
    }

    @Test func twoCommandsCloseTogetherReportOnlyTheLastOne() async throws {
        let rig = Rig(app())
        rig.run(1, "click 20 20")
        rig.run(2, "type \"hi\"")
        try await rig.wait(1.6)
        #expect(rig.app.arrived.map(\.what) == ["click", "type on Search"])
        // The text went to the old field, which then lost focus: that proves nothing about the new one.
        #expect(rig.settled.isEmpty)
        #expect(rig.states.last?["ax_focus"]?["after_cmd"]?.string == "c_2")
    }

    @Test func anAppThatHangsNeitherStallsTheClientNorSettles() async throws {
        let rig = Rig(app { $0.hangs = true })
        let start = ProcessInfo.processInfo.systemUptime
        rig.run(1, "click 20 20")
        let blocked = ProcessInfo.processInfo.systemUptime - start
        try await rig.wait(1.6)
        #expect(blocked < 0.09)  // one call to the app takes 0.1 s
        #expect(rig.results.first?["ok"]?.bool == true && rig.app.arrived.map(\.what) == ["click"])
        #expect(rig.settled.isEmpty)
        // A line that was judged by a settled field is refused when the app does not say who has focus.
        rig.run(2, "press return", focusAfter: "c_1")
        try await rig.wait(5) { rig.results.count == 2 }
        #expect(rig.results.last?["error"]?.string == "stale_target" && rig.app.arrived.count == 1)
    }
}
