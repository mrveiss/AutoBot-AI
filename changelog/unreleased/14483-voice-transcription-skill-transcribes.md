---
type: feat
scope: voice
issue: 14483
---
The voice transcription skill now transcribes. It reads a file of the file manager that the caller may download, uses the speech recogniser chosen on the SLM, and queues a long recording in the transcriber. It answered "queued" before and did nothing. Its own model and language settings are gone; a language can be named in the call.
