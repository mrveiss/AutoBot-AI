---
type: feat
scope: voice
issue: 23066
---
Who speaks is now chosen by an administrator on the SLM speech page: the speech worker, or the offline engine (espeak-ng through pyttsx3, which AutoBot does not install). A deployed speech worker is already chosen, so an update does not silence it; elsewhere nothing is spoken until somebody chooses (`voice.speech_not_configured`). No other engine answers when the chosen one cannot speak.
