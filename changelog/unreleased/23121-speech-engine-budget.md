---
type: fix
scope: voice
issue: 23121
---
Local speech recognition now has a time budget that grows with the length of the audio, so there is no fixed limit on how long a recording may be. One call never gets more than two days by default (`AUTOBOT_WHISPER_BUDGET_MAX_SECONDS`). A call that never returns no longer leaves every later one waiting: they are refused with a clear message, and the engine is used again if the slow call does finish. A timed-out transcription never overlaps the one that replaces it.

The transcriber can be given a larger speech model than live voice (`AUTOBOT_TRANSCRIBER_RECORDED_MODEL`, off by default, used from the transcriber update on); with too little free memory the usual model is used. Speech providers register all or none, so a failed start no longer lists them twice (#23504).

Speaker separation uses a current, fully pinned model (#23661). **Behaviour change:** it needs an access token stored as `HF_TOKEN` on the Secrets page, from an account that accepted the model's licence, and version 4 of the separation library (`requirements-media.txt`). A host that separated speakers without a token must add one.
