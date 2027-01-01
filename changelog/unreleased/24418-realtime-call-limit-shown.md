---
type: fix
scope: voice
---
A realtime voice call that the server ended at its time limit now says so on the page. A call that closed for another reason, or for one the page cannot learn, is shown as a lost connection. A new setting, `AUTOBOT_VOICE_REALTIME_END_REASON_SECONDS`, sets how long the server keeps the reason.
