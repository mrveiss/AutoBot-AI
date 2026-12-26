---
type: fix
scope: config
issue: 23852
---
Default answers configured under `terminal_input` are now used. Every read of them failed without a message, so the built-in answers always applied; a failed read is now logged.
