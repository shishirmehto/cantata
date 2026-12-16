import Foundation
import Testing
@testable import CantataApp
@testable import CantataCore

/// Picking another mode while connected opens a fresh session at once. It
/// used to close the session and leave it closed, so the popover read
/// "Not connected" while the brain was up, until the next request.
@MainActor
@Test func changingTheModeWhileConnectedReconnects() {
    let suite = "io.github.shishirmehto.cantata.app.mode-change-tests"
    guard let store = UserDefaults(suiteName: suite) else { return }
    store.removePersistentDomain(forName: suite)
    defer { store.removePersistentDomain(forName: suite) }
    let state = AppState(store: store)
    state.autoStartBrain = false  // never start a brain from a test
    state.brainURL = "ws://127.0.0.1:1/v1/session"
    state.consent.accept(state.shownRecipients)
    state.mode = .background
    state.connect()
    #expect(state.status == .connecting)
    state.mode = .guide
    #expect(state.status == .connecting)
    #expect(state.session != nil)
}
