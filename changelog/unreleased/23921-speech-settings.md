---
type: fix
scope: voice
issue: 23921
---
The addresses of the two cloud speech services are settings now (`AUTOBOT_DEEPGRAM_LISTEN_URL`, `AUTOBOT_ASSEMBLYAI_BASE_URL`), with the addresses used so far as their defaults. The API key and the recording are only sent to a public address, and only over HTTPS. The speech worker's pip timeout and package index are settings of its deployment role. The setup wizard's licence link opens the speech model AutoBot runs; it pointed at another model.
