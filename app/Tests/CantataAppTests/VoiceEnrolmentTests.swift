@testable import CantataCore
import Foundation
import Testing
@testable import CantataApp

/// A scripted `cantata voiceprint` and a microphone that is only a closure:
/// these tests start no process and open no microphone.
@MainActor
final class FakeVoice {
    var actions: [String] = []
    var input: Data?
    var cancelled: [String] = []
    var granted = true
    var microphoneFails = false
    var openDevices: [UInt32?] = []
    var microphoneOpen = false
    var speak: (Data) -> Void = { _ in }
    var level: (Double) -> Void = { _ in }
    private var line: (String) -> Void = { _ in }
    private var end: (Bool) -> Void = { _ in }
    private struct Unplugged: Error {}

    private(set) lazy var enrolment = VoiceEnrolment(
        tool: { [unowned self] action, input, line, end in
            actions.append(action)
            self.input = input
            (self.line, self.end) = (line, end)
            return { self.cancelled.append(action) }
        },
        permission: { [unowned self] answer in answer(granted) },
        microphone: { [unowned self] device, chunk, level in
            if microphoneFails { throw Unplugged() }
            openDevices.append(device)
            microphoneOpen = true
            (speak, self.level) = (chunk, level)
            return { self.microphoneOpen = false }
        })

    /// The running action prints these lines and exits.
    func answer(_ lines: String...) {
        lines.forEach(line)
        end(true)
    }

    func recorded() -> VoiceEnrolment {
        enrolment.refresh()
        answer("ready")
        return enrolment
    }

    static let chunk = Data(repeating: 7, count: 1920)  // 40 ms
}

@MainActor
@Suite struct VoiceEnrolmentTests {
    let fake = FakeVoice()
    var voice: VoiceEnrolment { fake.enrolment }

    @Test func recordsYourVoice() {
        voice.device = { 42 }
        voice.refresh()
        #expect(voice.state == .checking)
        fake.answer("missing")
        #expect(voice.state == .missing && !voice.recorded)

        voice.record()
        #expect(fake.actions == ["status", "install"])
        #expect(!fake.microphoneOpen)
        fake.answer("progress 0.42", "ready")
        #expect(voice.state == .recording && fake.microphoneOpen)
        #expect(fake.openDevices == [42])  // the microphone picked in Settings

        fake.speak(Data([1, 2]))
        fake.speak(Data([3, 4]))
        fake.level(0.6)
        #expect(voice.level == 0.6)
        voice.done()
        #expect(voice.state == .saving)
        #expect(!fake.microphoneOpen)
        #expect(fake.actions.last == "enroll")
        #expect(fake.input == Data([1, 2, 3, 4]))
        #expect(voice.audio.isEmpty && voice.level == 0)

        fake.answer("ready")
        #expect(voice.state == .ready && voice.recorded)
    }

    @Test func showsTheDownload() {
        voice.record()
        #expect(voice.state == .downloading(0))
        fake.answer("progress 0.42")  // and then it exits without "ready"
        #expect(voice.state == .failed("The brain did not answer. Try again, or update Cantata."))
        #expect(!fake.microphoneOpen)
    }

    @Test func aFailedDownloadNeverOpensTheMicrophone() {
        voice.record()
        fake.answer("progress 0.10", "error Download failed. Try again.")
        #expect(voice.state == .failed("Download failed. Try again."))
        #expect(fake.openDevices.isEmpty)
    }

    @Test func aFailedRecordingKeepsTheEarlierVoiceprint() {
        let voice = fake.recorded()
        voice.record()
        fake.answer("ready")
        fake.speak(FakeVoice.chunk)
        voice.done()
        fake.answer("error That was too short. Read all the sentences.")
        #expect(voice.state == .failed("That was too short. Read all the sentences."))
        #expect(voice.recorded)
        #expect(voice.audio.isEmpty)
    }

    @Test func cancelWhileRecordingDropsTheAudio() {
        voice.record()
        fake.answer("ready")
        fake.speak(FakeVoice.chunk)
        #expect(!voice.audio.isEmpty)
        voice.cancel()
        #expect(!fake.microphoneOpen)
        #expect(voice.audio.isEmpty)
        fake.speak(FakeVoice.chunk)  // was still on its way
        #expect(voice.audio.isEmpty)
        #expect(voice.state == .missing)
        #expect(!fake.actions.contains("enroll"))
    }

    @Test func cancelStopsTheDownload() {
        let voice = fake.recorded()
        voice.record()
        voice.cancel()
        #expect(fake.cancelled == ["install"])
        #expect(voice.state == .ready)  // the earlier voiceprint
        #expect(fake.openDevices.isEmpty)
    }

