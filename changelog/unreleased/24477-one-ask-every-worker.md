---
type: refactor
scope: system
issue: 24477
---
Stopping a chat turn and reloading the prompts now ask the backend's worker processes through one shared piece of code. Channels and time limits are unchanged. An answer that arrives twice counts once, and an answer that is not understood is reported at once. A prompt reload that times out is now logged as a warning with the count, and a failure while closing no longer fails it.
