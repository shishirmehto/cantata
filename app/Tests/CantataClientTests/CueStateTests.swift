import CoreGraphics
import Testing
@testable import CantataClient
@testable import CantataCore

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

    // Only my voice: what Live heard did not sound like the user.

    func activity(_ data: JSONValue) -> Envelope { Envelope(type: EventType.liveActivity, ts: 0, data: data) }

    @Test func ignoredSpeechShowsAQuietHintWhereYourWordsAppear() throws {
        let overlay = OverlayController()
        let s = ClientSession(config: SessionConfig(), overlay: overlay)
        let m = overlay.model
        m.microphoneOpen = true
        m.setLabel("Listening")
        m.transcript("scroll down")
        s.handle(activity(["who": "user", "active": false, "ignored": true]))
        let hint = try #require(m.bubble)
        #expect(hint.text == "Ignored: that didn't sound like you")
        #expect(m.state == .listening)  // never the red error
        #expect(hint.opacity(at: hint.start + 2.9) == 1)
        m.advance(pointer: .zero, now: hint.start + 4)
        #expect(m.bubble == nil)
    }

    @Test func ordinaryActivityShowsNoHint() {
        let overlay = OverlayController()
        let s = ClientSession(config: SessionConfig(), overlay: overlay)
        s.handle(activity(["who": "user", "active": false]))
        s.handle(activity(["who": "user", "active": false, "ignored": false]))
        #expect(overlay.model.bubble == nil)
    }

    @Test func aHintNeverCoversAnAnswer() {
        let m = BuddyModel()
        m.say("Found Jev. One result.")
        m.hint("Ignored: that didn't sound like you")
        #expect(m.bubble?.text == "Found Jev. One result.")
    }

    @Test func voiceOverHearsARunOfRejectionsOnce() {
        let m = BuddyModel()
        var said: [String] = []
        m.announcer = Announcer()
        m.announcer.post = { text, _ in said.append(text) }
        m.hint("Ignored: that didn't sound like you")
        m.hint("Ignored: that didn't sound like you")
        m.announcer.last = 0  // past the throttle: still the same run
        m.hint("Ignored: that didn't sound like you")
        #expect(said == ["Ignored: that didn't sound like you"])
        m.saidHint?.last -= 11  // quiet for a while, then someone talks again
        m.hint("Ignored: that didn't sound like you")
        #expect(said.count == 2)
    }

    /// The throttle dropped it, so the next one of the run is still said.
    @Test func aThrottledHintIsSaidNextTime() {
        let m = BuddyModel()
        var said: [String] = []
        m.announcer = Announcer()
        m.announcer.post = { text, _ in said.append(text) }
        m.announcer.announce("Cantata is Listening")
        m.hint("Ignored")
        #expect(said == ["Cantata is Listening"])
        m.announcer.last = 0
        m.hint("Ignored")
        #expect(said == ["Cantata is Listening", "Ignored"])
    }
}

/// live.start again while Live runs only changes whose voice counts.
@Suite struct LiveStartTests {
    @Test func changingTheVoiceKeepsAStopStopped() throws {
        let s = ClientSession(config: SessionConfig())
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        s.userStop()
        s.startLive(provider: "claude-code-live", onlyMyVoice: false)
        #expect(!s.stopped)  // turning Live on resumes input
        s.handle(Envelope(type: EventType.liveState, ts: 0, data: ["on": true, "provider": "claude-code-live:x"]))
        s.userStop()
        s.startLive(provider: "claude-code-live", onlyMyVoice: true)
        #expect(s.stopped)
        let starts = sent.filter { $0.type == EventType.liveStart }
        #expect(starts.map { $0.data["only_my_voice"]?.bool } == [false, true])
        #expect(starts.map { $0.data["provider"]?.string } == ["claude-code-live", "claude-code-live"])
    }

    @Test func aClientThatDoesNotKnowTheSettingLeavesItOut() throws {
        let s = ClientSession(config: SessionConfig())
        var sent: [Envelope] = []
        s.connection.sentTap = { sent.append($0) }
        s.startLive()
        #expect(try #require(sent.first).data["only_my_voice"] == nil)
    }
}
