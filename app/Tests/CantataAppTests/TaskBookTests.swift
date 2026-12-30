import Foundation
import CantataCore
import Testing
@testable import CantataApp

private func step(_ id: String, _ line: String) -> Step {
    Step(id: id, line: line, text: line, status: .done)
}

@Test func aRestartedBrainStartsANewRecordForTheSameTaskID() {
    var tasks: [TaskRecord] = []
    let first = Date(timeIntervalSince1970: 1000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first)
    TaskBook.record(step("c_000000000001", "press cmd+space"), session: "s_a", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "open Google Chrome"), session: "s_a", mode: "background", in: &tasks, now: first.addingTimeInterval(5))

    // The brain restarts: task "1" and command c_000000000001 again.
    let second = Date(timeIntervalSince1970: 2000)
    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second)
    TaskBook.record(step("c_000000000001", "click 10 10"), session: "s_b", in: &tasks)
    TaskBook.update(TaskUpdated(taskID: "1", state: "done", title: "search YouTube"), session: "s_b", mode: "drive", in: &tasks, now: second.addingTimeInterval(3))

    #expect(tasks.count == 2)
    let new = tasks[0], old = tasks[1]
    #expect(new.id != old.id)
    #expect(new.title == "search YouTube" && new.mode == "drive" && new.started == second)
    #expect(new.ended == second.addingTimeInterval(3))
    #expect(new.steps.map(\.line) == ["click 10 10"])
    #expect(old.title == "open Google Chrome" && old.mode == "background" && old.started == first)
    #expect(old.ended == first.addingTimeInterval(5))
    #expect(old.steps.map(\.line) == ["press cmd+space"])
}

@Test func stepsAndClocksIgnoreStaleRecordsFromHistory() {
    // An older record (raw task id, no run) left "active" when the app quit.
    var tasks = [TaskRecord(id: "1", title: "old", state: "active", started: Date(timeIntervalSince1970: 0), mode: "background",
                            steps: [step("c_000000000001", "press cmd+space")])]
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks[0].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks) == nil)

    TaskBook.update(TaskUpdated(taskID: "1", state: "active", title: "new"), session: "s_b", mode: "drive", in: &tasks)
    TaskBook.record(step("c_000000000001", "type x"), session: "s_b", in: &tasks)
    #expect(tasks.count == 2)
    #expect(tasks[0].steps.map(\.line) == ["type x"])
    #expect(tasks[1].steps.map(\.line) == ["press cmd+space"])
    #expect(TaskBook.stepIndex(cmd: "c_000000000001", session: "s_b", in: tasks)! == (0, 0))
}

@Test func waitingTasksAreShownInOrderAndOnlyThoseOfThisSession() {
    var tasks: [TaskRecord] = []
    func update(_ id: String, _ state: String, _ title: String, session: String = "s_b", why: String? = nil) {
        TaskBook.update(TaskUpdated(taskID: id, state: state, title: title, notes: why.map { [$0] }), session: session, mode: "background", in: &tasks)
    }
    update("7", "queued", "left over when the app quit", session: "s_a")
    update("1", "active", "turn on dark mode, and then")
    update("2", "queued", "play a song, and")
    update("3", "queued", "open my mail")
    #expect(TaskBook.waiting(session: "s_b", in: tasks).map(\.title) == ["play a song, and", "open my mail"])
    #expect(tasks.filter(\.over).isEmpty)

    update("1", "done", "turn on dark mode, and then")
    update("2", "needs_you", "play a song, and", why: "Which song?")
    update("3", "stopped", "open my mail", why: "You stopped it.")
    #expect(TaskBook.waiting(session: "s_b", in: tasks).isEmpty)
    let over = Array(tasks.filter(\.over).reversed())
    #expect(over.map(\.glyph) == [.done, .waiting, .failed])
    #expect(over.map(\.reason) == [nil, "Which song?", "You stopped it."])
    #expect(over.allSatisfy { $0.ended != nil })
}

/// What the user says to Live is private: it shows in the panel, and never gets into history.json. Nothing says whose
/// step it is when a planner task and a Live task are both active, whichever started first, and a line of Live can end
/// after its task. So that planner task takes no steps until it ends.
@Test(arguments: [["1", "live_1"], ["live_1", "1"]])
func whatLiveDoesIsNeverSavedAndNeverOnAPlannerTask(started: [String]) throws {
    var tasks: [TaskRecord] = []
    let titles = ["1": "open Music", "live_1": "whisper to Lena"]
    func update(_ id: String, _ state: String, origin: String?) {
        TaskBook.update(TaskUpdated(taskID: id, state: state, title: titles[id]!, origin: origin), session: "s", mode: "background", in: &tasks)
    }
    func act(_ id: String, _ line: String) {
        TaskBook.record(Step(id: id, line: line, text: line, status: .done), session: "s", in: &tasks)
    }
    for id in started { update(id, "active", origin: id == "1" ? "user" : "live") }
    act("c1", "type \"see you at nine\"")
    update("live_1", "done", origin: nil)  // the mark is from the start and stays
    act("c2", "type \"see you at nine\"")
    update("1", "queued", origin: nil)
    update("1", "active", origin: nil)
    act("c3", "type \"see you at nine\"")
    #expect(tasks.map(\.steps.count) == [0, 0])
    update("1", "done", origin: nil)
    update("1", "active", origin: nil)
    act("c4", "open \"Music\"")

    let saved = try #require(HistoryStore.data(tasks))
    let text = String(decoding: saved, as: UTF8.self)
    for word in ["whisper", "Lena", "nine"] { #expect(!text.contains(word)) }
    let back = try JSONDecoder().decode([TaskRecord].self, from: saved)
    #expect(back.map(\.title) == ["open Music"])
    #expect(back.first?.steps.map(\.line) == ["open \"Music\""])
    #expect(tasks.count == 2)  // the panel has both
}

@Test func theStepsOfALiveTaskShowInThePanel() {
    var tasks: [TaskRecord] = []
    TaskBook.update(TaskUpdated(taskID: "live_1", state: "active", title: "mute it", origin: "live"), session: "s", mode: "background", in: &tasks)
    TaskBook.record(Step(id: "c1", line: "press mute", text: "press mute", status: .done), session: "s", in: &tasks)
    #expect(tasks.first?.steps.map(\.line) == ["press mute"])
}

@Test func olderHistoryFilesStillLoad() throws {
    let json = """
    [{"id":"2","title":"open Google Chrome","state":"done","started":700000000,"ended":700000010,"mode":"background","notes":[],
      "steps":[{"id":"c_000000000001","line":"press cmd+space","text":"Pressed cmd+space","status":"done","ok":true,"via":"pid-events"}]}]
    """
    let tasks = try JSONDecoder().decode([TaskRecord].self, from: Data(json.utf8))
    #expect(tasks.count == 1 && tasks[0].id == "2" && tasks[0].run == nil && tasks[0].steps.count == 1)
}

@Test func failedStepsSayTheyDidNotRun() {
    #expect(Step.words(for: "open \"Claude\"") == "Opened Claude")
    #expect(Step.failedWords(for: "open \"cloud desktop\"") == "Could not open cloud desktop")
    #expect(Step.failedWords(for: "click 10 20") == "Did not run: click 10 20")
}
