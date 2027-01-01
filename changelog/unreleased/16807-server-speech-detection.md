---
type: fix
scope: backend
issue: 16807
---
The server-side speech engine now finds where the speech is with Silero VAD instead of reporting the whole recording as speech. The Google and Sphinx providers time their transcript from the first to the last stretch of speech. Needs the `silero-vad` package from the optional media requirements; without it the transcript is unaffected, spans the whole recording, and a warning is logged once per process. Recordings longer than `AUTOBOT_VAD_MAX_SECONDS` (600) are not scanned; the result says detection was `skipped`.
