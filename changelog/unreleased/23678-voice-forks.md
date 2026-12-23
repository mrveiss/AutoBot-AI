---
type: refactor
scope: voice
issue: 23678
---
All speech recognition now goes through the shared Whisper pipeline or the speech provider registry, and the offline speech engine has one owner. Knowledge-base audio no longer needs an undeclared package, long recordings are transcribed in pieces, and stretches without recognised speech are reported. Server microphone audio is no longer sent to Google by default, and Google no longer takes over when local recognition is unavailable; `preferred_stt: google` has no effect.
