---
type: security
scope: backend
issue: 15449
---
Dangerous-command patterns are now one set, used by both the command validator and the other command checks. Each caller refuses the same commands as before.
