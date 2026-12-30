import Foundation
import CantataCore
import Testing
@testable import CantataApp

/// Regression: during Run onboarding again, picking Fully local or Demo
/// changed the setting but not the running brain, so frames kept going to the
/// old cloud company while the menu bar said they stayed on this Mac.

@Test func aChangeRestartsTheAppsBrainReconnectsAnOtherOneAndOnFirstRunDoesNothing() {
    #expect(BrainLaunch.settingsChange(brainRunning: true, sessionOpen: true) == .restart)
    #expect(BrainLaunch.settingsChange(brainRunning: true, sessionOpen: false) == .restart)
    #expect(BrainLaunch.settingsChange(brainRunning: false, sessionOpen: true) == .reconnect)
    #expect(BrainLaunch.settingsChange(brainRunning: false, sessionOpen: false) == .nothing)
}

@MainActor
@Test func pickingAModelInOnboardingAppliesItToTheRunningBrain() {
    let state = onboardingState()
    var applied = 0
    state.applyBrainSettings = { applied += 1 }

    state.chooseModel("Local")
    #expect(state.provider == "Local")
    #expect(state.model == BrainLaunch.provider(named: "Local").defaultModel)
    #expect(applied == 1)

    state.chooseModel("Demo")
    #expect(state.provider == "Demo")
    #expect(applied == 2)

    state.chooseModel("Anthropic")
    #expect(applied == 3)

    // The same provider again changes nothing and restarts nothing.
    state.chooseModel("Anthropic")
    #expect(applied == 3)
}

@MainActor
@Test func onFirstRunAModelChangeConnectsNothing() {
    let state = onboardingState()
    state.consent = Disclosure.Consent()  // first run: nothing accepted yet
    #expect(state.session == nil && !state.brain.running)

    state.chooseModel("Local")
    state.chooseModel("Demo")

    // Had it connected, the disclosure would have been asked for.
    #expect(state.session == nil)
    #expect(!state.needsDisclosure)
    #expect(state.status == .off)
    #expect(!state.brain.running)
}

/// Picking Auto saved its members: a Mac that picked it before Claude Code
/// replaced the Anthropic key must not keep the old list, whose Claude has no key now.
@MainActor
@Test func aMacThatAlreadyPickedAutoMovesToClaudeCode() {
    let suite = "io.github.shishirmehto.cantata.app.auto-members-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let old = "anthropic:claude-haiku-5-5,chatgpt:,openai:gpt-6-luna,gemini:gemini-3.1-flash-lite"
    let new = "auto:claude-code:haiku,chatgpt:,openai:gpt-6-luna,gemini:gemini-3.1-flash-lite"
    store.set("Auto", forKey: "provider")
    store.set(old, forKey: "model")
    #expect(AppState(store: store).providerSpec == new)

    // Auto from before "Use my ChatGPT plan", restored when that is turned off.
    store.set(ChatGPTPlan.providerName, forKey: "provider")
    store.set("default", forKey: "model")
    store.set("Auto", forKey: "providerBeforeChatGPT")
    store.set(old, forKey: "modelBeforeChatGPT")
    let state = AppState(store: store)
    state.setUseChatGPTPlan(false)
    #expect(state.providerSpec == new)
}

@MainActor
@Test func spokenRepliesStayOffForUpgradingUsersAndKeepAnExplicitChoice() {
    let suite = "io.github.shishirmehto.cantata.app.voice-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    store.set("OpenAI", forKey: "provider")  // an install from before, never touched voice
    #expect(!AppState(store: store).voiceOn)
    store.set(true, forKey: "voiceOn")  // someone who turned it on keeps it
    #expect(AppState(store: store).voiceOn)
}

/// The Live model's voice follows Speak replies: off by default, on only for
/// someone who turned spoken replies on, and never in a quiet session.
@MainActor
@Test func liveVoiceIsOptInLikeSpokenReplies() {
    let suite = "io.github.shishirmehto.cantata.app.live-voice-default-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    #expect(!AppState(store: store).liveVoice)
    store.set(true, forKey: "voiceOn")
    let on = AppState(store: store)
    #expect(on.liveVoice)
    on.quietSessions = true
    #expect(!on.liveVoice)
}

/// Tests run in parallel: each passes its own store, and the global
/// `AppState.store` is neither read nor written by that state.
@MainActor
@Test func anInjectedStoreIsTheOnlyOneTheStateReadsAndWrites() {
    let suite = "io.github.shishirmehto.cantata.app.injected-store-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let marker = "injected-\(UUID().uuidString)"
    store.set(marker, forKey: "brainURL")
    let state = AppState(store: store)
    #expect(state.brainURL == marker)
    state.model = marker
    #expect(store.string(forKey: "model") == marker)
    #expect(AppState.store.string(forKey: "model") != marker)
}

@Test func demoLineDoesNotPromiseNothingLeavesTheMac() {
    #expect(OnboardingView.demoLine.hasPrefix("Demo runs on this Mac and never acts."))
    #expect(!OnboardingView.demoLine.contains("Nothing leaves"))
}
