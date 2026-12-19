---
type: fixed
scope: transcriber
issue: 22302
---
Uploaded recordings are now transcribed in the language spoken in them, not the one in their filename. Whisper identifies the language from the first 30 seconds of audio, so a Latvian recording named `meeting.mp3` reaches the Latvian providers. A language token in the filename now only breaks a tie when that identification is uncertain (`AUTOBOT_TRANSCRIBER_LANGUAGE_ID_MIN_CONFIDENCE`). Uncertain audio is transcribed with no forced language, and the default language (`AUTOBOT_TRANSCRIBER_DEFAULT_LANGUAGE`) applies only when the audio cannot be heard.
