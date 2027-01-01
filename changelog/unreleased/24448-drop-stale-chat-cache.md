---
type: fix
scope: chat
issue: 24448
---
When the Redis copy of a chat cannot be written after a saved change, or the save is cancelled, the older copy is now removed, so the next load returns the saved chat. The cached list of a chat's terminal commands is likewise removed when a push fails, and is only read when it is complete.
