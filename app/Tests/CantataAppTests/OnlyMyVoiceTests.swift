import CantataCore
import Foundation
import Testing
@testable import CantataApp
@testable import CantataClient

/// "Live listens to: Only my voice". No test turns Live on through
/// `setLive`, which would open the microphone: they set `live` themselves.
@MainActor
@Suite(.serialized) struct OnlyMyVoiceTests {
    let fake = FakeVoice()

    func withState(_ test: (AppState, UserDefaults) async throws -> Void) async throws {
        let suite = "io.github.shishirmehto.cantata.app.only-my-voice-tests"
        let store = try #require(UserDefaults(suiteName: suite))
        store.removePersistentDomain(forName: suite)
        defer { store.removePersistentDomain(forName: suite) }
        let state = AppState(store: store, voiceprint: fake.enrolment)
        state.quietSessions = true
        // A failed #expect prints the whole state: no shell secrets or task history in a test log.
        state.brain.baseEnvironment = [:]
        state.tasks = []
        try await test(state, store)
        state.session?.close()
    }

    /// A session that is up, with no brain behind it, and everyone it sends to
    /// accepted. Returns what it sends.
    func connect(_ state: AppState) throws -> Box {
        state.consent.accept(state.consentItems(includeLive: true))
        state.openSession(at: try #require(URL(string: "ws://127.0.0.1:1/v1/session")))
        let s = try #require(state.session)
        s.connection.onClose = nil  // nothing answers there
        let box = Box()
        s.connection.sentTap = { if $0.type == EventType.liveStart { box.asked.append($0.data["only_my_voice"]?.bool) } }
        state.status = .connected
        return box
    }
    final class Box { var asked: [Bool?] = [] }

    func says(_ state: AppState, _ data: JSONValue) {
        state.session?.handle(Envelope(type: EventType.liveState, ts: 0, data: data))
    }

    @Test func isOffByDefaultAndNeedsAVoiceprint() async throws {
        try await withState { state, store in
            #expect(!state.onlyMyVoice)
            state.setOnlyMyVoice(true)
            #expect(!state.onlyMyVoice)
            _ = fake.recorded()
            state.setOnlyMyVoice(true)
            #expect(state.onlyMyVoice)
            #expect(store.bool(forKey: "onlyMyVoice"))
        }
    }

    @Test func isRememberedUntilTheVoiceprintTurnsOutToBeMissing() async throws {
        try await withState { state, store in
            _ = fake.recorded()
            state.setOnlyMyVoice(true)
            let next = FakeVoice()  // the next launch
            let again = AppState(store: store, voiceprint: next.enrolment)
            #expect(again.onlyMyVoice)
            next.enrolment.refresh()
            #expect(again.onlyMyVoice)  // not known yet
            next.answer("missing")
            #expect(!again.onlyMyVoice)
            #expect(!store.bool(forKey: "onlyMyVoice"))
        }
    }

    @Test func deletingTheVoiceprintGoesBackToEveryoneAtOnce() async throws {
        try await withState { state, _ in
            let voice = fake.recorded()
            state.setOnlyMyVoice(true)
            let sent = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "claude-code-live:default", "only_my_voice": true])
            voice.delete()
            fake.answer("missing")
            #expect(voice.state == .missing && !voice.recorded)
            #expect(!state.onlyMyVoice)
            #expect(sent.asked == [false])
        }
    }

    @Test func aChangeWhileLiveRunsGoesToTheBrain() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            let sent = try connect(state)
            state.setOnlyMyVoice(true)
            #expect(sent.asked.isEmpty)  // Live is off: live.start will carry it
            state.live = true
            state.session?.handle(Envelope(type: EventType.sessionCreated, ts: 0, data: ["session": "s1"]))  // a reconnect
            #expect(sent.asked == [true])
            state.setOnlyMyVoice(false)
            #expect(sent.asked == [true, false])
        }
    }

    // MARK: What is in force

    @Test func theDetailSaysWhatTheBrainSaysIsInForce() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            state.setOnlyMyVoice(true)
            _ = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4, "only_my_voice": true])
            #expect(state.liveDetail == "Only your voice · default · 4 fps")
            #expect(state.overlay.model.bubble == nil)
        }
    }

    @Test(arguments: [["on": true, "provider": "gemini-live:gemini-4-live", "fps": 1, "only_my_voice": false],
                      ["on": true, "provider": "gemini-live:gemini-4-live", "fps": 1]] as [JSONValue])
    func aModelThatHearsEveryoneIsSaidSo(answer: JSONValue) async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            state.setOnlyMyVoice(true)
            _ = try connect(state)
            state.live = true
            says(state, answer)
            #expect(state.liveDetail == "Hears everyone · gemini-4-live · 1 fps")
            #expect(state.overlay.model.bubble?.text == "This Live model hears everyone, not only you")
            #expect(state.overlay.model.state == .listening)  // a hint, not an error
        }
    }

    @Test func nobodyAskedSoNothingIsSaid() async throws {
        try await withState { state, _ in
            _ = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "gemini-live:gemini-4-live", "fps": 1])
            #expect(state.liveDetail == "gemini-4-live · 1 fps")
            #expect(state.overlay.model.bubble == nil)
        }
    }

    /// An older brain ignores live.start while Live runs, and never answers.
    @Test func aBrainThatNeverAnswersHearsEveryone() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            state.liveAnswerWait = 0.05
            _ = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4])
            state.setOnlyMyVoice(true)
            #expect(state.liveDetail == "Hears everyone · default · 4 fps")
            #expect(state.overlay.model.bubble == nil)  // it may still answer
            for _ in 0..<100 where state.overlay.model.bubble == nil { try await Task.sleep(nanoseconds: 10_000_000) }
            #expect(state.overlay.model.bubble?.text == "This Live model hears everyone, not only you")
        }
    }

    @Test func aBrainThatAnswersInTimeShowsNoWarning() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            state.liveAnswerWait = 0.05
            _ = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4, "only_my_voice": false])
            state.setOnlyMyVoice(true)
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4, "only_my_voice": true])
            try await Task.sleep(nanoseconds: 200_000_000)
            #expect(state.liveDetail == "Only your voice · default · 4 fps")
            #expect(state.overlay.model.bubble == nil)
        }
    }

    @Test func aRefusalTurnsLiveOffWithTheBrainsReason() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            state.setOnlyMyVoice(true)
            _ = try connect(state)
            state.live = true
            says(state, ["on": false, "error": "Record your voice first, in Settings > Voice."])
            #expect(!state.live)
            #expect(state.overlay.model.state == .error)
            #expect(state.overlay.model.bubble?.text == "Record your voice first, in Settings > Voice.")  // not cut
        }
    }

    /// The voiceprint went away while Live runs: Live goes on, and still hears everyone.
    @Test func aRefusedChangeSaysWhatIsStillInForce() async throws {
        try await withState { state, _ in
            _ = fake.recorded()
            _ = try connect(state)
            state.live = true
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4, "only_my_voice": false])
            state.setOnlyMyVoice(true)
            says(state, ["on": true, "provider": "claude-code-live:default", "fps": 4, "only_my_voice": false,
                         "error": "Record your voice first, in Settings > Voice."])
            #expect(state.live)
            #expect(state.liveDetail == "Hears everyone · default · 4 fps")
            #expect(state.overlay.model.bubble?.text == "Live hears everyone. Record your voice first, in Settings > Voice.")
        }
    }

    // MARK: Recording and Live keep out of each other's way

    @Test func recordingWaitsForLiveAndTheTalkKeys() async throws {
        try await withState { state, _ in
            #expect(state.recordingBlocked == nil)
            state.live = true
            #expect(state.recordingBlocked?.contains("Turn Live off") == true)
            fake.enrolment.record()
            #expect(fake.actions.isEmpty)
            state.live = false
            state.listening = true
            #expect(state.recordingBlocked?.contains("talk keys") == true)
            state.listening = false
            fake.enrolment.record()
            #expect(fake.actions == ["install"])
        }
    }

    /// No consent is stored here, so even without the guard no microphone opens.
    @Test func liveAndTheTalkKeysWaitForTheRecording() async throws {
        try await withState { state, _ in
            fake.enrolment.record()
            fake.answer("ready")
            #expect(fake.enrolment.state == .recording)
            state.startListening()
            #expect(!state.listening && !state.needsDisclosure)
            #expect(state.overlay.model.labelText == "Finish recording your voice first")
            state.overlay.model.set(state: .idle)
            state.setLive(true)
            #expect(!state.live && !state.wantsLive)
            #expect(state.overlay.model.labelText == "Finish recording your voice first")
        }
    }
}
