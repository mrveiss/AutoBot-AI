---
type: feat
scope: voice
issue: 23396
---
Every WAV a synthesis route returns, whole or streamed, now also says inside the file that the audio is synthetic (a `LIST`/`INFO` comment), so the mark stays with a saved or forwarded recording. The audio itself is unchanged.
