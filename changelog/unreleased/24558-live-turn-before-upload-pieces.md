---
type: perf
scope: voice
issue: 24558
---
A live voice turn no longer waits for a whole uploaded recording: audio longer than about 30 seconds is transcribed in pieces, and a waiting turn goes before the next piece. `AUTOBOT_WHISPER_TURNS_BEFORE_PIECE` (3) sets how many turns may go first.
