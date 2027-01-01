---
type: feat
scope: voice
issue: 23066
---
Who speaks is now chosen by an administrator on the SLM speech page: the speech worker, or the offline engine (espeak-ng through pyttsx3, an optional package). A deployed speech worker is already chosen, so an update does not silence it; elsewhere nothing is spoken until somebody chooses (`voice.speech_not_configured`). No other engine answers when the chosen one cannot speak.

**If you run the speech worker by hand on its default address with nothing set, speech stops after this update** until you choose it: replies and read-aloud show "speech is not configured". To bring it back, choose the speech worker on the SLM under Settings, Admin, Speech, or set `AUTOBOT_SPEECH_OUTPUT_PROVIDER=local` in the backend's environment and restart the backend.
