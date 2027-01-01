---
type: fix
scope: backend
issue: 24520
---
The codebase report no longer runs the cross-language analysis inside its own request, or drops that section without a word. It shows the stored result of the source's last successful analysis with its date, and says so when there is none, or the last run failed or did not finish. A quick report carries the section too.
