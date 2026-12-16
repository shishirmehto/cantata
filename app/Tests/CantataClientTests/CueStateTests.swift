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

    // Found by pstack interrogate: the brain's real event orders.

    @Test func liveDoneStaysUpForItsFourSeconds() {
        let m = BuddyModel()
        m.microphoneOpen = true
        m.setLabel("Working")
        m.set(state: .done)  // task.updated done
        m.setLabel("Listening")  // plan() ends
        #expect(m.state == .done)
        m.advance(pointer: .zero, now: BuddyModel.now + 5)
        #expect(m.state == .listening)
    }

    @Test func liveErrorStaysUpForItsFourSeconds() {
        let m = BuddyModel()
        m.microphoneOpen = true
        m.setLabel("Working")
        m.showError("Can't find Search")
        m.setLabel("Listening")
        #expect(m.state == .error)
    }

    @Test func pausedShowsThenHides() {
        let m = BuddyModel()
        m.set(state: .paused, text: "Stopped")  // Esc
        m.setLabel("Paused")  // Session.stop()
        #expect(m.state == .paused && m.cueShown)
        m.advance(pointer: .zero, now: BuddyModel.now + 5)
        #expect(!m.cueShown)
    }

    @Test func deniedConfirmationDoesNotShowWaiting() {
        let m = BuddyModel()
        m.setLabel("Working")
        m.setLabel("Waiting for you")  // dispatch.ask, before confirm.request
        m.requestConfirm(id: "c1", summary: "Press Search", countdown: 3)
        m.answerConfirm(false)
        #expect(m.state == .working)
    }

    @Test func forgettingTheBrainDropsItsLastLabel() {
        let m = BuddyModel()
        m.setLabel("Working")
        m.forgetBrain()  // disconnected
        m.showError("Not connected, try again")
        m.advance(pointer: .zero, now: BuddyModel.now + 5)
        #expect(!m.cueShown)
    }

    @Test func aTranscriptLeftFromLiveDoesNotKeepTheCueUp() {
        let m = BuddyModel()
        m.transcript("that is all, thanks")  // the user's words never expire
        #expect(!m.cueShown)
        m.say("Done.")
        #expect(m.cueShown)
    }

    @Test func cueStaysOnAGuidePointForItsHold() {
        let m = BuddyModel()
        m.point(to: CGPoint(x: 300, y: 300))
        m.set(state: .idle)
        #expect(m.cueShown)
        m.advance(pointer: .zero, now: BuddyModel.now + 30)
        #expect(!m.cueShown)
    }

    @Test func liveErrorIsNotWipedWhenLiveEnds() {
        let m = BuddyModel()
        m.microphoneOpen = true
        m.showError("No Live key")
        m.microphoneOpen = false
        m.showBrainLabel()  // endLive
        #expect(m.state == .error)
    }
}
