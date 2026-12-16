import Testing
@testable import CantataClient

/// What the Cue shows when the brain's label changes. The brain calls its rest
/// state "Listening" even while the microphone is closed (docs/statecharts/cue).
@Suite struct CueStateTests {
    @Test func brainAtRestWithMicrophoneClosedShowsNothing() {
        let m = BuddyModel()
        m.setLabel("Listening")
        #expect(m.state == .idle)
        #expect(m.labelText == "")
    }
}
