const cue: Record<string, string> = { idle: "Cue hidden", listening: "Listening", thinking: "Thinking", working: "Working", done: "Done", error: "Error" };
const mic: Record<string, string> = { closed: "", ptt: " (⌃Space held)", live: " (Live on)" };
const words: Record<string, string> = {
  YouPressTalk: "you hold ⌃Space", YouReleaseTalk: "you let go", BrainStartsTask: "the brain starts your task",
  BrainHearsNothing: "no speech heard", YouReleaseTalkOffline: "you let go, no brain connected", BrainActs: "the brain acts",
  TaskEnds: "the task ends", CueResets: "4 s later", YouStartLive: "you start Live", YouStopLive: "you stop Live",
};
export const title = "What the Cue next to your pointer shows";
export const state = (v: any) => (cue[v.cue] ?? v.cue) + mic[v.mic];
// Live starts from rest in practice; its arrows from busy states only add noise.
export const step = (a: string, from: any) =>
  a === "YouStartLive" && !["idle", "listening"].includes(from.cue) ? null : (words[a.split("(")[0]] ?? a);
