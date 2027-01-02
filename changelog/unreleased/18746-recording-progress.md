---
type: feat
scope: voice
issue: 18746
---
A recording that is being processed now shows the stage the run is in (reading the audio, separating speakers, transcribing, saving). A percentage appears where it is really known, from finished speaker turns or finished pieces of a long file; otherwise an activity indicator is shown. The progress stream no longer sends `percent: 0`. New settings: `AUTOBOT_TRANSCRIBER_PROGRESS_WRITE_SECONDS`, `AUTOBOT_TRANSCRIBER_PROGRESS_TTL_SECONDS`.
