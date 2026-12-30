import Foundation
import Testing
@testable import CantataApp
@testable import CantataClient
@testable import CantataCore

/// Live runs on the model picked in Settings. It used to read its own
/// `liveProvider` default, which no screen edits: with Claude Code and sonnet
/// picked, Live still ran, and showed, the haiku someone had once written there.
@MainActor
@Suite(.serialized) struct LiveFollowsModelTests {
    static let suite = "ai.gistly.cantata.app.live-follows-model-tests"

    /// Settings in a throwaway suite. A session captures nothing and opens no
    /// microphone, and the brain gets no key and writes its own log.
    func state(provider: String, model: String, savedLive: String? = nil) throws -> AppState {
        let store = try #require(UserDefaults(suiteName: Self.suite))
        store.removePersistentDomain(forName: Self.suite)
        store.set(provider, forKey: "provider")
        store.set(model, forKey: "model")
        store.set(savedLive, forKey: "liveProvider")
        let s = AppState(store: store)
        s.quietSessions = true
        s.autoStartBrain = false
        s.brainKeys = { _ in [:] }
        // A failed #expect prints the whole state: no shell secrets or task history in a test log.
        s.brain.baseEnvironment = [:]
        s.tasks = []
        s.brain.logURL = FileManager.default.temporaryDirectory.appendingPathComponent("cantata-live-follows-\(UUID().uuidString).log")
        return s
    }

    func end(_ s: AppState, _ brain: FakeBrain) {
        s.session?.close()
        s.brain.stop()
        brain.stop()
        try? FileManager.default.removeItem(at: s.brain.logURL)
        s.defaults.removePersistentDomain(forName: Self.suite)
    }

    /// Live on, with everyone it sends to accepted, connected to `brain`.
    func turnLiveOn(_ s: AppState, with brain: FakeBrain) async {
        s.brainURL = brain.url
        s.consent.accept(s.consentItems(includeLive: true))
        s.live = true
        s.connect()
        await eventually { s.liveDetail?.contains("fps") == true }
    }

