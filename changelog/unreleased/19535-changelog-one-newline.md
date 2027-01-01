---
type: fix
scope: ci
issue: 19535
---
The release changelog files end in exactly one newline, so the release no longer leaves trailing blank lines that fail every later merge from main.
