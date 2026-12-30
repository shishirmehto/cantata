import ApplicationServices
import Foundation
@testable import CantataClient
@testable import CantataCore

/// An app that is only a timeline of where its focus and carets are. It takes the input the
/// client posts and answers its questions about focus, so no test reads or drives a real app.
final class FakeApp: FocusSource, EventPoster, @unchecked Sendable {
    static let message = AXNode.application(pid: 900_001)
    static let search = AXNode.application(pid: 900_002)
    static let deleteButton = AXNode.application(pid: 900_003)
    static let password = AXNode.application(pid: 900_004)
    static let menuItem = AXNode.application(pid: 900_005)
    static let names: [(AXNode, role: String, title: String)] = [
        (message, "AXTextArea", "Message"), (search, "AXTextField", "Search"), (deleteButton, "AXButton", "Delete selected"),
        (password, "AXSecureTextField", "Password"), (menuItem, "AXMenuItem", "Reply"),
    ]

    let pid: pid_t = 900_000
    /// What a click lands on, and what it does to focus: seconds after it, and the element that takes focus.
    var clicked: AXNode? = message
    var clickMoves: [(after: Double, to: AXNode)] = []
    /// When typed text is in the field, and what typing does to focus.
    var typingTakes = 0.03
    var typeMoves: [(after: Double, to: AXNode)] = []
    /// False: the app says nothing that proves it handled a command, so the client reports as it did before.
    var givesProof = true
    /// The app does not answer: every call waits for the 0.1 s limit.
    var hangs = false

    private let clock: () -> Double
    private let lock = NSLock()
    private var focus: [(at: Double, on: AXNode)]
    private var carets: [(at: Double, in: AXNode, by: Int)] = []
    private var log: [(at: Double, what: String)] = []

    init(focus: AXNode, clock: @escaping () -> Double = { ProcessInfo.processInfo.systemUptime }) {
        self.clock = clock
        self.focus = [(-1, focus)]
    }

    func focus(at t: Double) -> AXNode { lock.withLock { focus.filter { $0.at <= t }.max { $0.at < $1.at }!.on } }
    /// The input that arrived, and the element that got it: "click", "type on Search", "return on Message".
    var arrived: [(at: Double, what: String)] { lock.withLock { log } }

    func post(_ e: OSEvent, to _: PostTarget) throws {
        let t = clock()
        switch e.kind {
        case .mouseDown: move(clickMoves, "click", t)
        case .unicode: type(e.text ?? "", t)
        case .keyDown where e.key == "return":
            let on = name(focus(at: t)).title
            lock.withLock { log.append((t, "return on \(on)")) }
        default: break
        }
    }

    func type(_ text: String, _ t: Double) {
        let on = focus(at: t)
        lock.withLock { carets.append((t + typingTakes, on, text.utf16.count)) }
        move(typeMoves, "type on \(name(on).title)", t)
    }

    private func move(_ moves: [(after: Double, to: AXNode)], _ what: String, _ t: Double) {
        lock.withLock {
            log.append((t, what))
            focus += moves.map { (t + $0.after, $0.to) }
        }
    }

    private func answer<T>(_ value: () -> T?) -> T? {
        guard hangs else { return value() }
        usleep(100_000)
        return nil
    }

    private func name(_ n: AXNode) -> (role: String, title: String) { Self.names.first { $0.0 == n }.map { ($0.role, $0.title) } ?? ("", "") }

    func focused() -> AXNode? { answer { focus(at: clock()) } }
    func caret(in field: AXNode) -> Int? {
        answer {
            let t = clock()
            return givesProof ? lock.withLock { carets.filter { $0.in == field && $0.at <= t }.reduce(7) { $0 + $1.by } } : nil
        }
    }
    func element(at _: CGPoint) -> AXNode? { answer { givesProof ? clicked : nil } }
    func holds(_ field: AXNode, _ node: AXNode) -> Bool { field == node }
    func takesText(_ node: AXNode) -> Bool { node == Self.message || node == Self.search }
    func describe(_ focused: AXNode) -> (role: String, title: String, context: String) {
        let n = name(focused)
        return (n.role, n.title, "")
    }
}
