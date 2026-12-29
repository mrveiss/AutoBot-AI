---
type: fix
scope: backend
issue: 24141
---
Two administrators who save the Telegram settings at the same moment no longer leave Telegram and AutoBot with different secrets: the second one is told that somebody else is saving.
