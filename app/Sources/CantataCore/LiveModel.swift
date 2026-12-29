import Foundation

/// The model Live runs on, decided here and nowhere else: the one picked in
/// Settings > Models when it can run Live.
public struct LiveModel: Equatable, Sendable {
    /// What `live.start` asks for, e.g. "claude-code-live:sonnet".
    public let spec: String
    /// The line in Settings > Models that names it.
    public let line: String

    /// The brain sends `chatgpt-live:` the voice itself, and this is the one
    /// ChatGPT plan model that Codex lists with audio input.
    static let chatGPTHears = "gpt-6.3-astra"

    /// `saved` is the `liveProvider` default. No screen writes it, so a value
    /// there was set by hand. It counts only for a provider that cannot run
    /// Live, where nothing in Settings says which model to use instead.
    public static func picked(provider: String, model: String, saved: String? = nil) -> LiveModel {
        let planner = BrainLaunch.spec(provider: provider, model: model).split(separator: ":", maxSplits: 1).map(String.init)
        switch planner[0] {
        case "claude-code":
            let name = planner[1] == "default" ? "Claude Code's default model" : planner[1]
            return LiveModel(spec: "claude-code-live:\(planner[1])", line: "Live uses \(name) too, on your Claude plan.")
        case "chatgpt":
            return LiveModel(spec: "chatgpt-live:\(chatGPTHears)",
                             line: planner[1] == chatGPTHears
                                 ? "Live uses \(chatGPTHears) too, on your ChatGPT plan."
                                 : "Live uses \(chatGPTHears), the model on your ChatGPT plan that hears audio.")
        default:
            let spec = LiveProviders.forApp(saved)
            let live = spec.split(separator: ":", maxSplits: 1).map(String.init)
            let name = live.count == 2 ? live[1] : "the default model"
            let company = Disclosure.company(vendor: live[0]).map { " from \($0)" } ?? ""
            return LiveModel(spec: spec, line: "Live uses \(name)\(company), because Live cannot run on the model above.")
        }
    }
}
