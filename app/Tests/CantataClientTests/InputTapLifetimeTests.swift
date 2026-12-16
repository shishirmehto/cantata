import CoreGraphics
import Foundation
import Testing
@testable import CantataClient
@testable import CantataCore

/// A tap dropped without `stop()` must not leave a callback on the main run
/// loop. Needs Input Monitoring to install a real tap, so it runs on a
/// developer Mac and is skipped where the system refuses (CI).
@MainActor
@Test func droppingAStartedTapStopsIt() async throws {
    var tap: UserInputTap? = UserInputTap(clock: SessionClock())
    guard tap?.start() == true else { return }
    weak let dropped = tap
    tap = nil
    #expect(dropped == nil)
    // A no-op move at the pointer's own spot reaches every session tap.
    let here = CGEvent(source: nil)?.location ?? .zero
    CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: here, mouseButton: .left)?.post(tap: .cgSessionEventTap)
    try await Task.sleep(nanoseconds: 300_000_000)
}
