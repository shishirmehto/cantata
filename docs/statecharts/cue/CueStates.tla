---- MODULE CueStates ----
\* The Cue (the companion next to the pointer) on macOS, against the brain's label.
\* Fixed = FALSE is main as of ac949c0; Fixed = TRUE is the fix/listening-label branch.
EXTENDS Naturals
CONSTANT Fixed

VARIABLES mic,      \* "closed", "ptt" (⌃Space held), "live"
          brain,    \* the brain's status: "Listening" (its rest state), "Thinking", "Working"
          cue,      \* the overlay's BuddyState
          pending,  \* speech sent, the brain has not answered yet
          outcome   \* a task just ended: Done or its error should be on screen

vars == <<mic, brain, cue, pending, outcome>>

\* What a computer.label.updated does to the Cue.
\* BuddyModel.setLabel (BuddyModel.swift:133) via ClientSession.handle (ClientSession.swift:623)
Shown(label) ==
  CASE label = "Thinking" -> "thinking"
    [] label = "Working"  -> "working"
    [] label = "Listening" ->
         IF ~Fixed THEN "listening"
         ELSE IF mic # "closed" THEN "listening"
         ELSE IF cue \in {"done", "error"} THEN cue
         ELSE "idle"

CueVisible == IF Fixed THEN cue # "idle" ELSE TRUE

Init == mic = "closed" /\ brain = "Listening" /\ pending = FALSE /\ outcome = FALSE
        /\ cue = IF Fixed THEN "idle" ELSE "listening"   \* session.created replays "Listening"

\* AppState.startListening (app/Sources/CantataApp/AppState.swift:851)
YouPressTalk == mic = "closed" /\ ~pending /\ mic' = "ptt" /\ cue' = "listening"
                /\ outcome' = FALSE /\ UNCHANGED <<brain, pending>>
\* AppState.stopListening (AppState.swift:874), then input.audio.end
YouReleaseTalk == mic = "ptt" /\ mic' = "closed" /\ cue' = "thinking" /\ pending' = TRUE
                  /\ outcome' = FALSE /\ UNCHANGED brain
\* Session.listen -> start -> plan: label("Thinking") (src/cantata/server/session.py:779)
BrainStartsTask == pending /\ brain = "Listening" /\ pending' = FALSE /\ brain' = "Thinking"
                   /\ cue' = Shown("Thinking")
                   /\ outcome' = FALSE /\ UNCHANGED mic
\* Session.listen: "No speech heard" and other audio errors (session.py:429)
BrainHearsNothing == pending /\ pending' = FALSE /\ cue' = "error" /\ outcome' = FALSE
                     /\ UNCHANGED <<mic, brain>>
\* AppState.stopListening with no brain connected: the speech goes nowhere
\* (app/Sources/CantataApp/AppState.swift:874)
YouReleaseTalkOffline == mic = "ptt" /\ mic' = "closed" /\ outcome' = FALSE
                         /\ cue' = (IF Fixed THEN "error" ELSE "thinking") /\ UNCHANGED <<brain, pending>>
\* dispatch: label("Working") (src/cantata/server/dispatch.py:140)
BrainActs == brain = "Thinking" /\ brain' = "Working"
             /\ cue' = Shown("Working")
             /\ outcome' = FALSE /\ UNCHANGED <<mic, pending>>
\* Session.plan / run_instant end: error or task.updated, then label("Listening") (session.py:821, 904)
\* task.updated done (or an error event), then the label goes back to Listening.
TaskEnds(o) == brain \in {"Thinking", "Working"} /\ brain' = "Listening"
               /\ cue' = (IF ~Fixed \/ mic # "closed" THEN "listening" ELSE o)
               /\ outcome' = TRUE /\ UNCHANGED <<mic, pending>>
\* BuddyModel.advance: Done and Error reset after 4 s, to the brain's label on the fix (app/Sources/CantataClient/UI/BuddyModel.swift:329)
CueResets == cue \in {"done", "error"} /\ outcome' = FALSE
             /\ cue' = (IF ~Fixed THEN "idle"
                        ELSE CASE brain = "Thinking" -> "thinking" [] brain = "Working" -> "working"
                               [] OTHER -> (IF mic # "closed" THEN "listening" ELSE "idle"))
             /\ UNCHANGED <<mic, brain, pending>>
\* AppState.setLive(true); live.state on, then label("Listening") (session.py:956)
YouStartLive == mic = "closed" /\ ~pending /\ brain = "Listening" /\ mic' = "live" /\ cue' = "listening"
                /\ outcome' = FALSE /\ UNCHANGED <<brain, pending>>
\* AppState.endLive (app/Sources/CantataApp/AppState.swift:839)
YouStopLive == mic = "live" /\ mic' = "closed" /\ cue' = "idle" /\ outcome' = FALSE
               /\ UNCHANGED <<brain, pending>>

Next == YouPressTalk \/ YouReleaseTalk \/ BrainStartsTask \/ BrainHearsNothing
        \/ YouReleaseTalkOffline \/ BrainActs \/ TaskEnds("done") \/ TaskEnds("error")
        \/ CueResets \/ YouStartLive \/ YouStopLive

Spec == Init /\ [][Next]_vars

\* The pill says Listening only while the microphone is open.
ListeningOnlyWhenMicOpen == cue = "listening" => mic # "closed"
\* At rest the Cue is out of sight.
CueHiddenAtRest == (mic = "closed" /\ ~pending /\ brain = "Listening" /\ cue \notin {"done", "error"})
                   => ~CueVisible
\* When a task ends, Done or its error is what you see.
OutcomeShown == (outcome /\ mic = "closed") => cue \in {"done", "error"}
\* While the brain works on a task, the Cue is on screen.
CueShownWhileBusy == brain \in {"Thinking", "Working"} => CueVisible
\* Thinking only while the brain has your request.
NoStuckThinking == cue = "thinking" => (pending \/ brain \in {"Thinking", "Working"})
====
