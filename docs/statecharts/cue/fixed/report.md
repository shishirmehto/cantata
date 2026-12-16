# CueStates

TLC reached 24 states and 72 steps. The chart draws 8 states and 26 arrows.
The chart does not draw 12 steps that stay in one chart state.
The view hides 5 steps, so the chart does not draw them.

## CueHiddenAtRest breaks
The shortest path has 3 steps:
0. Cue hidden
1. you hold ⌃Space: Listening (⌃Space held)
2. you let go: Thinking
3. the brain drops the speech: Thinking

## NoStuckThinking breaks
The shortest path has 3 steps:
0. Cue hidden
1. you hold ⌃Space: Listening (⌃Space held)
2. you let go: Thinking
3. the brain drops the speech: Thinking

## Rules that hold
ListeningOnlyWhenMicOpen, OutcomeShown, CueShownWhileBusy, NoDeadlock
