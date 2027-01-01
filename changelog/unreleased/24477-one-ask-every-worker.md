---
type: refactor
scope: system
issue: 24477
---
Stopping a chat turn and reloading the prompts now ask the backend's worker processes through one shared piece of code. Channels, messages and time limits are unchanged. A prompt reload that times out is now logged as a warning with the count, and a failure while closing no longer fails it.
