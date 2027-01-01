---
type: fix
scope: voice
issue: 24344
---
A speech result that the silence filter discards is logged with its reason, language and length, without the text. Log files already written are not changed.
