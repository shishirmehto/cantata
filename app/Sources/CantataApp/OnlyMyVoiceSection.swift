import CantataClient
import CantataCore
import SwiftUI

/// Settings > Voice: whether Live acts on everyone's speech or only on the
/// user's, and the voiceprint that needs.
struct OnlyMyVoiceSection: View {
    @ObservedObject var state: AppState
    @ObservedObject var voiceprint: VoiceEnrolment

    init(state: AppState) {
        self.state = state
        voiceprint = state.voiceprint
    }

    var body: some View {
        Section(header: FormHeader("Who Live listens to")) {
            Picker("Live listens to", selection: Binding(get: { state.onlyMyVoice }, set: { state.setOnlyMyVoice($0) })) {
                Text("Everyone").tag(false)
                Text("Only my voice").tag(true)
            }
            .disabled(!voiceprint.recorded && !state.onlyMyVoice)
            .accessibilityHint(voiceprint.recorded ? "" : "Record your voice first.")
            VStack(alignment: .leading, spacing: 6) {
                yourVoice
                note("Cantata keeps a voiceprint, a list of numbers, in ~/.cantata/voiceprint.json. Only this user account can read it. The recording is not saved. Neither leaves this Mac.")
            }
            VStack(alignment: .leading, spacing: 6) {
                note("With Only my voice, Live acts only on speech that sounds like you. It shows a short hint when it ignores someone, and anyone can still say \"stop\". If someone talks into your request, Live ignores the whole request. The talk keys are not affected.")
                note("This is a convenience, not security. A recording of you can pass, and so can a few words that someone says during your request. Noise, a cold or a very short command can make it miss you. Confirmations stay as they are.")
                liveModel
            }
        }
        .onAppear { voiceprint.refresh() }
        .sheet(isPresented: Binding(get: { voiceprint.active }, set: { if !$0 { voiceprint.cancel() } })) {
            VoiceRecordingSheet(voiceprint: voiceprint)
        }
        .onChange(of: voiceprint.state) { old, new in
            if let text = Self.announcement(from: old, to: new) { Announcer.shared.announce(text, high: true) }
        }
    }

