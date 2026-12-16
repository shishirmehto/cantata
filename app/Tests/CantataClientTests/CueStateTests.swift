import CoreGraphics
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
        #expect(!m.cueShown)
    }

    @Test func openMicrophoneShowsListening() {
        let m = BuddyModel()
        m.microphoneOpen = true
        m.setLabel("Listening")
        #expect(m.state == .listening)
        #expect(m.labelText == "Listening")
        #expect(m.cueShown)
    }

    @Test func doneStaysUpWhenTheBrainRestsRightAfter() {
        let m = BuddyModel()
        m.setLabel("Working", detail: "Typing in Search")
        m.set(state: .done)
        m.setLabel("Listening")
        #expect(m.state == .done)
        #expect(m.cueShown)
    }

    @Test func errorStaysUpWhenTheBrainRestsRightAfter() {
        let m = BuddyModel()
        m.setLabel("Working")
        m.showError("Can't find Search")
        m.setLabel("Listening")
        #expect(m.state == .error)
        #expect(m.labelText == "Can't find Search")
    }

    @Test func cueShowsWhileWorkingAndForASpokenAnswer() {
        let m = BuddyModel()
        m.setLabel("Working")
        #expect(m.cueShown)
        m.set(state: .idle)
        #expect(!m.cueShown)
        m.say("Found Jev. One result.")
        #expect(m.cueShown)
    }

    @Test func hiddenBuddySettingHidesTheCue() {
        let m = BuddyModel()
        m.visible = false
        m.setLabel("Working")
        #expect(!m.cueShown)
    }

    @Test func errorMidTaskFallsBackToWhatTheBrainIsDoing() {
        let m = BuddyModel()
        m.setLabel("Working", detail: "Typing in Search")
        m.showError("No speech heard")
        m.advance(pointer: .zero, now: BuddyModel.now + 5)
        #expect(m.state == .working)
        #expect(m.labelText == "Typing in Search")
        #expect(m.cueShown)
    }

    @Test func deniedConfirmationFallsBackToWhatTheBrainIsDoing() {
        let m = BuddyModel()
        m.setLabel("Working")
        m.requestConfirm(id: "c1", summary: "Press Search", countdown: 3)
        m.answerConfirm(false)
        #expect(m.state == .working)
    }

    @Test func resetAfterTheTaskEndsHidesTheCue() {
        let m = BuddyModel()
        m.setLabel("Working")
        m.set(state: .done)
        m.setLabel("Listening")
        m.advance(pointer: .zero, now: BuddyModel.now + 5)
        #expect(m.state == .idle)
        #expect(!m.cueShown)
    }
}
