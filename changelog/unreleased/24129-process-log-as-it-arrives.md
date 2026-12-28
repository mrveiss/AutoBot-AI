---
type: fix
scope: backend
issue: 24129
---
The live log of a process shows its output while the process runs, and not only after it has ended. A process that is stopped because it ran too long keeps what it had printed, and what it had started is stopped with it; the stop button on the page reaches that too. The log stays open on the page when the process ends. The process routes and their page now ask for the same right: administrator.
