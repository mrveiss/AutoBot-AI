---
type: fix
scope: backend
issue: 16807
---
The server-side speech engine now finds where the speech is with Silero VAD instead of reporting the whole recording as speech. The Google and Sphinx providers time their transcript from the first to the last stretch of speech. Needs the `silero-vad` package from the optional media requirements; without it the transcript is unaffected, spans the whole recording, and a warning is logged once per process. Recordings longer than `AUTOBOT_VAD_MAX_SECONDS` (600) are not scanned, and a transcript waits at most `AUTOBOT_VAD_WAIT_SECONDS` (30) for a scan; the engine's own result records `skipped` or `unavailable`, while a provider's transcript segment simply spans the whole recording. The Google and Sphinx recognisers now get 16 kHz mono 16-bit audio, so stereo, 8-bit and 24-bit recordings and WAV headers are no longer fed to them as noise, and a WAV that cannot be read is reported as an error. A request to Google that stops answering now fails after `AUTOBOT_STT_EXTERNAL_TIMEOUT_SECONDS` (30) per network step instead of waiting without limit. A WAV rate below the lowest supported one (4000 Hz) is refused.
