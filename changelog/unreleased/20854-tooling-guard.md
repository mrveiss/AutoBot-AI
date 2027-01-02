---
type: fix
scope: tooling
issue: 20854
---
The guards for restated literals now read every file, so a literal split across lines is reported; the prompt-file extension guard could report nothing before.
