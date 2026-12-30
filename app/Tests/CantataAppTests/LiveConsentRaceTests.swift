import Dispatch
import Foundation
import Testing
@testable import CantataApp
@testable import CantataClient
@testable import CantataCore

/// Consent is checked when Live starts and when a session opens, not only when
/// the connection was asked for: the provider can change in between.
extension LiveFollowsModelTests {
    /// Live on with Claude Code, everyone it sends to accepted, not connected yet.
    func readyToConnect(_ brain: FakeBrain) throws -> AppState {
        let s = try state(provider: "Claude Code", model: "sonnet")
        brain.serve(s)
        s.consent.accept(s.consentItems(includeLive: true))
        s.live = true
        return s
    }

    func pickChatGPT(_ s: AppState) {
        s.provider = ChatGPTPlan.providerName
        s.model = "default"
    }

    /// Everything the ChatGPT plan with Live sends to, accepted beforehand.
    func acceptChatGPT(_ s: AppState) {
        s.consent.accept(["OpenAI", Disclosure.liveVoice("OpenAI")])
    }

    func expectAskedAndNothingSent(_ s: AppState, _ brain: FakeBrain, asked: Int) async {
        #expect(asked == 1)
        #expect(!s.live && s.wantsLive)
        #expect(s.session == nil && s.status == .off)
        #expect(brain.liveStarts.isEmpty)
        await expectNoMoreFrames(brain)
    }

    /// Call it once the session is closed: nothing it sends from here on may reach the brain.
    /// What it sent before may be read at any time, and does not count.
    func expectNoMoreFrames(_ brain: FakeBrain) async {
        let closed = brain.now()
        try? await Task.sleep(nanoseconds: 700_000_000)  // an open session sends a frame every 0.5 s
        await eventually(within: 30) { brain.openConnections == 0 }
        #expect(brain.openConnections == 0)
        #expect(brain.frames(sentAfter: closed).isEmpty)
    }

    @Test func aSessionThatSendsOnAfterItShouldHaveClosedFailsTheCheck() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        let closed = brain.now()
        Task {
            await eventually(within: 30) { !brain.frames(sentAfter: closed).isEmpty }
            s.session?.close()
        }
        await withKnownIssue { await expectNoMoreFrames(brain) }
    }

    /// One frame just before the close and one just after it, taken earlier, both read long after.
    @Test func aFrameCountsByWhenItWasSent() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        let session = try #require(s.session)
        brain.readsAfter = 0.2
        let screen = DisplayGeometry(id: 1, x: 0, y: 0, widthPt: 10, heightPt: 10, scale: 1)
        func send(_ seq: UInt32) {
            session.sendFrame(CapturedFrame(jpeg: Data([1]), seq: seq, ts: 0, width: 10, height: 10, display: screen))
        }
        send(901)
        let closed = brain.now()
        send(902)
        await eventually(within: 30) { brain.frames(sentAfter: closed).contains { $0.seq == 902 } }
        #expect(brain.frames(sentAfter: [:]).map(\.seq).filter { $0 > 900 } == [901, 902])
        #expect(brain.frames(sentAfter: closed).map(\.seq).filter { $0 > 900 } == [902])
    }

    /// `readsAfter`: on a slow machine the brain reads the last frames long after the session closed.
    @Test(arguments: [0, 0.4]) func aProviderPickedBeforeTheBrainAnswersIsAskedForBeforeLiveStarts(readsAfter: Double) async throws {
        let brain = try await FakeBrain()
        brain.readsAfter = readsAfter
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.connect()
        pickChatGPT(s)
        await eventually { asked > 0 || !brain.liveStarts.isEmpty }
        await expectAskedAndNothingSent(s, brain, asked: asked)
    }

    @Test func aProviderPickedBeforeTheBrainAnswersStartsLiveAtOnceWhenAccepted() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        acceptChatGPT(s)
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.connect()
        pickChatGPT(s)
        await eventually { s.liveDetail?.contains("fps") == true }
        #expect(brain.liveStarts == ["chatgpt-live:gpt-6.3-astra"])
        #expect(asked == 0 && s.live)
    }

    /// The planner's company is accepted, the Live model's is not: the session
    /// goes on, and only Live waits for the answer.
    @Test func onlyLiveWaitsWhenOnlyItsCompanyIsNew() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.connect()
        s.provider = "Anthropic"  // Live then runs on gemini-4-live, from Google
        s.model = "claude-haiku-5-5"
        await eventually { asked > 0 || !brain.liveStarts.isEmpty }
        #expect(asked == 1)
        #expect(brain.liveStarts.isEmpty)
        #expect(!s.live && s.wantsLive)
        #expect(s.session != nil && s.status == .connected)
        #expect(s.shownConsent.contains(Disclosure.liveVoice("Google")))
    }

    /// The brain is being looked for or started: there is no session yet, and
    /// for our own brain maybe no process. The old attempt must not go on.
    @Test(arguments: [false, true]) func aChangeWhileTheBrainStartsNeverOpensTheOldAttempt(ownBrain: Bool) async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        let stub = try ownBrain ? startStub(s, port: brain.port) : nil
        defer {
            end(s, brain)
            if let stub { try? FileManager.default.removeItem(at: stub) }
        }
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.autoStartBrain = true
        let release = hold(s.brain)
        s.connect()
        #expect(s.session == nil && s.brain.running == ownBrain)
        pickChatGPT(s)
        s.brainSettingsChanged()
        release()
        await eventually { asked > 0 || !brain.liveStarts.isEmpty }
        await eventually { s.status == .off }
        await expectAskedAndNothingSent(s, brain, asked: asked)
        #expect(brain.sessions == 0)
        #expect(s.brainNote == nil)  // not "Starting the brain": it waits for the answer
    }

    @Test func aChangeWhileTheBrainStartsConnectsOnceWithTheNewModelWhenAccepted() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        defer { end(s, brain) }
        acceptChatGPT(s)
        var asked = 0
        s.showDisclosure = { asked += 1 }
        s.autoStartBrain = true
        let release = hold(s.brain)
        s.connect()
        pickChatGPT(s)
        s.brainSettingsChanged()
        release()
        await eventually { s.liveDetail?.contains("fps") == true }
        #expect(brain.liveStarts == ["chatgpt-live:gpt-6.3-astra"])
        #expect(brain.sessions == 1)
        #expect(asked == 0 && s.live)
    }

    /// The brain itself runs the new model too: before, a change that came
    /// before its process existed was dropped, and it started with the old one.
    @Test func aChangeWhileTheBrainStartsReachesTheBrain() async throws {
        let brain = try await FakeBrain()
        let s = try readyToConnect(brain)
        // Listens on the port the app gives it, so the app takes it for a brain.
        let stub = try script("exec /usr/bin/nc -lk \"$5\" \"$7\"")
        defer {
            end(s, brain)
            try? FileManager.default.removeItem(at: stub)
        }
        s.brainURL = "ws://127.0.0.1:\(SelfTest.freePort())/v1/session"
        s.brain.bundlePath = "/nonexistent/Cantata.app"
        s.brain.install = BrainLaunch.Install(python: stub.path)
        s.autoStartBrain = true
        let release = hold(s.brain)
        s.connect()
        s.model = "opus"
        s.brainSettingsChanged()
        release()
        await eventually { s.brain.lastCommand?.arguments.contains("claude-code:opus") == true }
        #expect(s.brain.lastCommand?.arguments.last == "claude-code:opus")
    }
}
