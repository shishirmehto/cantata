import ApplicationServices
import Testing
@testable import CantataClient
@testable import CantataCore

@Suite struct TypedNewlineBackgroundTests {
    @Test func aTypedNewlineIsNeverInsertedAsText() throws {
        let ex = Executor(mode: .background, poster: RecordingPoster())
        ex.axTypeSettleTimeout = 0.05
        ex.axTypeSleep = { _ in }
        var value = ""
        var sets: [(String, String)] = []
        // An address-bar-like text field that accepts AXSelectedText.
        let field = Executor.AXTextField(
            readValue: { value },
            isSettable: { $0 == kAXSelectedTextAttribute || $0 == kAXValueAttribute },
            set: { a, v in sets.append((a, v)); value += v; return true },
            summary: { ["role": "AXTextField"] })
        var held = HeldState()
        let planned = try EventPlanner.plan(.type(text: "example.com\n"), mapping: nil, held: &held)
        let out = ex.axType("example.com\n", field: field, planned: planned)
        #expect(out == nil)  // falls through to the planned events, which press Return
        #expect(sets.isEmpty)
    }
}