    /// An executable stand-in for the brain's Python.
    func script(_ body: String) throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("cantata-stub-brain-\(UUID().uuidString)")
        try "#!/bin/sh\n\(body)\n".write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: url.path)
        return url
    }

    /// The app owns a brain process (the stub), and FakeBrain answers on its port.
    func startStub(_ s: AppState, port: Int) throws -> URL {
        let stub = try script("exec sleep 60")
        s.brain.bundlePath = "/nonexistent/Cantata.app"
        s.brain.install = BrainLaunch.Install(python: stub.path)
        #expect(s.brain.start(host: "127.0.0.1", port: port, providerSpec: s.providerSpec, keys: [:]) == .started)
        return stub
    }

    /// Keeps the brain busy, as while it starts, until the returned closure is called.
    func hold(_ brain: BrainProcess) -> () -> Void {
        let gate = DispatchSemaphore(value: 0)
        brain.queue.async { gate.wait() }
        return { gate.signal() }
    }

    @Test func liveRunsThePickedModelWhateverWasOnceSavedForLive() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet", savedLive: "claude-code-live:haiku")
        #expect(s.liveProvider == "claude-code-live:sonnet")

        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        #expect(brain.liveStarts == ["claude-code-live:sonnet"])
        #expect(s.liveDetail == "sonnet · 4 fps")
    }

    static let planner = TaskUpdated(taskID: "1", state: "active", title: "file the report", origin: "user")
    static let live = TaskUpdated(taskID: "live_1", state: "active", title: "note my code", origin: "live")
    static let waiting = TaskUpdated(taskID: "live_2", state: "queued", title: "open my mail", origin: "live")

    /// The app finishes a line that Live typed.
    func lateLine(in session: ClientSession?) {
        session?.events.commandDone(WireCommand(cmdID: "c_1", line: "type 1234"), ExecOutcome(ok: true, via: "dry-run"))
    }

    /// Live's tasks are over, with the reason. The planner's goes on, and has nothing that Live typed.
    func expectClosed(_ s: AppState, _ why: String) {
        let live = s.tasks.filter(\.isLive)
        #expect(live.map(\.state) == ["stopped", "stopped"])
        #expect(live.allSatisfy { $0.reason == why && $0.ended != nil })
        let planner = s.tasks.filter { !$0.isLive }
        #expect(planner.map(\.state) == ["active"] && planner.map(\.steps.count) == [0])
    }

    @Test(arguments: [[planner, live, waiting], [live, waiting, planner]])
    func liveTasksAreClosedAtOnceWhenLiveIsTurnedOff(reported: [TaskUpdated]) async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        reported.forEach(s.taskUpdated)

        s.endLive(notify: true)
        lateLine(in: s.session)  // it was still typing
        expectClosed(s, "Live was turned off.")
        s.taskUpdated(TaskUpdated(taskID: "live_2", state: "active", title: "open my mail", origin: "live"))  // was on its way
        expectClosed(s, "Live was turned off.")

        s.taskUpdated(TaskUpdated(taskID: "1", state: "done", title: "file the report", origin: "user"))
        #expect(s.current == nil && s.waiting.isEmpty)  // nothing under Now, so "Install update" is not held up
    }

    /// The brain that would have ended them is gone, so they stayed under Now for good.
    @Test func liveTasksAreClosedWhenTheSessionIsReplaced() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        [Self.planner, Self.live, Self.waiting].forEach(s.taskUpdated)

        let old = s.session
        s.model = "opus"
        s.brainSettingsChanged()
        lateLine(in: old)
        expectClosed(s, "Live started over.")

        await eventually { brain.liveStarts.count == 2 && s.liveDetail?.contains("fps") == true }
        s.tasks = []
        s.taskUpdated(Self.planner)  // of the new session
        lateLine(in: old)
        #expect(s.live && s.tasks.map(\.steps.count) == [0])
    }

    @Test func liveTasksAreClosedWhenTheBrainIsGone() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        [Self.planner, Self.live, Self.waiting].forEach(s.taskUpdated)

        brain.stop()
        await eventually { !s.live }
        lateLine(in: s.session)
        expectClosed(s, "Live was turned off.")
    }

    @Test func changingTheModelMovesTheRunningLiveSessionAndItsLabel() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)

        s.model = "opus"
        s.brainSettingsChanged()
        #expect(s.live)
        #expect(s.liveDetail == "Starting")  // never the old model's name while the new one starts
        await eventually { s.liveDetail?.contains("fps") == true }
        #expect(brain.liveStarts == ["claude-code-live:sonnet", "claude-code-live:opus"])
        #expect(s.liveDetail == "opus · 4 fps")
        #expect(s.live)
    }

    /// The brain the app started restarts for a new model. Its exit closes the
    /// old session, which used to turn Live off.
    @Test func liveStaysOnWhileTheAppsOwnBrainRestarts() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        let stub = try startStub(s, port: brain.port)
        defer {
            end(s, brain)
            try? FileManager.default.removeItem(at: stub)
        }
        s.autoStartBrain = true
        await turnLiveOn(s, with: brain)
        #expect(s.brain.running)
        let old = try #require(s.session)

        s.model = "opus"
        s.brainSettingsChanged()
        old.events.disconnected("connection lost")  // what the old brain's exit reports
        #expect(s.live)
        await eventually { brain.liveStarts.count == 2 && s.liveDetail?.contains("fps") == true }
        #expect(brain.liveStarts == ["claude-code-live:sonnet", "claude-code-live:opus"])
        #expect(s.liveDetail == "opus · 4 fps")
    }

    /// Live on Claude, then the ChatGPT plan: OpenAI was never accepted, so
    /// nothing goes to it before the user agrees, and Live is off meanwhile.
    @Test func aNewCompanyIsAskedForBeforeLiveMovesToIt() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        var asked = 0
        s.showDisclosure = { asked += 1 }

        s.provider = ChatGPTPlan.providerName
        s.model = "gpt-6.3-astra"
        s.brainSettingsChanged()
        #expect(asked == 1)
        #expect(s.session == nil)
        #expect(!s.live)
        #expect(s.wantsLive)  // accepting turns Live on again, on the new model
        #expect(s.shownConsent.contains("OpenAI") && s.shownConsent.contains(Disclosure.liveVoice("OpenAI")))
        #expect(brain.media > 0)
        await expectNoMoreFrames(brain)
        #expect(brain.sessions == 1 && brain.liveStarts == ["claude-code-live:sonnet"])
    }

    /// The model field saves each keystroke. Leaving it without Return must
    /// apply the new model too, once, or Settings names a model that is not running.
    @Test func leavingTheModelFieldAppliesATypedModelOnce() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        s.modelFieldLeft()
        #expect(s.status == .off && !s.needsDisclosure)  // nothing connected yet: nothing to apply
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)

        s.model = "opus"
        s.modelFieldLeft()
        s.modelFieldLeft()
        await eventually { s.liveDetail?.contains("fps") == true }
        #expect(brain.liveStarts == ["claude-code-live:sonnet", "claude-code-live:opus"])
        #expect(brain.sessions == 2)
    }

    /// No brain after a change: Live is off, not "Starting" with an open microphone.
    @Test func liveTurnsOffWhenNoBrainComesBack() async throws {
        let s = try state(provider: "Claude Code", model: "sonnet")
        let brain = try await FakeBrain()
        defer { end(s, brain) }
        await turnLiveOn(s, with: brain)
        s.brainURL = "not a url"
        s.model = "opus"
        s.brainSettingsChanged()
        #expect(!s.live)
        #expect(s.liveDetail == nil)
    }
}
