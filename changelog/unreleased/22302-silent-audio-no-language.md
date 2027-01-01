---
type: fix
scope: backend
issue: 22302
---
A recording without speech no longer gets a language from its sound. Silence is recognised as such everywhere; noise only where server speech detection (`silero-vad`) is installed. A recording that starts with silence is judged from its first sound. A language named in the file name still applies; otherwise the speech model detects the language itself. A language that the audio did not decide is marked uncertain. A speaker turn in which no speech is detected is still transcribed on this server; while an external provider is chosen it is not sent and is listed as not recognised, and that alone does not fail the run.
