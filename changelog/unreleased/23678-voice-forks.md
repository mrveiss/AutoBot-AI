---
type: refactor
scope: voice
issue: 23678
---
All speech recognition now goes through the shared Whisper pipeline or the speech provider registry, and the offline speech engine has one owner. Knowledge-base audio no longer needs an undeclared package, long recordings are transcribed in pieces, and stretches without recognised speech are reported. Server microphone audio is no longer sent to Google by default, and Google no longer takes over when local recognition is unavailable; `preferred_stt: google` has no effect. A cloud speech provider now receives audio only when it is the selected one: an install with a stored cloud speech key and no selection now uses the local model. The same applies to Tilde. The selection is saved and survives a restart, and there is no option to fall back to another external provider. Realtime voice (speech to speech) is not covered: it has its own provider setting and still falls back to OpenAI (#23703). Saving a setting now writes only what changed into settings.json, so environment-supplied values are no longer copied there (#18233).
