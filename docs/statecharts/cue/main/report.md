# CueStates

TLC reached 23 states and 56 steps. The chart draws 8 states and 25 arrows.
The chart does not draw 6 steps that stay in one chart state.
The view hides 2 steps, so the chart does not draw them.

## ListeningOnlyWhenMicOpen breaks
The shortest path has 0 steps:
0. Listening

## CueHiddenAtRest breaks
The shortest path has 0 steps:
0. Listening

## NoStuckThinking breaks
The shortest path has 3 steps:
0. Listening
1. you hold ⌃Space: Listening (⌃Space held)
2. you let go: Thinking
3. the brain drops the speech: Thinking

## OutcomeShown breaks
The shortest path has 4 steps:
0. Listening
1. you hold ⌃Space: Listening (⌃Space held)
2. you let go: Thinking
3. the brain starts your task: Thinking
4. the task ends: Listening

## Rules that hold
CueShownWhileBusy, NoDeadlock
