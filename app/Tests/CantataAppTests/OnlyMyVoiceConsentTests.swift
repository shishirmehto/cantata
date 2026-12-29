import Foundation
import Testing
@testable import CantataApp
@testable import CantataClient
@testable import CantataCore

/// "Only my voice" starts Live through the same consent check as everything
/// else (LiveConsentRaceTests), and what Settings says about it follows the
/// model picked there.
extension LiveFollowsModelTests {
    /// Claude Code with "Only my voice" on, everyone it sends to accepted.
    func onlyMyVoice(_ brain: FakeBrain, _ voice: FakeVoice) throws -> AppState {
        let saved = try state(provider: "Claude Code", model: "sonnet")
        saved.defaults.set(true, forKey: "onlyMyVoice")
        let s = AppState(store: saved.defaults, voiceprint: voice.enrolment)
        s.quietSessions = true
        s.autoStartBrain = false
        s.brainKeys = { _ in [:] }
        s.brain.baseEnvironment = [:]
        s.tasks = []
        s.brain.logURL = saved.brain.logURL
        s.brainURL = brain.url
        s.consent.accept(s.consentItems(includeLive: true))
        #expect(s.onlyMyVoice)
        return s
    }

    @Test func onlyMyVoiceWaitsForConsentWhenTheCompanyChangesWhileConnecting() async throws {
        let brain = try await FakeBrain(), voice = FakeVoice()
        let s = try onlyMyVoice(brain, voice)
        defer { end(s, brain) }
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.live = true
        s.connect()
        pickChatGPT(s)
        await eventually { asked > 0 || !brain.liveStarts.isEmpty }
        await expectAskedAndNothingSent(s, brain, asked: asked)

        acceptChatGPT(s)
        s.live = true  // as accepting does, without opening the microphone
        s.connect()
        var voices: [Bool?] = []
        try #require(s.session).connection.sentTap = {
            if $0.type == EventType.liveStart { voices.append($0.data["only_my_voice"]?.bool) }
        }
        await eventually { !brain.liveStarts.isEmpty }
        #expect(brain.liveStarts == ["chatgpt-live:gpt-6.3-astra"])
        #expect(voices == [true])
    }

    /// The new company is picked but not applied yet, and Live still runs on the old model.
    @Test func changingWhoLiveListensToIsNoWayAroundConsent() async throws {
        let brain = try await FakeBrain(), voice = FakeVoice()
        let s = try onlyMyVoice(brain, voice)
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        var asked = 0
        s.showDisclosure = { asked += 1 }
        pickChatGPT(s)
        s.setOnlyMyVoice(false)
        #expect(asked == 1)
        #expect(!s.live && s.wantsLive && s.session == nil)
        await expectNoMoreFrames(brain)
        #expect(brain.liveStarts == ["claude-code-live:sonnet"])
    }

    @Test func whetherOnlyMyVoiceWorksFollowsThePickedModel() throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        defer { s.defaults.removePersistentDomain(forName: Self.suite) }
        #expect(LiveProviders.model(s.liveProvider) == ("Claude on your plan", true))
        s.provider = "Anthropic"
        #expect(LiveProviders.model(s.liveProvider) == ("Gemini", false))
        pickChatGPT(s)
        #expect(LiveProviders.model(s.liveProvider) == ("Astra on your ChatGPT plan", false))
        s.provider = "Claude Code"
        #expect(LiveProviders.model(s.liveProvider) == ("Claude on your plan", true))
    }
}