    func note(_ text: String) -> some View {
        Text(text).font(T.callout).foregroundStyle(P.ink2).fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder var yourVoice: some View {
        LabeledContent("Your voice") {
            HStack(spacing: 8) {
                if voiceprint.state == .checking {
                    ProgressView().controlSize(.small).accessibilityLabel("Checking")
                } else {
                    Image(systemName: voiceprint.recorded ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(voiceprint.recorded ? P.landed : P.ink3).accessibilityHidden(true)
                    Text(voiceprint.recorded ? "Recorded" : "Not recorded").foregroundStyle(P.ink2)
                }
                if canRecord {
                    Button(voiceprint.recorded ? "Record again" : "Record my voice") { voiceprint.record() }
                        .disabled(voiceprint.state == .checking || state.recordingBlocked != nil)
                        .accessibilityHint(state.recordingBlocked
                            ?? "Opens the microphone and shows six sentences to read out loud. Use headphones, so that VoiceOver is not recorded too.")
                }
                if voiceprint.recorded {
                    Button("Delete") { voiceprint.delete() }
                        .disabled(voiceprint.state == .checking)
                        .accessibilityLabel("Delete my voiceprint")
                }
            }
        }
        switch voiceprint.state {
        case .missing: note("Record your voice to choose Only my voice.")
        case .unavailable: note("This needs Python 3.12 or 3.13, like the models above.")
        case .needsRuntime: note("On-device speech is not part of this brain. Models on this Mac, above, says how to add it.")
        case .failed(let why):
            Label(why, systemImage: "exclamationmark.triangle").font(T.callout).foregroundStyle(P.cutaway)
                .fixedSize(horizontal: false, vertical: true)
            if why == VoiceEnrolment.noAccess {
                Button("Open System Settings") { PermissionsModel.open("Privacy_Microphone") }
            }
        default: EmptyView()
        }
        if canRecord, let why = state.recordingBlocked { note(why) }
    }

    var canRecord: Bool { voiceprint.state != .unavailable && voiceprint.state != .needsRuntime }

    /// Which Live models can tell voices apart, and whether the picked one does.
    @ViewBuilder var liveModel: some View {
        let model = LiveProviders.model(state.liveProvider)
        note("It works only when your speech becomes text on this Mac, as with Claude on your plan. Other Live models get the microphone audio itself and hear everyone.")
        if model.canTellVoices {
            Label("Your Live model, \(model.name), supports this.", systemImage: "checkmark.circle")
                .font(T.callout).foregroundStyle(P.ink)
        } else {
            Label("Your Live model is \(model.name), so Live hears everyone, whatever you pick here.", systemImage: "exclamationmark.circle")
                .font(T.callout).foregroundStyle(P.ink)
        }
    }

    /// What VoiceOver says when a recording starts and ends.
    static func announcement(from old: VoiceEnrolment.State, to new: VoiceEnrolment.State) -> String? {
        switch new {
        case .recording: return "Recording"
        case .ready where old == .saving: return "Your voice is recorded"
        case .failed(let why): return why
        default: return nil
        }
    }
}

/// The voice model's download, the sentences to read, and the wait for the voiceprint.
struct VoiceRecordingSheet: View {
    @ObservedObject var voiceprint: VoiceEnrolment
    /// The last step stays on the sheet while it closes.
    @State private var step: VoiceEnrolment.State

    init(voiceprint: VoiceEnrolment) {
        self.voiceprint = voiceprint
        _step = State(initialValue: voiceprint.state)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Theme.Space.s16) {
            switch step {
            case .downloading(let p):
                Text("Getting ready").font(T.title)
                ProgressView(value: p > 0 ? p : nil) {
                    Text(p > 0 ? "Downloading the voice model to this Mac, once." : "The microphone opens next.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
                .progressViewStyle(.linear)
            case .saving:
                Text("Making your voiceprint").font(T.title)
                ProgressView().progressViewStyle(.linear)
            default:
                recording
            }
            HStack {
                Spacer()
                Button("Cancel") { voiceprint.cancel() }.keyboardShortcut(.cancelAction)
                if step == .recording {
                    Button("Done") { voiceprint.done() }.keyboardShortcut(.defaultAction)
                }
            }
        }
        .foregroundStyle(P.ink)
        .padding(Theme.Space.s20)
        .frame(width: 440)
        .onChange(of: voiceprint.state) { _, new in if voiceprint.active { step = new } }
        .onDisappear { voiceprint.cancel() }  // never an open microphone without this sheet
    }

    @ViewBuilder var recording: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Read these out loud").font(T.title)
            Text("Use your normal voice, in a quiet place, with nobody else talking.").font(T.callout).foregroundStyle(P.ink2)
        }
        VStack(alignment: .leading, spacing: 9) {
            ForEach(VoiceEnrolment.sentences, id: \.self) { Text($0).font(.system(size: 14)) }
        }
        .fixedSize(horizontal: false, vertical: true)
        VStack(alignment: .leading, spacing: 5) {
            LevelBar(level: voiceprint.level)
            HStack {
                Text("The bar moves when Cantata hears you.")
                Spacer()
                Text("\(voiceprint.seconds) of \(VoiceEnrolment.longest) s").monospacedDigit()
            }
            .font(T.caption).foregroundStyle(P.ink2)
        }
    }
}

struct LevelBar: View {
    let level: Double

    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(P.hairlineStrong)
                Capsule().fill(P.accent).frame(width: max(6, g.size.width * level))
            }
        }
        .frame(height: 6)
        .accessibilityElement()
        .accessibilityLabel("Microphone level")
        .accessibilityValue("\(Int(level * 100)) percent")
    }
}
