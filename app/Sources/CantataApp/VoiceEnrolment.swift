import AVFoundation
import CantataClient
import CantataCore
import Foundation

/// The user's voiceprint, for "Only my voice" in Live: records a few sentences
/// and hands them to the brain's `voiceprint` command, which keeps a list of
/// numbers. Runs on the main thread. The recording is in `audio` and nowhere
/// else (no file, log or setting), and leaves it when it is handed over or cancelled.
final class VoiceEnrolment: ObservableObject {
    enum State: Equatable {
        case checking, unavailable, needsRuntime, missing, ready
        case downloading(Double)
        case recording, saving
        case failed(String)

        /// One line of `cantata voiceprint` output.
        init?(line: String) {
            if line == "needs-runtime" { self = .needsRuntime; return }
            switch SpeechModelState(line: line) {
            case .checking: self = .checking
            case .unavailable: self = .unavailable
            case .missing: self = .missing
            case .ready: self = .ready
            case .downloading(let p): self = .downloading(p)
            case .failed(let why): self = .failed(why)
            case nil: return nil
            }
        }
    }

    /// About 3 seconds each.
    static let sentences = [
        "Open my notes and start a new list for the week.",
        "Scroll down a little, then go back to the top.",
        "The train was late, so we walked home in the rain.",
        "Find the photos from last summer and show the best ones.",
        "I usually make coffee before I read the morning news.",
        "Close this window, but keep the other two open.",
    ]
    static let longest = 60  // seconds
    static let bytesPerSecond = 24_000 * 2  // MicStreamer's mono PCM16
    static let noAccess = "Cantata has no access to the microphone. Turn it on in System Settings, then record again."

    /// Starts `cantata voiceprint ACTION` and returns what cancels it. The
    /// callbacks come on the main thread, and not at all once cancelled.
    typealias Tool = (_ action: String, _ input: Data?, _ line: @escaping (String) -> Void,
                      _ end: @escaping (Bool) -> Void) throws -> () -> Void
    /// Opens a microphone (nil = the system default) and returns what closes
    /// it. Chunks and levels come on the main thread.
    typealias Microphone = (_ device: UInt32?, _ chunk: @escaping (Data) -> Void,
                            _ level: @escaping (Double) -> Void) throws -> () -> Void
    /// Asks for the microphone when macOS has not asked yet.
    typealias Permission = (_ answer: @escaping (Bool) -> Void) -> Void

    @Published private(set) var state: State = .checking
    /// The voiceprint and its model are on this Mac, as the tool said last. A
    /// recording that fails or is cancelled leaves the earlier one.
    @Published private(set) var recorded = false
    @Published private(set) var level = 0.0
    private(set) var audio = Data()

    /// Set by AppState: the microphone picked in Settings, why recording is not
    /// possible now, and what to do when there is no voiceprint any more.
    var device: () -> UInt32? = { nil }
    var blocked: () -> String? = { nil }
    var gone: () -> Void = {}

    private let tool: Tool
    private let permission: Permission
    private let microphone: Microphone
    private var cancelTool: (() -> Void)?
    private var closeMicrophone: (() -> Void)?

    init(tool: @escaping Tool = { try ToolRun.start(["voiceprint", $0], input: $1, line: $2, end: $3).cancel },
         permission: @escaping Permission = { answer in
             AVCaptureDevice.requestAccess(for: .audio) { ok in DispatchQueue.main.async { answer(ok) } }
         },
         microphone: @escaping Microphone = VoiceEnrolment.openMicrophone) {
        self.tool = tool
        self.permission = permission
        self.microphone = microphone
    }

    /// The recording sheet is up.
    var active: Bool {
        switch state {
        case .downloading, .recording, .saving: return true
        default: return false
        }
    }
    var seconds: Int { audio.count / Self.bytesPerSecond }

    func refresh() {
        guard !active, cancelTool == nil else { return }
        state = .checking
        run("status") { $0.keep() }
    }

    func delete() {
        guard !active, cancelTool == nil else { return }
        state = .checking
        run("delete") { $0.keep() }
    }

    /// Permission, then the voice model, then the microphone.
    func record() {
        guard !active, cancelTool == nil else { return }
        if let why = blocked() { state = .failed(why); return }
        state = .downloading(0)
        permission { [weak self] granted in
            guard let self, case .downloading = self.state, self.cancelTool == nil else { return }  // cancelled meanwhile
            guard granted else { self.state = .failed(Self.noAccess); return }
            self.run("install") { $0.listen() }
        }
    }

    /// The user read the sentences, or the recording is as long as it may get.
    func done() {
        guard state == .recording else { return }
        let pcm = takeAudio()
        state = .saving
        run("enroll", input: pcm) { $0.keep() }
    }

    /// Closes the microphone and drops the audio.
    func cancel() {
        guard active else { return }
        let saving = state == .saving
        cancelTool?()
        cancelTool = nil
        _ = takeAudio()
        state = recorded ? .ready : .missing
        if saving { refresh() }  // the tool may have been done already
    }

    private func keep() {
        recorded = true
        state = .ready
    }

    private func listen() {
        if let why = blocked() { state = .failed(why); return }  // Live came on during the download
        do {
            closeMicrophone = try microphone(device(), { [weak self] in self?.heard($0) }, { [weak self] in
                if self?.state == .recording { self?.level = $0 }
            })
            state = .recording
        } catch {
            state = .failed("The microphone did not open. Pick another one at the top of this page, then record again.")
        }
    }

    private func heard(_ chunk: Data) {
        guard state == .recording else { return }
        audio.append(chunk)
        if seconds >= Self.longest { done() }
    }

    private func takeAudio() -> Data {
        closeMicrophone?()
        closeMicrophone = nil
        level = 0
        defer { audio = Data() }
        return audio
    }

    private func run(_ action: String, input: Data? = nil, ready: @escaping (VoiceEnrolment) -> Void) {
        var answer: State?
        do {
            cancelTool = try tool(action, input, { [weak self] line in
                guard let s = State(line: line) else { return }
                if case .downloading = s { self?.state = s } else { answer = s }
            }, { [weak self] _ in
                guard let self else { return }
                self.cancelTool = nil
                switch answer {
                case .ready: ready(self)
                case .missing:
                    self.recorded = false
                    self.state = .missing
                    self.gone()
                case .some(let s): self.state = s
                case nil: self.state = .failed("The brain did not answer. Try again, or update Cantata.")
                }
            })
        } catch {
            state = .failed(BrainLaunch.notInstalledMessage)
        }
    }

    static let openMicrophone: Microphone = { device, chunk, level in
        let mic = MicStreamer()
        mic.deviceID = device
        mic.onChunk = { c in DispatchQueue.main.async { chunk(c) } }
        mic.onLevel = { l in DispatchQueue.main.async { level(l) } }
        try mic.start()
        return mic.stop
    }
}
