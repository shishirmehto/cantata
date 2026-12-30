import Foundation
import Testing
@testable import CantataApp
@testable import CantataClient

/// Letting go of the talk keys with no brain connected: the speech goes
/// nowhere, so the Cue says so instead of Thinking until the next label.
@MainActor
@Test func releasingTalkWithoutABrainShowsAnError() {
    let suite = "io.github.shishirmehto.cantata.app.talk-without-brain-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    #expect(state.status != .connected)
    state.listening = true
    state.stopListening()
    #expect(state.overlay.model.state == .error)
    #expect(!state.listening)
}

/// Live off while a typed task runs: the task goes on, so the Cue shows it.
@MainActor
@Test func liveOffWhileATaskRunsKeepsTheCueOnTheTask() {
    let suite = "io.github.shishirmehto.cantata.app.live-off-task-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.live = true
    state.overlay.model.microphoneOpen = true
    state.overlay.model.setLabel("Working", detail: "Typing in Search")
    state.endLive(notify: false)
    #expect(state.overlay.model.state == .working)
    #expect(state.overlay.model.cueShown)
}

/// A new connection starts with no label: the old brain's last one is stale.
@MainActor
@Test func aNewConnectionForgetsTheOldBrainsLabel() {
    let suite = "io.github.shishirmehto.cantata.app.new-connection-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.overlay.model.setLabel("Thinking")
    state.connect()
    state.listening = true
    state.stopListening()
    state.overlay.model.advance(pointer: .zero, now: BuddyModel.now + 5)
    #expect(state.overlay.model.state == .idle)
}

/// The brain drops mid-task: after the "Not connected" error the Cue rests,
/// it does not go back to the dead brain's Working.
@MainActor
@Test func aDroppedBrainsLabelIsForgotten() throws {
    let suite = "io.github.shishirmehto.cantata.app.dropped-brain-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.consent.accept(state.shownConsent)  // no session opens without it
    state.openSession(at: try #require(URL(string: "ws://127.0.0.1:1/v1/session")))
    state.overlay.model.setLabel("Working", detail: "Typing in Search")
    try #require(state.session).events.disconnected("connection lost")
    state.listening = true
    state.stopListening()
    state.overlay.model.advance(pointer: .zero, now: BuddyModel.now + 5)
    #expect(state.overlay.model.state == .idle)
}
