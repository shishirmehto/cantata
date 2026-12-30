import AppKit
import ApplicationServices
import CantataCore

extension AXNode: Equatable {
    public static func == (a: AXNode, b: AXNode) -> Bool { CFEqual(a.element, b.element) }
}

/// What the client asks an app about keyboard focus. A call can wait on an app that hangs, so none
/// runs on the main thread. Tests stand in for the app.
protocol FocusSource {
    var pid: pid_t { get }
    /// nil when nothing has focus or the app did not answer.
    func focused() -> AXNode?
    /// Where the caret is in a text field, in UTF-16 units. It never leaves the client.
    func caret(in field: AXNode) -> Int?
    func element(at point: CGPoint) -> AXNode?
    /// `node` is `field`, or lies in it.
    func holds(_ field: AXNode, _ node: AXNode) -> Bool
    /// A text field that is no password field.
    func takesText(_ node: AXNode) -> Bool
    func describe(_ focused: AXNode) -> (role: String, title: String, context: String)
}

/// The real app, over accessibility. A call that gets no answer ends after 0.1 s.
struct AppFocus: FocusSource {
    let pid: pid_t
    let root: AXNode

    init(pid: pid_t) {
        self.pid = pid
        root = Self.bounded(.application(pid: pid))
    }

    static func bounded(_ n: AXNode) -> AXNode {
        AXUIElementSetMessagingTimeout(n.element, 0.1)
        return n
    }

    func focused() -> AXNode? { root.focused.map(Self.bounded) }

    func caret(in field: AXNode) -> Int? {
        guard let v = field.attr(kAXSelectedTextRangeAttribute), CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        var range = CFRange()
        return AXValueGetValue(v as! AXValue, .cfRange, &range) ? range.location : nil
    }

    func element(at point: CGPoint) -> AXNode? { root.element(at: point).map(Self.bounded) }

    func holds(_ field: AXNode, _ node: AXNode) -> Bool {
        var n: AXNode? = node
        for _ in 0..<8 {
            guard let c = n else { return false }
            if c == field { return true }
            n = c.parent.map(Self.bounded)
        }
        return false
    }

    func takesText(_ node: AXNode) -> Bool { node.isText && !node.isSecure }

    func describe(_ focused: AXNode) -> (role: String, title: String, context: String) { AXSearch.describe(focused: focused) }
}

/// Finds the moment from which a read of the focus is no longer the focus from before a command.
/// An app answers reads before it has handled the command, so two reads that agree prove nothing.
/// These do:
/// - accessibility did the command and the app confirmed it (`done`),
/// - the click landed in the text field that has taken focus since,
/// - the typed text moved the caret of the focused field by its own length.
/// The field must then keep focus for `hold`: a page may move focus on as it handles the click.
/// With no proof the client reports focus once a second as always, and the brain waits longer.
struct FocusWatch {
    enum Act: Equatable {
        case click(under: AXNode?)
        case type(caret: Int?, units: Int)
    }

    static let hold = 0.1
    /// The brain trusts an ordinary report from here on (FOCUS_REPORT_LAG_S in dispatch.py).
    static let giveUp = 1.2

    let before: AXNode?
    let act: Act
    var done: AXNode?
    private var field: AXNode?
    private var since = 0.0

    /// False for a command whose effect on focus has no such proof: a shortcut, Return, typed text
    /// with a Tab or a line break, a drag, `open`.
    static func covers(_ cmd: Command) -> Bool {
        switch cmd {
        case .click(_, _, .left, _), .double: return true
        case .type(let text): return !text.unicodeScalars.contains { CharacterSet.controlCharacters.union(.newlines).contains($0) }
        default: return false
        }
    }

    /// Call it just before the command runs, with the focus at that moment.
    init?(_ cmd: Command, at point: CGPoint?, before: AXNode?, in app: FocusSource) {
        guard Self.covers(cmd) else { return nil }
        self.before = before
        if case .type(let text) = cmd {
            act = .type(caret: before.flatMap(app.caret(in:)), units: text.utf16.count)
        } else {
            act = .click(under: before == nil ? nil : point.flatMap(app.element(at:)))
        }
    }

    /// One look at the app: the focused field once it has settled, else nil.
    mutating func look(_ app: FocusSource, now: () -> Double) -> AXNode? {
        let start = now()
        guard let focus = app.focused(), proven(focus, app) else {
            field = nil
            return nil
        }
        if focus != field { (field, since) = (focus, now()) }
        return start - since >= Self.hold ? focus : nil
    }

    /// Asked again at every look: text of an earlier line that is still arriving moves the caret on.
    private func proven(_ focus: AXNode, _ app: FocusSource) -> Bool {
        if focus != done {
            guard let before else { return false }
            switch act {
            case .click(let under):
                guard focus != before, let under, focus == field || app.holds(focus, under) else { return false }
            case .type(let caret, let units):
                guard focus == before, let caret, app.caret(in: focus) == caret + units else { return false }
            }
        }
        return focus == field || app.takesText(focus)
    }
}
