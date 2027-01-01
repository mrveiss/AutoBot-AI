---
type: perf
scope: voice
issue: 21365
---
After a restart the speech worker warms the voices that were in use, not the default voice alone, so their first sentence no longer waits for that. It remembers up to `TTS_WARM_VOICES` voice ids and when each was last used, never a text or a person, and warms them in the background while it serves requests. The speech worker has to be updated.
