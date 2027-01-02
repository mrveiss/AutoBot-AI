---
type: fix
scope: voice
---
The server ends a realtime voice call at its time limit (`AUTOBOT_VOICE_REALTIME_MAX_SECONDS`), and also when the call is ended from the app or a usage cap is reached. A call that the server could not end later is not started, so realtime voice needs Redis.
