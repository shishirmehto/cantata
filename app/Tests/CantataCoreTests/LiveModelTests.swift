import Testing
@testable import CantataCore

@Suite struct LiveModelTests {
    @Test func claudeCodeRunsLiveOnThePickedModel() {
        let sonnet = LiveModel.picked(provider: "Claude Code", model: "sonnet")
        #expect(sonnet.spec == "claude-code-live:sonnet")
        #expect(sonnet.line == "Live uses sonnet too, on your Claude plan.")
        #expect(LiveModel.picked(provider: "Claude Code", model: " claude-opus-5-5 ").spec == "claude-code-live:claude-opus-5-5")
        // An empty field is the provider's default, as it is for the planner.
        let standard = LiveModel.picked(provider: "Claude Code", model: "")
        #expect(standard.spec == "claude-code-live:default")
        #expect(standard.line == "Live uses Claude Code's default model too, on your Claude plan.")
    }

    @Test func theChatGPTPlanRunsLiveOnlyOnAModelThatHears() {
        let astra = LiveModel.picked(provider: "ChatGPT plan", model: "gpt-6.3-astra")
        #expect(astra.spec == "chatgpt-live:gpt-6.3-astra")
        #expect(astra.line == "Live uses gpt-6.3-astra too, on your ChatGPT plan.")
        for deaf in ["default", "gpt-6.1-terra", "gpt-6-luna"] {
            let live = LiveModel.picked(provider: "ChatGPT plan", model: deaf)
            #expect(live.spec == "chatgpt-live:gpt-6.3-astra")
            #expect(live.line == "Live uses gpt-6.3-astra, the model on your ChatGPT plan that hears audio.")
        }
    }

    @Test func aProviderThatCannotRunLiveKeepsTheLiveModelItHadAndNamesIt() {
        for provider in ["OpenRouter", "OpenAI", "Anthropic", "Gemini", "DeepSeek", "Local", "Auto", "Demo"] {
            let live = LiveModel.picked(provider: provider, model: "")
            #expect(live.spec == "gemini-live:gemini-4-live", "\(provider)")
            #expect(live.line == "Live uses gemini-4-live from Google, because Live cannot run on the model above.", "\(provider)")
        }
        let byHand = LiveModel.picked(provider: "OpenAI", model: "gpt-6-luna", saved: "openai-realtime:gpt-realtime-2.1")
        #expect(byHand.spec == "openai-realtime:gpt-realtime-2.1")
        #expect(byHand.line == "Live uses gpt-realtime-2.1 from OpenAI, because Live cannot run on the model above.")
        #expect(LiveModel.picked(provider: "Anthropic", model: "", saved: "claude-live:").line
            == "Live uses the default model from Anthropic, because Live cannot run on the model above.")
        // The app never starts the offline fake, whatever is saved.
        #expect(LiveModel.picked(provider: "OpenAI", model: "", saved: "fake:fixture").spec == "gemini-live:gemini-4-live")
    }

    @Test func thePickedModelWinsOverOneSavedByHand() {
        #expect(LiveModel.picked(provider: "Claude Code", model: "sonnet", saved: "claude-code-live:haiku").spec == "claude-code-live:sonnet")
        #expect(LiveModel.picked(provider: "ChatGPT plan", model: "gpt-6.1-terra", saved: "claude-code-live:haiku").spec
            == "chatgpt-live:gpt-6.3-astra")
    }
}
