---
type: refactor
scope: system
issue: 24477
---
Stopping a chat turn and reloading the prompts now ask the backend's worker processes through one shared piece of code. Nothing changes in how either behaves.