    /// The voiceprint may have been written just before the cancel, so ask.
    @Test func cancelWhileSavingAsksWhatIsThere() {
        voice.record()
        fake.answer("ready")
        fake.speak(FakeVoice.chunk)
        voice.done()
        voice.cancel()
        #expect(fake.cancelled == ["enroll"])
        #expect(fake.actions.last == "status" && voice.state == .checking)
        fake.answer("ready")
        #expect(voice.recorded)
    }

    @Test func aRecordingEndsAfterSixtySeconds() {
        voice.record()
        fake.answer("ready")
        for _ in 0..<1499 { fake.speak(FakeVoice.chunk) }
        #expect(voice.state == .recording && voice.seconds == 59)
        for _ in 0..<10 { fake.speak(FakeVoice.chunk) }
        #expect(voice.state == .saving)
        #expect(!fake.microphoneOpen)
        #expect(fake.input?.count == 60 * 24_000 * 2)
        #expect(voice.audio.isEmpty)
    }

    @Test func withoutMicrophoneAccessNothingRuns() {
        fake.granted = false
        voice.record()
        #expect(voice.state == .failed(VoiceEnrolment.noAccess))
        #expect(fake.actions.isEmpty && fake.openDevices.isEmpty)
    }

    @Test func aMicrophoneThatDoesNotOpenIsSaidSo() {
        fake.microphoneFails = true
        voice.record()
        fake.answer("ready")
        guard case .failed(let why) = voice.state else { Issue.record("\(voice.state)"); return }
        #expect(why.contains("microphone did not open"))
    }

    @Test func liveTurnedOnDuringTheDownloadKeepsTheMicrophoneClosed() {
        voice.record()
        voice.blocked = { "Turn Live off first." }
        fake.answer("ready")
        #expect(voice.state == .failed("Turn Live off first."))
        #expect(fake.openDevices.isEmpty)
    }

    @Test(arguments: [("unavailable", VoiceEnrolment.State.unavailable), ("needs-runtime", .needsRuntime)])
    func saysWhyThisMacCannot(line: String, state: VoiceEnrolment.State) {
        voice.refresh()
        fake.answer(line)
        #expect(voice.state == state && !voice.recorded)
    }

    @Test func aBrainWithoutTheCommandIsSaidSo() {
        voice.refresh()
        fake.answer()  // an older brain prints nothing we know
        #expect(voice.state == .failed("The brain did not answer. Try again, or update Cantata."))
    }

    @Test func thereAreSixSentencesToRead() {
        #expect(VoiceEnrolment.sentences.count == 6)
        for s in VoiceEnrolment.sentences { #expect((8...12).contains(s.split(separator: " ").count), "\(s)") }
    }
}

/// The process runner that Settings shares, with system tools in place of the brain.
@MainActor
@Suite struct ToolRunTests {
    func command(_ script: String) -> BrainLaunch.Command {
        BrainLaunch.Command(executable: "/bin/sh", arguments: ["-c", script])
    }

    @Test func streamsLinesAndTheResult() async {
        var lines: [String] = []
        let ok = await withCheckedContinuation { c in
            _ = ToolRun(command("echo progress 0.5; echo ready"), line: { lines.append($0) }, end: { c.resume(returning: $0) })
        }
        #expect(ok && lines == ["progress 0.5", "ready"])
        let failed = await withCheckedContinuation { c in
            _ = ToolRun(command("exit 3"), line: { _ in }, end: { c.resume(returning: $0) })
        }
        #expect(!failed)
    }

    /// A full 60 s recording is far more than a pipe holds.
    @Test func handsOverTheWholeRecordingThenClosesTheInput() async {
        var lines: [String] = []
        let pcm = Data(repeating: 7, count: 2_880_000)
        let ok = await withCheckedContinuation { c in
            _ = ToolRun(command("wc -c | tr -d ' '"), input: pcm, line: { lines.append($0) }, end: { c.resume(returning: $0) })
        }
        #expect(ok && lines == ["2880000"])
    }

    @Test func aToolThatNeverReadsDoesNotEndTheApp() async {
        var lines: [String] = []
        let ok = await withCheckedContinuation { c in
            _ = ToolRun(command("exec 0<&-; echo error No voice model"), input: Data(repeating: 7, count: 2_880_000),
                        line: { lines.append($0) }, end: { c.resume(returning: $0) })
        }
        #expect(ok && lines == ["error No voice model"])
        try? await Task.sleep(nanoseconds: 100_000_000)  // the write fails here, quietly
    }

    @Test func aCancelledRunSaysNothing() async throws {
        var heard = 0
        let run = ToolRun(command("echo progress 0.1; sleep 5; echo ready"), line: { _ in heard += 1 }, end: { _ in heard += 1 })
        run.cancel()
        try await Task.sleep(nanoseconds: 300_000_000)
        #expect(heard == 0)
    }
}
