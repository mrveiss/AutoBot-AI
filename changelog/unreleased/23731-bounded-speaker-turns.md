---
type: fix
scope: transcriber
issue: 23731
---
A very long speaker turn is no longer read into memory at once: it is copied block by block and transcribed in pieces cut at quiet points. Deepgram and AssemblyAI are sent a recording from disk, and Vosk takes a long one in pieces.
