---
type: fix
scope: voice
issue: 24181
---
The voice embedding of a clip is made off the event loop, so other requests are not held up by it. Loading or running that model is retried once on the processor when the graphics card fails, as speech recognition is. When no embedding can be made, the recognised text is still returned and the result carries `audio_embedding_missing`.
