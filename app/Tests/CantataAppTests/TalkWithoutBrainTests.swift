import Foundation
import Testing
@testable import CantataApp

/// Letting go of the talk keys with no brain connected: the speech goes
/// nowhere, so the Cue says so instead of Thinking until the next label.
@MainActor
@Test func releasingTalkWithoutABrainShowsAnError() {
    let suite = "ai.gistly.cantata.app.talk-without-brain-tests"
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
