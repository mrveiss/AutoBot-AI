---
type: fix
scope: voice
issue: 24385
---
Users and editors can list voices, have replies read aloud and dictate; before, only an administrator could. Without administrator rights the voice list holds the built-in voices and the voices of the active personality, and `/voice/speak` and `/voice/synthesize` accept only those from them. Creating, cloning and deleting a voice, listening through the server's microphone and playing speech on the server's speakers stay with administrators, and the voice settings show the add and delete controls only to them.
The voice connection asks the same right and offers the same voices as the routes.
